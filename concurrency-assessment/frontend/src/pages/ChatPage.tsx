import { useState } from "react";
import { api, type ChatResponse, type Customer, type Mode, type TierInfo } from "../api";
import ModeToggle from "../components/ModeToggle";

interface Line {
  role: "user" | "assistant" | "error";
  text: string;
  meta?: string;
}

export default function ChatPage({
  legacyEnabled,
  tiers,
}: {
  legacyEnabled: boolean;
  tiers: Record<string, TierInfo>;
}) {
  const [mode, setMode] = useState<Mode>("fixed");
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [active, setActive] = useState<Customer | null>(null);
  const [name, setName] = useState("");
  const [tier, setTier] = useState<Customer["tier"]>("standard");
  const [conversations, setConversations] = useState<Record<string, string | undefined>>({});
  const [lines, setLines] = useState<Record<string, Line[]>>({});
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);

  const key = (c: Customer) => `${mode}:${c.id}`;

  async function createCustomer() {
    if (!name.trim()) return;
    const c = await api.createCustomer(mode, name.trim(), tier);
    setCustomers((cs) => [c, ...cs]);
    setActive(c);
    setName("");
  }

  async function send() {
    if (!active || !draft.trim()) return;
    const k = key(active);
    const message = draft.trim();
    setDraft("");
    setBusy(true);
    setLines((l) => ({ ...l, [k]: [...(l[k] ?? []), { role: "user", text: message }] }));
    try {
      const resp: ChatResponse = await api.chat(mode, {
        customer_id: active.id,
        conversation_id: conversations[k],
        message,
        idempotency_key: crypto.randomUUID(),
      });
      setConversations((c) => ({ ...c, [k]: resp.conversation_id }));
      const tools = resp.tool_calls.map((t) => `${t.name}${t.ok ? "" : " (refused)"}`).join(", ");
      setLines((l) => ({
        ...l,
        [k]: [...(l[k] ?? []), { role: "assistant", text: resp.reply, meta: `${resp.served_by}${tools ? ` · tools: ${tools}` : ""}` }],
      }));
    } catch (e) {
      setLines((l) => ({ ...l, [k]: [...(l[k] ?? []), { role: "error", text: e instanceof Error ? e.message : String(e) }] }));
    } finally {
      setBusy(false);
    }
  }

  const current = active ? lines[key(active)] ?? [] : [];

  return (
    <div className="grid gap-5 md:grid-cols-[280px_1fr]">
      <aside className="space-y-4">
        <ModeToggle mode={mode} onChange={(m) => { setMode(m); setActive(null); setCustomers([]); }} legacyEnabled={legacyEnabled} />
        <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-3">
          <div className="text-xs font-medium text-slate-500">New customer ({mode})</div>
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name"
            className="w-full rounded-md border border-slate-300 px-2 py-1 text-sm" />
          <select value={tier} onChange={(e) => setTier(e.target.value as Customer["tier"])}
            className="w-full rounded-md border border-slate-300 px-2 py-1 text-sm">
            {(Object.keys(tiers).length ? Object.keys(tiers) : ["standard", "premium"]).map((t) => (
              <option key={t} value={t}>
                {t.charAt(0).toUpperCase() + t.slice(1)}
                {tiers[t] ? ` · max ${tiers[t].max_single_credit} per credit` : ""}
              </option>
            ))}
          </select>
          <button onClick={createCustomer} className="w-full rounded-md bg-slate-900 px-3 py-1.5 text-sm font-medium text-white">
            Create
          </button>
        </div>
        <ul className="space-y-1">
          {customers.map((c) => (
            <li key={c.id}>
              <button onClick={() => setActive(c)}
                className={`w-full rounded-md px-3 py-2 text-left text-sm ${active?.id === c.id ? "bg-slate-900 text-white" : "bg-white hover:bg-slate-100"}`}>
                <div className="font-medium">{c.name}</div>
                <div className="text-xs opacity-70">{c.tier} · {c.marker}</div>
              </button>
            </li>
          ))}
        </ul>
      </aside>

      <section className="flex min-h-[520px] flex-col rounded-lg border border-slate-200 bg-white">
        <div className="flex items-center justify-between border-b border-slate-100 px-4 py-2 text-sm">
          <span>{active ? <>Chatting as <b>{active.name}</b></> : "Create or pick a customer"}</span>
          {active && (
            <button className="text-xs text-slate-500 hover:underline"
              onClick={() => { setConversations((c) => ({ ...c, [key(active)]: undefined })); setLines((l) => ({ ...l, [key(active)]: [] })); }}>
              New conversation
            </button>
          )}
        </div>
        <div className="flex-1 space-y-2 overflow-y-auto p-4">
          {current.map((l, i) => (
            <div key={i} className={`max-w-[80%] rounded-lg px-3 py-2 text-sm ${
              l.role === "user" ? "ml-auto bg-slate-900 text-white" : l.role === "error" ? "bg-red-50 text-red-700" : "bg-slate-100"}`}>
              <div>{l.text}</div>
              {l.meta && <div className="mt-1 text-[10px] text-slate-500">{l.meta}</div>}
            </div>
          ))}
          {active && current.length === 0 && (
            <p className="text-sm text-slate-500">Try "hello", "what is my balance?" or "add 30 credit".</p>
          )}
        </div>
        <form className="flex gap-2 border-t border-slate-100 p-3" onSubmit={(e) => { e.preventDefault(); send(); }}>
          <input value={draft} onChange={(e) => setDraft(e.target.value)} disabled={!active}
            placeholder="Type a message" className="flex-1 rounded-md border border-slate-300 px-3 py-2 text-sm" />
          <button disabled={!active || busy} className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
            Send
          </button>
        </form>
      </section>
    </div>
  );
}
