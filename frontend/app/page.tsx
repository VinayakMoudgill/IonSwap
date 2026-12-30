"use client";

import { useCallback, useMemo, useState } from "react";
import { RotateCcw, Undo2, Wifi, WifiOff } from "lucide-react";
import { Hold, Recommendation, api, cx, fmt, useStationState } from "@/lib/api";
import Rack, { RackLegend } from "@/components/Rack";
import SwapPanel from "@/components/SwapPanel";
import BatteryDrawer from "@/components/BatteryDrawer";

export default function Console() {
  const { state, error, refresh, connected } = useStationState();
  const [selected, setSelected] = useState<string | null>(null);
  const [rec, setRec] = useState<Recommendation | null>(null);
  const [hold, setHold] = useState<Hold | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const onRecommendation = useCallback((r: Recommendation | null, h: Hold | null) => { setRec(r); setHold(h); }, []);

  const queue = state?.queue ?? [];
  const driver = queue.find((q) => q.id === selected) ?? null;
  const held = useMemo(() => new Set((state?.holds ?? []).flatMap((h) => h.battery_ids)), [state]);

  if (error && !state) {
    return (
      <main className="p-8 max-w-xl">
        <h1 className="text-[28px] leading-9 font-medium">API not reachable</h1>
        <p className="mt-2 text-fg2">Start the backend with <span className="kbd">make api</span> or <span className="kbd">docker compose up</span>, then reload</p>
        <p className="mt-2 text-muted font-mono text-[12px]">{error}</p>
      </main>
    );
  }
  if (!state) return <main className="p-8 text-muted">Loading station</main>;

  const c = state.counts;
  const issuedHolds = state.events.filter((e) => e.kind === "issued");
  const showDemand = rec && driver && rec.driver.id === driver.id;
  const perPack = showDemand ? rec.demand.target_kwh / rec.driver.packs_required : undefined;
  const best = showDemand ? (hold ? hold.battery_ids : rec.best?.pack_ids ?? []) : [];

  return (
    <main className="px-4 md:px-8 py-6 max-w-[1520px]">
      <header className="flex flex-wrap items-end gap-x-8 gap-y-4">
        <div>
          <div className="text-[13px] text-muted">{state.station.area}</div>
          <h1 className="text-[28px] leading-9 font-medium tracking-[-0.01em]">{state.station.name}</h1>
        </div>
        <dl className="flex gap-6 text-[13px]">
          {[["Available", c.available], ["Charging", c.charging], ["Reserved", c.reserved], ["Quarantined", c.quarantined]].map(([k, v]) => (
            <div key={k as string}><dt className="text-muted">{k}</dt><dd className="text-[18px] leading-6 num">{(v as number) ?? 0}</dd></div>
          ))}
        </dl>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Connectivity online={state.station.online} local={state.station.local_authority} live={connected} onChange={refresh} />
          <button className="btn btn-ghost btn-sm" onClick={async () => { await api("/api/reset", {}); setSelected(null); refresh(); }} title="Reload synthetic data">
            <RotateCcw size={14} strokeWidth={1.5} /> Reset demo
          </button>
        </div>
      </header>

      <div className="mt-6 grid grid-cols-1 lg:grid-cols-[300px_minmax(0,1fr)] gap-6">
        {/* Queue */}
        <section aria-label="Queue">
          <div className="flex items-baseline justify-between px-1 pb-2">
            <h2 className="text-[13px] text-muted">Waiting</h2>
            <span className="text-[12px] text-muted num">{queue.length} drivers</span>
          </div>
          <div className="card p-1.5 flex flex-col gap-0.5">
            {queue.length === 0 && <div className="p-4 text-[13px] text-muted">Queue is empty. Reset the demo to load drivers</div>}
            {queue.map((q) => (
              <button key={q.id} onClick={() => setSelected(q.id)}
                className={cx("text-left rounded-[10px] px-3 py-2.5 transition-colors",
                  selected === q.id ? "bg-raised shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]" : "hover:bg-raised/60")}>
                <div className="flex items-baseline justify-between gap-2">
                  <span className={cx("font-medium", selected === q.id ? "text-fg" : "text-fg")}>{q.name}</span>
                  <span className="text-[12px] text-muted num shrink-0">{fmt.min(q.wait_min)}</span>
                </div>
                <div className="text-[12px] leading-4 text-muted mt-0.5 truncate">{q.vehicle} · {q.scenario}</div>
              </button>
            ))}
          </div>
          <p className="px-1 pt-3 text-[12px] leading-4 text-muted">Each driver shows a case from the design notes. Pick one to scan them in</p>
        </section>

        {/* Swap */}
        <section aria-label="Swap" className="min-w-0">
          {driver ? (
            <SwapPanel key={driver.id} driver={driver} onRecommendation={onRecommendation}
              onDone={() => { setSelected(queue.find((q) => q.id !== driver.id)?.id ?? null); refresh(); }} />
          ) : (
            <div className="card p-8 min-h-[280px] flex flex-col justify-center">
              <div className="text-[13px] text-muted">Step 01 · Identify</div>
              <h2 className="mt-2 text-[22px] leading-7 font-medium max-w-[28ch]">Scan a driver to find the pack that covers their next trip</h2>
              <p className="mt-2 text-fg2 max-w-[56ch]">IonSwap estimates the energy to the next swap, removes unsafe and unverified packs,
                and picks the smallest pack that still covers the trip with a margin. Bigger packs stay free for longer trips</p>
              <div className="mt-5">
                <button className="btn btn-primary" onClick={() => setSelected(queue[0]?.id ?? null)} disabled={!queue.length}>Scan {queue[0]?.name ?? "driver"}</button>
              </div>
            </div>
          )}
        </section>
      </div>

      {/* Rack */}
      <section className="mt-6 card p-5" aria-label="Rack">
        <div className="flex flex-wrap items-baseline justify-between gap-3 mb-5">
          <div className="flex items-baseline gap-3">
            <h2 className="font-medium">Rack</h2>
            {showDemand && <span className="text-[13px] text-fg2 num">Needs {fmt.km(rec.demand.required_km)}{rec.driver.packs_required > 1 ? ` across ${rec.driver.packs_required} packs` : ""} · {fmt.kwh(rec.demand.target_kwh)}</span>}
          </div>
          <RackLegend withTarget={!!showDemand} />
        </div>
        <Rack batteries={state.batteries} evaluated={showDemand ? rec.evaluated : undefined} best={best} held={held}
          targetPerPack={perPack} whPerKm={showDemand ? rec.demand.wh_per_km : undefined} onOpen={setOpen}
          lineLabel={showDemand ? `${Math.round(rec.demand.required_km)} km` : undefined} />
      </section>

      <div className="mt-6 grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_420px] gap-6">
        <Returns onDone={refresh} issuedEvents={issuedHolds.filter((e) => !state.batteries.some((b) => b.id === e.battery_id))} />
        <section className="card p-5" aria-label="Activity">
          <h2 className="font-medium mb-3">Activity</h2>
          <ol className="flex flex-col">
            {state.events.slice(0, 10).map((e) => (
              <li key={e.id} className="py-2 border-t border-line first:border-0 grid grid-cols-[52px_1fr] gap-3 text-[13px]">
                <span className="font-mono text-[12px] text-muted num pt-px">{new Date(e.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })}</span>
                <span className={cx(e.kind === "blocked" || e.kind === "shortfall" ? "text-warn" : "text-fg2")}>{e.message}</span>
              </li>
            ))}
          </ol>
        </section>
      </div>

      <BatteryDrawer id={open} onClose={() => setOpen(null)} />
    </main>
  );
}

