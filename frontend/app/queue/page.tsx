"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, Minus, RefreshCw } from "lucide-react";
import { api, cx, fmt, useLive } from "@/lib/api";

type Assign = Record<string, { pack_ids: string[]; energy_kwh: number; range_km: number }>;
type Match = {
  requests: { id: string; name: string; vehicle: string; target_kwh: number; required_km: number; wait_min: number; packs_required: number }[];
  first_come: { assignments: Assign; covered: number; solve_ms: number; status: string };
  optimised: { assignments: Assign; covered: number; solve_ms: number; status: string; options_count: Record<string, number> };
};

export default function QueuePage() {
  const [m, setM] = useState<Match | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    setBusy(true);
    try { setM(await api<Match>("/api/queue/match", {})); } finally { setBusy(false); }
  }, []);
  useEffect(() => { load(); }, [load]);
  useLive((msg) => { if (msg.type === "changed") load(); });

  return (
    <main className="px-4 md:px-8 py-6 max-w-[1280px]">
      <header className="flex flex-wrap items-end gap-4">
        <div>
          <div className="text-[13px] text-muted">When demand exceeds supply</div>
          <h1 className="text-[28px] leading-9 font-medium tracking-[-0.01em]">Queue match</h1>
          <p className="mt-1 text-fg2 max-w-[68ch]">A pack that suits one driver can strand the next. The waiting queue is matched together with OR-Tools,
            so the most trips are covered with the packs on the rack</p>
        </div>
        <button className="btn btn-secondary ml-auto" onClick={load} disabled={busy}><RefreshCw size={14} strokeWidth={1.5} /> Solve again</button>
      </header>

      <Example />

      {m && (
        <>
          <div className="mt-8 grid grid-cols-2 sm:grid-cols-4 gap-6">
            <Stat label="Waiting now" value={String(m.requests.length)} />
            <Stat label="Covered, first come" value={`${m.first_come.covered} of ${m.requests.length}`} />
            <Stat label="Covered, joint match" value={`${m.optimised.covered} of ${m.requests.length}`} accent />
            <Stat label="Solver" value={`${m.optimised.solve_ms.toFixed(0)} ms`} sub={m.optimised.status} />
          </div>

          <div className="mt-6 card overflow-x-auto">
            <table className="w-full text-[13px] min-w-[720px]">
              <thead>
                <tr className="text-[12px] text-muted text-left">
                  <th className="font-normal px-5 py-3">Driver</th>
                  <th className="font-normal py-3 text-right pr-6">Needs</th>
                  <th className="font-normal py-3 text-right pr-6">Waiting</th>
                  <th className="font-normal py-3">First come, fullest pack</th>
                  <th className="font-normal py-3 pr-5">Joint match</th>
                </tr>
              </thead>
              <tbody>
                {m.requests.map((r) => {
                  const a = m.first_come.assignments[r.id];
                  const b = m.optimised.assignments[r.id];
                  return (
                    <tr key={r.id} className="border-t border-line">
                      <td className="px-5 py-3">
                        <div>{r.name}</div>
                        <div className="text-[12px] text-muted">{r.vehicle}{r.packs_required > 1 ? `, ${r.packs_required} packs` : ""}</div>
                      </td>
                      <td className="py-3 text-right pr-6 num">{fmt.km(r.required_km)}</td>
                      <td className="py-3 text-right pr-6 num text-fg2">{fmt.min(r.wait_min)}</td>
                      <td className="py-3"><Cell a={a} /></td>
                      <td className="py-3 pr-5"><Cell a={b} accent={!!b && !a} /></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-3 text-[12px] text-muted max-w-[90ch]">
            Hard constraints: verified, compatible packs that cover demand, each pack once, two-pack sets together. First priority is covered requests,
            queue age breaks ties. Then the smallest surplus, which keeps scarce high-capacity packs for long trips. One second time budget.
            If it runs out, the best feasible result is used, or the most constrained requests are matched first
          </p>
        </>
      )}
    </main>
  );
}

function Stat({ label, value, sub, accent }: { label: string; value: string; sub?: string; accent?: boolean }) {
  return (
    <div>
      <div className="text-[12px] text-muted">{label}</div>
      <div className={cx("mt-1 text-[28px] leading-8 font-medium num", accent && "text-accent")}>{value}</div>
      {sub && <div className="text-[12px] text-muted mt-0.5">{sub}</div>}
    </div>
  );
}

function Cell({ a, accent }: { a?: { pack_ids: string[]; range_km: number }; accent?: boolean }) {
  if (!a) return <span className="inline-flex items-center gap-1.5 text-muted"><Minus size={14} strokeWidth={1.5} /> Not covered</span>;
  return (
    <span className="inline-flex items-center gap-2">
      <Check size={14} strokeWidth={1.5} className={accent ? "text-accent" : "text-pos"} />
      <span className={cx("font-mono", accent && "text-accent")}>{a.pack_ids.join(" + ")}</span>
      <span className="text-fg2 num">{fmt.km(a.range_km)}</span>
    </span>
  );
}

/** The two-driver example from the design notes, drawn as a bipartite match. */
function Example() {
  const [joint, setJoint] = useState(true);
  const W = 520, Hh = 190;
  const drivers = [{ id: "A", need: 60, y: 56 }, { id: "B", need: 95, y: 134 }];
  const packs = [{ id: "X", range: 100, y: 56 }, { id: "Y", range: 70, y: 134 }];
  const links = joint ? [["A", "Y"], ["B", "X"]] : [["A", "X"]];
  const y = (id: string) => [...drivers, ...packs].find((n) => n.id === id)!.y;
  return (
    <section className="mt-6 card p-5 grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_300px] gap-6 items-center">
      <svg viewBox={`0 0 ${W} ${Hh}`} className="w-full max-w-[560px]" role="img" aria-label="Two drivers matched to two packs">
        {links.map(([d, p]) => (
          <path key={d + p} d={`M150,${y(d)} C260,${y(d)} 260,${y(p)} 370,${y(p)}`} fill="none"
            stroke={joint ? "#7cc4e4" : "#a1a1a6"} strokeWidth={1.75} />
        ))}
        {drivers.map((d) => {
          const covered = links.some(([a]) => a === d.id);
          return (
            <g key={d.id}>
              <rect x={20} y={d.y - 24} width={130} height={48} rx={10} fill="#232325" stroke="rgb(237 237 237 / 0.1)" />
              <text x={36} y={d.y - 3} fill="#ededed" fontSize={14}>Driver {d.id}</text>
              <text x={36} y={d.y + 14} fill={covered ? "#a1a1a6" : "#e5484d"} fontSize={12}>needs {d.need} km{covered ? "" : ", stranded"}</text>
            </g>
          );
        })}
        {packs.map((p) => (
          <g key={p.id}>
            <rect x={370} y={p.y - 24} width={130} height={48} rx={10} fill="#232325" stroke="rgb(237 237 237 / 0.1)" />
            <text x={386} y={p.y - 3} fill="#ededed" fontSize={14} fontFamily="var(--font-geist-mono)">Pack {p.id}</text>
            <text x={386} y={p.y + 14} fill="#a1a1a6" fontSize={12}>covers {p.range} km</text>
          </g>
        ))}
      </svg>
      <div>
        <div className="flex rounded-lg bg-deep border border-line p-0.5 text-[13px] w-fit">
          {[[false, "First available"], [true, "Joint"]].map(([v, l]) => (
            <button key={String(v)} onClick={() => setJoint(v as boolean)}
              className={cx("h-8 px-3 rounded-md transition-colors", joint === v ? "bg-raised text-fg" : "text-muted hover:text-fg2")}>{l as string}</button>
          ))}
        </div>
        <p className="mt-3 text-[15px] leading-[22px]">
          {joint ? "Give Y to A and X to B. Both requests are covered without adding inventory"
            : "A arrives first and receives X. B cannot use Y. One of two requests is covered"}
        </p>
        <p className="mt-2 text-[12px] text-muted">From the design notes, page 3</p>
      </div>
    </section>
  );
}
