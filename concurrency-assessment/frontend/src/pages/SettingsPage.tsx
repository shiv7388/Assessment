import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type LlmSettingsInput } from "../api";

type Status = { kind: "ok" | "error" | "info"; text: string } | null;

export default function SettingsPage() {
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: ["llm-settings"], queryFn: api.llmSettings });
  const s = settings.data;

  const [provider, setProvider] = useState<"fake" | "openai">("fake");
  const [apiKey, setApiKey] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [busy, setBusy] = useState<"save" | "test" | "remove" | null>(null);
  const [status, setStatus] = useState<Status>(null);

  // Fill the form from the saved settings (once loaded, and after each save).
  useEffect(() => {
    if (!s) return;
    setProvider(s.provider);
    setBaseUrl(s.base_url);
    setModel(s.model);
  }, [s]);

  const formValues = (): LlmSettingsInput => ({
    provider,
    api_key: apiKey.trim() || undefined,
    base_url: baseUrl.trim() || undefined,
    model: model.trim() || undefined,
  });

  async function run(kind: "save" | "test" | "remove", action: () => Promise<Status>) {
    setBusy(kind);
    setStatus(null);
    try {
      setStatus(await action());
    } catch (e) {
      setStatus({ kind: "error", text: e instanceof Error ? e.message : String(e) });
    } finally {
      setBusy(null);
    }
  }

  const refresh = async () => {
    await queryClient.invalidateQueries({ queryKey: ["llm-settings"] });
    await queryClient.invalidateQueries({ queryKey: ["config"] });
  };

  const save = () =>
    run("save", async () => {
      const saved = await api.saveLlmSettings(formValues());
      setApiKey("");
      await refresh();
      return {
        kind: "ok",
        text:
          saved.active_provider === "openai"
            ? `Saved to ${saved.key_file}. New chats now use ${saved.model}.`
            : `Saved to ${saved.key_file}. New chats now use the built-in fake model.`,
      };
    });

  const test = () =>
    run("test", async () => {
      const r = await api.testLlmSettings(formValues());
      return { kind: r.ok ? "ok" : "error", text: r.message };
    });

  const removeKey = () =>
    run("remove", async () => {
      await api.saveLlmSettings({ provider: "fake", clear_key: true });
      setApiKey("");
      await refresh();
      return { kind: "info", text: "API key removed. The app is back on the built-in fake model." };
    });

  if (settings.isLoading) return <p className="text-sm text-slate-500">Loading settings…</p>;
  if (settings.isError || !s)
    return <p className="text-sm text-red-600">Could not load settings: {String(settings.error)}</p>;

  const locked = !s.can_edit;
  const needsKey = provider === "openai" && !s.has_key && !apiKey.trim();

  return (
    <div className="max-w-2xl space-y-5">
      <div>
        <h2 className="text-lg font-semibold">AI model settings</h2>
        <p className="mt-1 text-sm text-slate-600">
          These settings are saved in <code className="rounded bg-slate-100 px-1">backend/{s.key_file}</code> on this
          computer and read from there by every server worker. Changes apply to new messages right away, no restart
          needed.
        </p>
      </div>

      <div className="rounded-lg border border-slate-200 bg-white p-4 text-sm">
        Currently answering with:{" "}
        <b>{s.active_provider === "openai" ? `OpenAI-compatible API · ${s.model}` : "built-in fake model"}</b>
        {s.has_key && (
          <span className="ml-2 text-slate-500">
            saved key <span className="font-mono">{s.key_preview}</span>
          </span>
        )}
      </div>

      {locked && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          For safety, the key can only be changed from the computer that runs the app.
        </div>
      )}

      <fieldset disabled={locked || busy !== null} className="space-y-4 rounded-lg border border-slate-200 bg-white p-4">
        <div>
          <div className="mb-2 text-sm font-medium">Model</div>
          <label className="flex items-start gap-2 text-sm">
            <input type="radio" name="provider" checked={provider === "fake"} onChange={() => setProvider("fake")} className="mt-1" />
            <span>
              <b>Built-in fake model</b>
              <span className="block text-slate-500">Free, no key needed. Best for concurrency tests and load tests.</span>
            </span>
          </label>
          <label className="mt-2 flex items-start gap-2 text-sm">
            <input type="radio" name="provider" checked={provider === "openai"} onChange={() => setProvider("openai")} className="mt-1" />
            <span>
              <b>OpenAI (or any OpenAI-compatible API)</b>
              <span className="block text-slate-500">Real answers. Each chat message is one paid API call.</span>
            </span>
          </label>
        </div>

        {provider === "openai" && (
          <>
            <label className="block text-sm">
              <span className="font-medium">API key</span>
              <div className="mt-1 flex gap-2">
                <input
                  type={showKey ? "text" : "password"}
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder={s.has_key ? `Saved (${s.key_preview}). Leave empty to keep it.` : "sk-..."}
                  autoComplete="off"
                  spellCheck={false}
                  className="flex-1 rounded-md border border-slate-300 px-3 py-2 font-mono text-sm"
                />
                <button type="button" onClick={() => setShowKey((v) => !v)}
                  className="rounded-md border border-slate-300 px-3 text-xs text-slate-600">
                  {showKey ? "Hide" : "Show"}
                </button>
              </div>
              <span className="mt-1 block text-xs text-slate-500">
                Get one at platform.openai.com → API keys. The full key is never sent back to the browser.
              </span>
            </label>

            <label className="block text-sm">
              <span className="font-medium">Model name</span>
              <input value={model} onChange={(e) => setModel(e.target.value)} placeholder="gpt-4o-mini"
                className="mt-1 w-full rounded-md border border-slate-300 px-3 py-2 text-sm" />
            </label>

            <label className="block text-sm">
              <span className="font-medium">Base URL</span>
              <input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://api.openai.com/v1"
                className="mt-1 w-full rounded-md border border-slate-300 px-3 py-2 font-mono text-sm" />
              <span className="mt-1 block text-xs text-slate-500">
                Keep the default for OpenAI. Change it for compatible services such as Groq or a local Ollama server.
              </span>
            </label>
          </>
        )}

        <div className="flex flex-wrap gap-2 pt-1">
          <button type="button" onClick={save} disabled={needsKey}
            className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
            {busy === "save" ? "Saving…" : "Save"}
          </button>
          {provider === "openai" && (
            <button type="button" onClick={test} disabled={needsKey}
              className="rounded-md border border-slate-300 px-4 py-2 text-sm font-medium disabled:opacity-50">
              {busy === "test" ? "Testing…" : "Test connection"}
            </button>
          )}
          {s.has_key && (
            <button type="button" onClick={removeKey}
              className="ml-auto rounded-md px-3 py-2 text-sm font-medium text-red-600 hover:bg-red-50">
              {busy === "remove" ? "Removing…" : "Remove saved key"}
            </button>
          )}
        </div>
      </fieldset>

      {status && (
        <div className={`rounded-lg border p-3 text-sm ${
          status.kind === "ok" ? "border-emerald-300 bg-emerald-50 text-emerald-900"
          : status.kind === "error" ? "border-red-300 bg-red-50 text-red-800"
          : "border-slate-300 bg-slate-50 text-slate-700"}`}>
          {status.text}
        </div>
      )}
    </div>
  );
}
