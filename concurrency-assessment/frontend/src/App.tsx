import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";
import ChatPage from "./pages/ChatPage";
import LabPage from "./pages/LabPage";
import ConsistencyPage from "./pages/ConsistencyPage";
import SettingsPage from "./pages/SettingsPage";

type Tab = "lab" | "chat" | "consistency" | "settings";

const TABS: { id: Tab; label: string }[] = [
  { id: "lab", label: "Concurrency Lab" },
  { id: "chat", label: "Chat" },
  { id: "consistency", label: "Consistency & Metrics" },
  { id: "settings", label: "AI Settings" },
];

export default function App() {
  const [tab, setTab] = useState<Tab>("lab");
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 5000, retry: false });
  const config = useQuery({ queryKey: ["config"], queryFn: api.config, retry: false });

  return (
    <div className="min-h-screen text-slate-800">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl items-center gap-6 px-6 py-3">
          <div>
            <h1 className="text-lg font-semibold">Support Bot · Concurrency Lab</h1>
            <p className="text-xs text-slate-500">Concurrent execution &amp; state consistency assessment</p>
          </div>
          <nav className="flex gap-1">
            {TABS.map((t) => (
              <button
                key={t.id}
                onClick={() => setTab(t.id)}
                className={`rounded-md px-3 py-1.5 text-sm font-medium ${
                  tab === t.id ? "bg-slate-900 text-white" : "text-slate-600 hover:bg-slate-100"
                }`}
              >
                {t.label}
              </button>
            ))}
          </nav>
          <div className="ml-auto text-right text-xs text-slate-500">
            {health.isError ? (
              <span className="font-medium text-red-600">API unreachable</span>
            ) : (
              <>
                <div>
                  API: <span className="font-medium text-emerald-700">{health.data?.status ?? "…"}</span>
                </div>
                {config.data && (
                  <button onClick={() => setTab("settings")} className="hover:underline">
                    AI model: {config.data.llm_provider === "openai" ? config.data.llm_model : "built-in fake"}
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-6 py-6">
        {tab === "lab" && (
          <LabPage legacyEnabled={config.data?.legacy_enabled ?? true} usesPaidModel={config.data?.llm_provider === "openai"} />
        )}
        {tab === "chat" && <ChatPage legacyEnabled={config.data?.legacy_enabled ?? true} tiers={config.data?.tiers ?? {}} />}
        {tab === "consistency" && <ConsistencyPage legacyEnabled={config.data?.legacy_enabled ?? true} />}
        {tab === "settings" && <SettingsPage />}
      </main>
    </div>
  );
}