function Connectivity({ online, local, live, onChange }: { online: boolean; local: boolean; live: boolean; onChange: () => void }) {
  const set = async (o: boolean, l: boolean) => { await api("/api/station/online", { online: o, local_authority: l }); onChange(); };
  const mode = online ? "online" : local ? "local" : "paused";
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="inline-flex items-center gap-1.5 text-[12px] text-muted" title={live ? "Live updates connected" : "Reconnecting"}>
        <span className={cx("size-1.5 rounded-full", live ? "bg-pos live-dot" : "bg-muted")} />{live ? "Live" : "Reconnecting"}
      </span>
      <div className="flex flex-wrap rounded-lg bg-deep border border-line p-0.5 text-[12px]">
        {([["online", "Online", Wifi], ["local", "Offline, local", WifiOff], ["paused", "Offline, unverified", WifiOff]] as const).map(([k, label, Icon]) => (
          <button key={k} onClick={() => set(k === "online", k !== "paused")}
            className={cx("h-7 px-2.5 rounded-md inline-flex items-center gap-1.5 transition-colors",
              mode === k ? "bg-raised text-fg" : "text-muted hover:text-fg2")}>
            <Icon size={13} strokeWidth={1.5} />{label}
          </button>
        ))}
      </div>
    </div>
  );
}

