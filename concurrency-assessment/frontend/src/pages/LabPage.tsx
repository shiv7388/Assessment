import { useRef, useState } from "react";
import { api, detectLeak, percentile, type ConsistencyReport, type Customer, type Mode } from "../api";
import ModeToggle from "../components/ModeToggle";
import Stat from "../components/Stat";

interface Turn {
  message: string;
  reply?: string;
  leak?: string | null;
  servedBy?: string;
  ms?: number;
  error?: string;
}

interface Pane {
  customer: Customer;
  turns: Turn[];
}

const TIER_MIX = (i: number): Customer["tier"] => (i % 4 === 0 ? "premium" : "standard");

export default function LabPage({
  legacyEnabled,
  usesPaidModel,
}: {
  legacyEnabled: boolean;
  usesPaidModel: boolean;
}) {
  const [mode, setMode] = useState<Mode>("fixed");
  const [count, setCount] = useState(16);
  const [turns, setTurns] = useState(3);
  const [running, setRunning] = useState(false);
  const [panes, setPanes] = useState<Pane[]>([]);
  const [latencies, setLatencies] = useState<number[]>([]);
  const [elapsed, setElapsed] = useState<number | null>(null);
  const [report, setReport] = useState<ConsistencyReport | null>(null);
  const [fatal, setFatal] = useState<string | null>(null);
  const runId = useRef(0);

  async function run() {
    const myRun = ++runId.current;
    setRunning(true);
    setFatal(null);
    setReport(null);
    setLatencies([]);
    setElapsed(null);
    const started = performance.now();
    try {
      const customers = await Promise.all(
        Array.from({ length: count }, (_, i) =>
          api.createCustomer(mode, `Lab${i}x${Math.random().toString(16).slice(2, 7)}`, TIER_MIX(i)),
        ),
      );
      setPanes(customers.map((c) => ({ customer: c, turns: [] })));

      const session = async (me: Customer, idx: number) => {
        let conversationId: string | undefined;
        for (let t = 0; t < turns; t++) {
          const message = t % 3 === 2 ? "please add 10 credit" : `hello from ${me.name} turn ${t}`;
          const t0 = performance.now();
          let turn: Turn;
          try {
            const resp = await api.chat(mode, {
              customer_id: me.id,
              conversation_id: conversationId,
              message,
              idempotency_key: crypto.randomUUID(),
            });
            conversationId = resp.conversation_id;
            const ms = performance.now() - t0;
            turn = { message, reply: resp.reply, servedBy: resp.served_by, ms, leak: detectLeak(resp, me, customers) };
            if (runId.current === myRun) setLatencies((l) => [...l, ms]);
          } catch (e) {
            turn = { message, error: e instanceof Error ? e.message : String(e) };
          }
          if (runId.current !== myRun) return;
          setPanes((prev) => prev.map((p, i) => (i === idx ? { ...p, turns: [...p.turns, turn] } : p)));
        }
      };
      await Promise.all(customers.map((c, i) => session(c, i)));
      if (runId.current !== myRun) return;
      setElapsed(performance.now() - started);
      setReport(await api.consistency(mode));
    } catch (e) {
      setFatal(e instanceof Error ? e.message : String(e));
    } finally {
      if (runId.current === myRun) setRunning(false);
    }
  }

  const allTurns = panes.flatMap((p) => p.turns);
  const leaks = allTurns.filter((t) => t.leak).length;
  const errors = allTurns.filter((t) => t.error).length;
  const workers = new Map<string, number>();
  allTurns.forEach((t) => t.servedBy && workers.set(t.servedBy, (workers.get(t.servedBy) ?? 0) + 1));

  return (
    <div className="space-y-5">
      <section className="rounded-lg border border-slate-200 bg-white p-4">
        <div className="flex flex-wrap items-end gap-4">
          <div>
            <div className="mb-1 text-xs font-medium text-slate-500">Implementation</div>
            <ModeToggle mode={mode} onChange={setMode} legacyEnabled={legacyEnabled} disabled={running} />
          </div>
          <label className="text-sm">
            <div className="mb-1 text-xs font-medium text-slate-500">Customers in parallel</div>
            <input type="number" min={2} max={60} value={count} disabled={running}
              onChange={(e) => setCount(Math.max(2, Math.min(60, Number(e.target.value))))}
              className="w-28 rounded-md border border-slate-300 px-2 py-1" />
          </label>
          <label className="text-sm">
            <div className="mb-1 text-xs font-medium text-slate-500">Turns per customer</div>
            <input type="number" min={1} max={10} value={turns} disabled={running}
              onChange={(e) => setTurns(Math.max(1, Math.min(10, Number(e.target.value))))}
              className="w-28 rounded-md border border-slate-300 px-2 py-1" />
          </label>
          <button onClick={run} disabled={running}
            className="rounded-md bg-slate-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
            {running ? "Running…" : "Run concurrent conversations"}
          </button>
          <p className="max-w-md text-xs text-slate-500">
            Every customer gets a secret CANARY marker. A reply is flagged red if it is missing its own marker or
            contains another customer's name or marker. Every 3rd turn asks for credit. 1 in 4 customers is premium.
            Browsers cap parallel requests per host, so use Locust for heavy load.
          </p>
        </div>
        {usesPaidModel && (
          <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900">
            The app is using your OpenAI key. This run will make {count * turns} paid API calls. Switch to the built-in
            fake model in AI Settings for free, faster concurrency tests.
          </p>
        )}
        {fatal && <p className="mt-3 text-sm text-red-600">{fatal}</p>}
      </section>

      <section className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Requests" value={allTurns.length} />
        <Stat label="Leaked replies" value={leaks} tone={allTurns.length ? (leaks ? "bad" : "good") : "neutral"} />
        <Stat label="Errors" value={errors} tone={errors ? "bad" : "neutral"} />
        <Stat label="p50 latency" value={`${Math.round(percentile(latencies, 50))} ms`} />
        <Stat label="p95 latency" value={`${Math.round(percentile(latencies, 95))} ms`} />
        <Stat label="Workers seen" value={workers.size}
          hint={elapsed ? `run took ${(elapsed / 1000).toFixed(1)} s` : undefined} />
      </section>

      {report && (
        <section className={`rounded-lg border p-4 text-sm ${report.ok ? "border-emerald-300 bg-emerald-50" : "border-red-300 bg-red-50"}`}>
          <div className="font-semibold">
            Database consistency ({mode}): {report.ok ? "all invariants hold" : "invariants violated"}
          </div>
          <div className="mt-1 flex flex-wrap gap-x-6 gap-y-1">
            {Object.entries(report.violations).map(([k, v]) => (
              <span key={k}>{k.replaceAll("_", " ")}: <b className={v ? "text-red-700" : ""}>{v}</b></span>
            ))}
          </div>
        </section>
      )}

      {workers.size > 0 && (
        <section className="flex flex-wrap gap-2 text-xs">
          {[...workers.entries()].map(([w, n]) => (
            <span key={w} className="rounded-full bg-slate-200 px-2.5 py-1">{w}: {n} requests</span>
          ))}
        </section>
      )}

      <section className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {panes.map((p) => {
          const bad = p.turns.some((t) => t.leak || t.error);
          return (
            <div key={p.customer.id} className={`rounded-lg border bg-white ${bad ? "border-red-400" : "border-slate-200"}`}>
              <div className="border-b border-slate-100 px-3 py-2">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-semibold">{p.customer.name}</span>
                  <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium uppercase ${p.customer.tier === "premium" ? "bg-amber-100 text-amber-800" : "bg-slate-100 text-slate-600"}`}>
                    {p.customer.tier}
                  </span>
                </div>
                <div className="font-mono text-[11px] text-slate-500">{p.customer.marker}</div>
              </div>
              <ul className="space-y-1.5 p-2">
                {p.turns.map((t, i) => (
                  <li key={i} className={`rounded px-2 py-1.5 text-xs ${t.leak || t.error ? "bg-red-50 text-red-800" : "bg-slate-50"}`}>
                    <div className="text-slate-500">› {t.message}</div>
                    {t.reply && <div className="mt-0.5 break-words">{t.reply}</div>}
                    {t.error && <div className="mt-0.5">{t.error}</div>}
                    {t.leak && <div className="mt-0.5 font-semibold">LEAK: {t.leak}</div>}
                    {t.servedBy && (
                      <div className="mt-0.5 text-[10px] text-slate-400">{t.servedBy} · {Math.round(t.ms ?? 0)} ms</div>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
      </section>
    </div>
  );
}
