import type { Mode } from "../api";

export default function ModeToggle({
  mode,
  onChange,
  legacyEnabled,
  disabled,
}: {
  mode: Mode;
  onChange: (m: Mode) => void;
  legacyEnabled: boolean;
  disabled?: boolean;
}) {
  return (
    <div className="inline-flex rounded-md border border-slate-300 bg-white p-0.5 text-sm">
      {(["fixed", "legacy"] as Mode[]).map((m) => (
        <button
          key={m}
          disabled={disabled || (m === "legacy" && !legacyEnabled)}
          onClick={() => onChange(m)}
          className={`rounded px-3 py-1 font-medium disabled:opacity-40 ${
            mode === m ? (m === "fixed" ? "bg-emerald-600 text-white" : "bg-red-600 text-white") : "text-slate-600"
          }`}
        >
          {m === "fixed" ? "Fixed" : "Legacy (buggy)"}
        </button>
      ))}
    </div>
  );
}