function Returns({ onDone, issuedEvents }: { onDone: () => void; issuedEvents: { battery_id: string | null; driver_id: string | null; message: string }[] }) {
  const out = issuedEvents.filter((e) => e.battery_id && e.driver_id);
  const [sel, setSel] = useState<number>(0);
  const [km, setKm] = useState("62");
  const [kwh, setKwh] = useState("2.55");
  const [depleted, setDepleted] = useState(false);
  const [result, setResult] = useState<{ message: string; learned: boolean; assist?: string } | null>(null);
  const cur = out[sel];
  return (
    <section className="card p-5" aria-label="Returns">
      <div className="flex items-baseline justify-between">
        <h2 className="font-medium">Returns</h2>
        <span className="text-[12px] text-muted">Step 06 · Learn</span>
      </div>
      <p className="mt-1 text-[13px] text-fg2">When a pack comes back, actual use is compared with the estimate. Unusual shortfalls are investigated before the model learns from them</p>
      {out.length === 0 ? (
        <div className="mt-4 text-[13px] text-muted">No packs out yet. Commit a swap to record its return here</div>
      ) : (
        <form className="mt-4 grid grid-cols-2 sm:grid-cols-[1.4fr_1fr_1fr_auto] gap-3 items-end"
          onSubmit={async (e) => {
            e.preventDefault();
            setResult(await api("/api/return", { battery_id: cur.battery_id, driver_id: cur.driver_id, km: Number(km), kwh_used: Number(kwh), depleted_early: depleted }));
            onDone();
          }}>
          <label className="flex flex-col gap-1.5 text-[12px] text-muted col-span-2 sm:col-span-1">Pack
            <select className="input" value={sel} onChange={(e) => setSel(Number(e.target.value))}>
              {out.map((e, i) => <option key={i} value={i}>{e.message.replace("Issued ", "")}</option>)}
            </select>
          </label>
          <label className="flex flex-col gap-1.5 text-[12px] text-muted">Driven, km<input className="input num" value={km} onChange={(e) => setKm(e.target.value)} /></label>
          <label className="flex flex-col gap-1.5 text-[12px] text-muted">Used, kWh<input className="input num" value={kwh} onChange={(e) => setKwh(e.target.value)} /></label>
          <button className="btn btn-secondary"><Undo2 size={14} strokeWidth={1.5} /> Record return</button>
          <label className="col-span-2 sm:col-span-4 flex items-center gap-2 text-[13px] text-fg2">
            <input type="checkbox" className="accent-[#7cc4e4]" checked={depleted} onChange={(e) => setDepleted(e.target.checked)} /> Depleted before the next swap
          </label>
        </form>
      )}
      {result && (
        <div className={cx("mt-4 rounded-lg border px-3 py-2.5 text-[13px] rise", result.learned ? "border-line bg-raised" : "border-warn/40 bg-warn/10")}>
          <div>{result.message}</div>
          {result.assist && <div className="text-fg2">{result.assist}</div>}
        </div>
      )}
    </section>
  );
}
