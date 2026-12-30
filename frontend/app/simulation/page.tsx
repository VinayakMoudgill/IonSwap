"use client";

import { useEffect, useState } from "react";
import { Play } from "lucide-react";
import { api, cx, fmt } from "@/lib/api";

type Res = {
  policy: string; requests: number; served: number; covered: number; completed_per_request: number; unmet: number;
  interrupted: number; wait_avg_min: number; wait_p95_min: number; decision_p95_ms: number; utilisation: number;
  wear_avg_dod: number; deep_discharges: number; unsafe_allocations: number; duplicate_allocations: number;
  conflicts_resolved: number; groups: Record<string, { requests: number; unmet_rate: number; wait_p95: number }>;
  wait_disparity: number; hourly_unmet: number[]; hourly_served: number[]; events: { t: number; kind: string; text: string }[];
};
type Sim = { hours: number; start_hour: number; arrivals: number; results: Res[];
  business: { avoided_interruptions_per_day: number; gross_saving_per_day: number; extra_ops_cost_per_day: number;
    net_saving_per_day: number; label: string } | null };

const NAMES: Record<string, { name: string; detail: string }> = {
  random: { name: "Charge only", detail: "Random safe pack that reads as charged. Trip not estimated" },
  first: { name: "First eligible", detail: "First pack in rack order that covers the trip" },
  optimised: { name: "IonSwap", detail: "Joint match of the queue with OR-Tools" },
};
const COLOR: Record<string, string> = { optimised: "#7cc4e4", first: "#a1a1a6", random: "#5c5c61" };

