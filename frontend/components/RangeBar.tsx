import { fmt } from "@/lib/api";

/** Required range (trip + margin) against the pack's expected range, with the requirement line. */
export default function RangeBar({ distance, margin, range, compact = false }: { distance: number; margin: number; range: number; compact?: boolean }) {
  const required = distance + margin;
  const max = Math.max(required, range) * 1.08;
  const pct = (v: number) => `${(v / max) * 100}%`;
  const covers = range >= required;
  return (
    <div className="relative">
      <div className={compact ? "flex flex-col gap-2" : "flex flex-col gap-2"}>
        <div className="flex items-center gap-3">
          {!compact && <span className="w-20 shrink-0 text-[12px] text-muted">Needed</span>}
          <div className="relative flex-1 h-2 rounded-full bg-raised">
            <div className="absolute inset-y-0 left-0 rounded-l-full bg-fg2/70" style={{ width: pct(distance) }} />
            <div className="absolute inset-y-0" style={{ left: pct(distance), width: pct(margin),
              background: "repeating-linear-gradient(135deg, rgb(124 196 228 / 0.55) 0 3px, transparent 3px 6px)" }} />
          </div>
        </div>
        <div className="flex items-center gap-3">
          {!compact && <span className="w-20 shrink-0 text-[12px] text-muted">Pack range</span>}
          <div className="relative flex-1 h-2 rounded-full bg-raised overflow-hidden">
            <div className="absolute inset-0 rounded-full transition-transform duration-500 ease-out"
              style={{ transform: `translateX(-${100 - (range / max) * 100}%)`, background: covers ? "var(--color-accent)" : "var(--color-neg)" }} />
          </div>
        </div>
      </div>
      <div className="pointer-events-none absolute -top-1 -bottom-1" style={{ left: compact ? pct(required) : `calc(92px + (100% - 92px) * ${required / max})` }}>
        <div className="reqline-v h-full" />
      </div>
      {!compact && (
        <div className="mt-2 flex justify-between text-[12px] text-muted num" style={{ paddingLeft: 92 }}>
          <span>{fmt.km(distance)} trip + {fmt.km(margin)} margin</span>
          <span className={covers ? "text-fg2" : "text-neg"}>{covers ? `${fmt.km(range - required)} spare` : `${fmt.km(required - range)} short`}</span>
        </div>
      )}
    </div>
  );
}
