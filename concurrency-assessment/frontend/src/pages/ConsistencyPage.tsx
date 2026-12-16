import { useQuery } from "@tanstack/react-query";
import { api, type ConsistencyReport, type Mode } from "../api";
import Stat from "../components/Stat";

function ReportCard({ mode, enabled }: { mode: Mode; enabled: boolean }) {
  const q = useQuery({ queryKey: ["consistency", mode], queryFn: () => api.consistency(mode), enabled, refetchInterval: 5000 });
  const r: ConsistencyReport | undefined = q.data;
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-4">
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">{mode === "fixed" ? "Fixed implementation" : "Legacy baseline"}</h2>
        {r && (
          <span className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${r.ok ? "bg-emerald-100 text-emerald-800" : "bg-red-100 text-red-700"}`}>
            {r.ok ? "consistent" : "inconsistent"}
          </span>
        )}
      </div>
      {!enabled && <p className="mt-2 text-sm text-slate-500">Legacy mode is disabled on the server.</p>}
      {q.isError && <p className="mt-2 text-sm text-red-600">{String(q.error)}</p>}
      {r && (
        <>
          <div className="mt-3 grid grid-cols-2 gap-2">
            {Object.entries(r.violations).map(([k, v]) => (
              <Stat key={k} label={k.replaceAll("_", " ")} value={v} tone={v ? "bad" : "good"} />
            ))}
          </div>
          <div className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-xs text-slate-500">
            {Object.entries(r.totals).map(([k, v]) => (
              <span key={k}>{k.replaceAll("_", " ")}: <b className="text-slate-700">{v}</b></span>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

export default function ConsistencyPage({ legacyEnabled }: { legacyEnabled: boolean }) {
  return (
    <div className="space-y-4">
      <p className="max-w-3xl text-sm text-slate-600">
        These invariants are checked directly against each database (refreshed every 5 s): no duplicated message
        sequence numbers, no gaps in a conversation, every customer's balance equals the sum of their credit ledger,
        and no balance above its tier limit. Run the Concurrency Lab or Locust and watch the legacy numbers move while
        the fixed ones stay at zero.
      </p>
      <div className="grid gap-4 md:grid-cols-2">
        <ReportCard mode="fixed" enabled />
        <ReportCard mode="legacy" enabled={legacyEnabled} />
      </div>
    </div>
  );
}