export default function Simulation() {
  const [p, setP] = useState({ seed: 7, n_packs: 50, chargers: 8, peak_scale: 1.6, margin: 0.2, cost_per_interruption: 450 });
  const [sim, setSim] = useState<Sim | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const run = async () => {
    setBusy(true);
    setFailed(false);
    try { setSim(await api<Sim>("/api/simulate", { ...p, inject: true })); } catch { setFailed(true); } finally { setBusy(false); }
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { run(); }, []);

  const by = Object.fromEntries((sim?.results ?? []).map((r) => [r.policy, r]));
  const field = (k: keyof typeof p, label: string, min: number, max: number, step: number | "any" = 1) => (
    <label className="flex flex-col gap-2 text-[12px] text-muted">{label}
      <input className="input num" type="number" required min={min} max={max} step={step} value={p[k]} onChange={(e) => setP({ ...p, [k]: Number(e.target.value) })} />
    </label>
  );

  return (
    <main className="px-4 md:px-8 py-6 max-w-[1320px]">
      <header>
        <div className="text-[13px] text-muted">Live simulation · SimPy</div>
        <h1 className="text-[28px] leading-9 font-medium tracking-[-0.01em]">One station, one day, three ways to allocate</h1>
        <p className="mt-1 text-fg2 max-w-[76ch]">The same arrivals are replayed against each policy, from 06:00 to 20:00. A pack faults at 09:00, a concurrent request
          races at 11:00, and six packs are pulled for transfer at 16:00, in the evening peak. All figures are synthetic.</p>
      </header>

      <form className="mt-6 card p-4 grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-7 gap-3 items-end" onSubmit={(e) => { e.preventDefault(); run(); }}>
        {field("seed", "Seed", 0, 999999)}{field("n_packs", "Packs", 5, 300)}{field("chargers", "Chargers", 1, 100)}{field("peak_scale", "Peak scale", 0.1, 5, "any")}
        {field("margin", "Margin", 0, 1, "any")}{field("cost_per_interruption", "₹ per interruption", 0, 100000, "any")}
        <button className="btn btn-primary" disabled={busy}><Play size={14} strokeWidth={1.5} /> {busy ? "Running" : "Run"}</button>
      </form>

      {failed && <p className="mt-3 text-[13px] text-neg" role="alert">The simulation could not run. Check the settings and that the API is up, then try again.</p>}

      {sim && by.optimised && (
        <>
          <section className="mt-8 grid grid-cols-1 sm:grid-cols-3 gap-6">
            {(["random", "first", "optimised"] as const).map((k) => by[k] && (
              <div key={k}>
                <div className={cx("text-[13px]", k === "optimised" ? "text-accent" : "text-fg2")}>{NAMES[k].name}</div>
                <div className={cx("mt-1 text-[40px] leading-[44px] font-medium num tracking-[-0.02em]", k === "optimised" ? "text-fg" : "text-fg2")}>
                  {fmt.pct(by[k].completed_per_request)}
                </div>
                <div className="text-[13px] text-muted mt-1">trips completed per request · {by[k].covered} of {by[k].requests}</div>
                <div className="text-[12px] text-muted mt-0.5">{NAMES[k].detail}</div>
              </div>
            ))}
          </section>

          <section className="mt-8 grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_360px] gap-6">
            <div className="card p-5">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h2 className="font-medium">Drivers turned away, by hour</h2>
                <div className="flex gap-4 text-[12px] text-muted">
                  {(["optimised", "first", "random"] as const).map((k) => (
                    <span key={k} className="inline-flex items-center gap-2"><span className="w-3 h-0.5 rounded" style={{ background: COLOR[k] }} />{NAMES[k].name}</span>
                  ))}
                </div>
              </div>
              <HourChart sim={sim} />
            </div>
            <div className="card p-5">
              <h2 className="font-medium">Business case</h2>
              {sim.business && (
                <>
                  <div className="mt-3 text-[32px] leading-9 font-medium num">₹{Math.round(sim.business.net_saving_per_day).toLocaleString("en-IN")}</div>
                  <div className="text-[13px] text-muted">net per station per day, against first eligible</div>
                  <dl className="mt-4 text-[13px]">
                    {[["Interruptions avoided", String(sim.business.avoided_interruptions_per_day)],
                      ["Gross at ₹" + p.cost_per_interruption + " each", "₹" + sim.business.gross_saving_per_day.toLocaleString("en-IN")],
                      ["Extra operating cost", "−₹" + sim.business.extra_ops_cost_per_day.toLocaleString("en-IN")]].map(([k, v]) => (
                      <div key={k} className="flex justify-between py-2 border-t border-line"><dt className="text-fg2">{k}</dt><dd className="num">{v}</dd></div>
                    ))}
                  </dl>
                  <p className="mt-3 text-[12px] text-muted">{sim.business.label}. Interruptions are drivers turned away plus trips cut short.</p>
                </>
              )}
            </div>
          </section>

          <section className="mt-6 card overflow-x-auto">
            <table className="w-full text-[13px] min-w-[760px]">
              <thead>
                <tr className="text-[12px] text-muted">
                  <th className="font-normal text-left px-5 py-3">Measure</th>
                  {(["random", "first", "optimised"] as const).map((k) => <th key={k} className={cx("font-normal text-right py-3 pr-5", k === "optimised" && "text-accent")}>{NAMES[k].name}</th>)}
                </tr>
              </thead>
              <tbody>
                {([
                  ["Completed trips per request", (r: Res) => fmt.pct(r.completed_per_request)],
                  ["Unmet demand", (r: Res) => String(r.unmet)],
                  ["Trips cut short", (r: Res) => String(r.interrupted)],
                  ["Wait, average", (r: Res) => `${r.wait_avg_min.toFixed(1)} min`],
                  ["Wait, 95th percentile", (r: Res) => `${r.wait_p95_min.toFixed(1)} min`],
                  ["Decision time, 95th percentile", (r: Res) => `${r.decision_p95_ms.toFixed(1)} ms`],
                  ["Pack utilisation", (r: Res) => fmt.pct(r.utilisation)],
                  ["Average depth of discharge", (r: Res) => fmt.pct(r.wear_avg_dod)],
                  ["Unmet rate gap across trip lengths", (r: Res) => fmt.pct(r.wait_disparity)],
                  ["Unsafe allocations", (r: Res) => String(r.unsafe_allocations)],
                  ["Duplicate allocations", (r: Res) => String(r.duplicate_allocations)],
                ] as [string, (r: Res) => string][]).map(([label, f]) => (
                  <tr key={label} className="border-t border-line">
                    <td className="px-5 py-2 text-fg2">{label}</td>
                    {(["random", "first", "optimised"] as const).map((k) => <td key={k} className={cx("text-right pr-5 num", k === "optimised" && "text-fg")}>{by[k] ? f(by[k]) : ""}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </section>

          <section className="mt-6 grid grid-cols-1 md:grid-cols-2 gap-6">
            <div className="card p-5">
              <h2 className="font-medium">Who gets turned away</h2>
              <p className="text-[13px] text-muted mt-1">Unmet rate by trip length. Watch for one group carrying the shortage.</p>
              <div className="mt-4 flex flex-col gap-4">
                {["short", "medium", "long"].map((g) => (
                  <div key={g}>
                    <div className="text-[13px] mb-2">{g[0].toUpperCase() + g.slice(1)} trips <span className="text-muted num">· {by.optimised.groups[g]?.requests ?? 0} requests</span></div>
                    {(["optimised", "first", "random"] as const).map((k) => by[k] && (
                      <div key={k} className="flex items-center gap-3 h-5">
                        <span className="w-24 text-[12px] text-muted">{NAMES[k].name}</span>
                        <div className="flex-1 h-1.5 rounded-full bg-raised overflow-hidden">
                          <div className="h-full rounded-full" style={{ width: fmt.pct(by[k].groups[g]?.unmet_rate ?? 0), background: COLOR[k] }} />
                        </div>
                        <span className="w-10 text-right text-[12px] num text-fg2">{fmt.pct(by[k].groups[g]?.unmet_rate ?? 0)}</span>
                      </div>
                    ))}
                  </div>
                ))}
              </div>
            </div>
            <div className="card p-5">
              <h2 className="font-medium">Injected events</h2>
              <ol className="mt-3">
                {by.optimised.events.map((e) => (
                  <li key={e.t} className="py-2 border-t border-line first:border-0 grid grid-cols-[52px_1fr] gap-3 text-[13px]">
                    <span className="font-mono text-[12px] text-muted num">{String(Math.floor(sim.start_hour + e.t / 60)).padStart(2, "0")}:{String(e.t % 60).padStart(2, "0")}</span>
                    <span className="text-fg2">{e.text}</span>
                  </li>
                ))}
              </ol>
              <div className="mt-4 grid grid-cols-2 gap-4">
                <div><div className="text-[12px] text-muted">Unsafe allocations</div><div className="text-[28px] leading-8 num">{by.optimised.unsafe_allocations + by.first.unsafe_allocations + by.random.unsafe_allocations}</div></div>
                <div><div className="text-[12px] text-muted">Duplicate allocations</div><div className="text-[28px] leading-8 num">{by.optimised.duplicate_allocations + by.first.duplicate_allocations + by.random.duplicate_allocations}</div></div>
              </div>
              <p className="mt-2 text-[12px] text-muted">Across all three policies. Both must stay at zero.</p>
            </div>
          </section>
        </>
      )}
    </main>
  );
}

function HourChart({ sim }: { sim: Sim }) {
  const W = 760, H = 300, L = 32, B = 28, T = 12, R = 8;
  const series = (["random", "first", "optimised"] as const).map((k) => ({ k, v: sim.results.find((r) => r.policy === k)?.hourly_unmet ?? [] }));
  const max = Math.max(4, ...series.flatMap((s) => s.v));
  const n = sim.hours;
  const x = (i: number) => L + (i / (n - 1)) * (W - L - R);
  const y = (v: number) => T + (1 - v / max) * (H - T - B);
  const smooth = (v: number[]) => v.map((p, i) => {
    if (!i) return `M${x(0)},${y(p)}`;
    const cx1 = (x(i - 1) + x(i)) / 2;
    return `C${cx1},${y(v[i - 1])} ${cx1},${y(p)} ${x(i)},${y(p)}`;
  }).join(" ");
  const ticks = [0, Math.round(max / 2), max];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="mt-4 w-full h-[300px]" role="img" aria-label="Drivers turned away per hour for each policy">
      {ticks.map((t) => (
        <g key={t}>
          <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} stroke="rgb(237 237 237 / 0.06)" />
          <text x={L - 8} y={y(t) + 4} textAnchor="end" fontSize={11} fill="#85858b" fontFamily="var(--font-geist-mono)">{t}</text>
        </g>
      ))}
      {Array.from({ length: n }, (_, i) => i).filter((i) => i % 2 === 0).map((i) => (
        <text key={i} x={x(i)} y={H - 8} textAnchor="middle" fontSize={11} fill="#85858b" fontFamily="var(--font-geist-mono)">
          {String(sim.start_hour + i).padStart(2, "0")}:00
        </text>
      ))}
      {series.map((s) => (
        <path key={s.k} d={smooth(s.v)} fill="none" stroke={COLOR[s.k]} strokeWidth={s.k === "optimised" ? 2.25 : 1.5} strokeLinecap="round" />
      ))}
      {series.find((s) => s.k === "optimised")!.v.map((v, i) => <circle key={i} cx={x(i)} cy={y(v)} r={2.5} fill="#7cc4e4" />)}
    </svg>
  );
}
