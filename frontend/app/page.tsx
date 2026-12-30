"use client";

import { useCallback, useMemo, useState } from "react";
import { RotateCcw, Undo2, Wifi, WifiOff } from "lucide-react";
import { ApiError, Hold, OpenRequest, PackOut, QueueItem, Recommendation, api, cx, fmt, useStationState } from "@/lib/api";
import Rack, { RackLegend } from "@/components/Rack";
import SwapPanel from "@/components/SwapPanel";
import Journeys from "@/components/Journeys";
import BatteryDrawer from "@/components/BatteryDrawer";

export default function Console() {
  const { state, error, refresh, connected } = useStationState();
  const [picked, setSelected] = useState<QueueItem | null>(null);
  const [visit, setVisit] = useState({ n: 0, scan: false });
  const selected = picked?.id ?? null;
  // Every pick opens the profile again. Only the scan button starts an estimate.
  const pick = (q: QueueItem | null, scan = false) => { setSelected(q); setVisit((v) => ({ n: v.n + 1, scan })); };
  const [rec, setRec] = useState<Recommendation | null>(null);
  const [hold, setHold] = useState<Hold | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const onRecommendation = useCallback((r: Recommendation | null, h: Hold | null) => { setRec(r); setHold(h); refresh(); }, [refresh]);

  const queue = state?.queue ?? [];
  // A served driver leaves the queue, but stays on screen until the operator moves on.
  const driver = queue.find((q) => q.id === selected) ?? picked;
  // An uncommitted reservation at this station is reopened when its driver is picked again.
  const resume = driver ? state?.holds.find((h) => h.driver_id === driver.id && h.station_id === state.station.id && h.estimate?.distance_km) : undefined;
  // The "second terminal" demo needs another driver with the same vehicle and nothing reserved.
  const rival = driver ? queue.find((q) => q.id !== driver.id && q.vehicle_id === driver.vehicle_id && !state?.holds.some((h) => h.driver_id === q.id))?.id : undefined;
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
  const next = queue.find((q) => !q.request) ?? null;   // escalated and waiting drivers are already dealt with
  const unsafe = state.batteries.filter((b) => b.safety.length > 0).length;
  const ready = state.batteries.filter((b) => b.status === "available" && !b.safety.length).length;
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
          <div className="card p-2 flex flex-col gap-0.5">
            {queue.length === 0 && <div className="p-4 text-[13px] text-muted">Queue is empty. Reset the demo to load drivers.</div>}
            {queue.map((q) => (
              <button key={q.id} onClick={() => { if (!(hold && selected === q.id && Date.parse(hold.expires_at) > Date.now())) pick(q); }}
                className={cx("text-left rounded-lg px-3 py-2 transition-colors",
                  selected === q.id ? "bg-raised shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]" : "hover:bg-raised/60")}>
                <div className="flex items-baseline justify-between gap-2">
                  <span className={cx("font-medium", selected === q.id ? "text-fg" : "text-fg")}>{q.name}</span>
                  <span className="text-[12px] text-muted num shrink-0">{fmt.min(q.wait_min)}</span>
                </div>
                <div className="text-[12px] leading-4 text-muted mt-0.5 truncate">{q.vehicle} · {q.scenario}</div>
                {q.request && <RequestLine r={q.request} />}
              </button>
            ))}
          </div>
          <p className="px-1 pt-3 text-[12px] leading-4 text-muted">Each driver shows a case from the design notes. Pick one to see their details, then scan them.</p>
        </section>

        {/* Swap */}
        <section aria-label="Swap" className="min-w-0">
          {driver ? (
            <SwapPanel key={`${driver.id}-${visit.n}`} driver={driver} scanNow={visit.scan} resume={resume} rival={rival} onRecommendation={onRecommendation}
              onDone={() => { pick(queue.find((q) => q.id !== driver.id && !q.request) ?? queue.find((q) => q.id !== driver.id) ?? null); refresh(); }} />
          ) : (
            <div className="card p-8 h-full flex flex-col">
              <div className="text-[13px] text-muted">Identify</div>
              <h2 className="mt-2 text-[22px] leading-7 font-medium max-w-[28ch]">Scan a driver to find the pack that covers their next trip</h2>
              <div className="mt-6">
                <button className="btn btn-primary" onClick={() => pick(next, true)} disabled={!next}>Scan {next?.name ?? "driver"}</button>
              </div>
              <ol className="mt-auto pt-8">
                {[
                  ["Estimate the energy to the next swap", "From the declared trip or the driver's usual pattern", queue.length, "waiting"],
                  ["Remove unsafe and unverified packs", "Faults, heat and missing telemetry", unsafe, "set aside"],
                  ["Pick the smallest pack that still covers the trip", "Bigger packs stay free for longer trips", ready, "ready"],
                ].map(([title, detail, n, unit]) => (
                  <li key={title} className="py-4 border-t border-line flex items-center justify-between gap-6">
                    <div>
                      <div>{title}</div>
                      <div className="text-[13px] text-muted">{detail}</div>
                    </div>
                    <div className="shrink-0 w-20 text-right">
                      <div className="text-[18px] leading-6 num">{n}</div>
                      <div className="text-[12px] leading-4 text-muted">{unit}</div>
                    </div>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </section>
      </div>

      <Journeys journeys={state.journeys} here={state.station.name} onDone={refresh} />

      {/* Rack */}
      <section className="mt-6 card p-5" aria-label="Rack">
        <div className="flex flex-wrap items-baseline justify-between gap-3 mb-5">
          <div className="flex items-baseline gap-3">
            <h2 className="font-medium">Rack</h2>
            {showDemand && <span className="text-[13px] text-fg2 num">Needs {fmt.km(rec.demand.required_km)}{rec.driver.packs_required > 1 ? ` across ${rec.driver.packs_required} packs` : ""} · {fmt.kwh(rec.demand.target_kwh)}</span>}
          </div>
          <RackLegend withTarget={!!showDemand} withBest={best.length > 0} />
        </div>
        <Rack batteries={state.batteries} evaluated={showDemand ? rec.evaluated : undefined} best={best} held={held}
          targetPerPack={perPack} whPerKm={showDemand ? rec.demand.wh_per_km : undefined} onOpen={setOpen}
          lineLabel={showDemand ? `${Math.round(rec.demand.required_km)} km` : undefined} />
      </section>

      <div className="mt-6 grid grid-cols-1 lg:grid-cols-[minmax(0,1fr)_420px] gap-6">
        <Returns onDone={refresh} out={state.out} />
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

function RequestLine({ r }: { r: OpenRequest }) {
  const [tone, text] = r.kind === "escalate" ? ["text-warn", `Escalated · ${fmt.ago(r.at)}`]
    : r.pack_state === "available" ? ["text-pos", `${r.pack_id} is ready`]
    : r.pack_state === "charging" ? ["text-fg2", `Waiting for ${r.pack_id} · ${fmt.min(r.ready_min ?? 0)}`]
    : ["text-warn", `${r.pack_id} is no longer free`];
  return <div className={cx("text-[12px] leading-4 mt-1 num", tone)}>{text}</div>;
}

function Connectivity({ online, local, live, onChange }: { online: boolean; local: boolean; live: boolean; onChange: () => void }) {
  const set = async (o: boolean, l: boolean) => { await api("/api/station/online", { online: o, local_authority: l }); onChange(); };
  const mode = online ? "online" : local ? "local" : "paused";
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="inline-flex items-center gap-2 text-[12px] text-muted" title={live ? "Live updates connected" : "Reconnecting"}>
        <span className={cx("size-1.5 rounded-full", live ? "bg-pos live-dot" : "bg-muted")} />{live ? "Live" : "Reconnecting"}
      </span>
      <div className="flex flex-wrap rounded-lg bg-deep border border-line p-0.5 text-[12px]">
        {([["online", "Online", Wifi], ["local", "Offline, local", WifiOff], ["paused", "Offline, unverified", WifiOff]] as const).map(([k, label, Icon]) => (
          <button key={k} onClick={() => set(k === "online", k !== "paused")}
            className={cx("h-7 px-3 rounded-md inline-flex items-center gap-2 transition-colors",
              mode === k ? "bg-raised text-fg" : "text-muted hover:text-fg2")}>
            <Icon size={14} strokeWidth={1.5} />{label}
          </button>
        ))}
      </div>
    </div>
  );
}

function Returns({ onDone, out }: { onDone: () => void; out: PackOut[] }) {
  const [sel, setSel] = useState<string | null>(null);
  const [result, setResult] = useState<{ message: string; learned: boolean; assist?: string } | null>(null);
  const cur = out.find((o) => o.id === sel) ?? out[0];
  return (
    <section className="card p-5" aria-label="Returns">
      <div className="flex items-baseline justify-between">
        <h2 className="font-medium">Returns</h2>
      </div>
      <p className="mt-1 text-[13px] text-fg2">When a pack comes back, actual use is compared with the estimate. Unusual shortfalls are investigated before the model learns from them.</p>
      {out.length === 0 ? (
        <div className="mt-4 text-[13px] text-muted">No packs out yet. Commit a swap to record its return here.</div>
      ) : (
        <ReturnForm key={cur.id} cur={cur} out={out} onSelect={(id) => { setSel(id); setResult(null); }}
          onResult={(r) => { setResult(r); onDone(); }} />
      )}
      {result && (
        <div className={cx("mt-4 rounded-lg border px-3 py-3 text-[13px] rise", result.learned ? "border-line bg-raised" : "border-warn/40 bg-warn/10")}>
          <div>{fmt.prose(result.message)}</div>
          {result.assist && <div className="text-fg2">{result.assist}</div>}
        </div>
      )}
    </section>
  );
}

/** Starts from the planned trip, so the operator only corrects what was different. */
function ReturnForm({ cur, out, onSelect, onResult }: {
  cur: PackOut; out: PackOut[]; onSelect: (id: string) => void; onResult: (r: { message: string; learned: boolean; assist?: string }) => void;
}) {
  const [km, setKm] = useState(String(cur.km));
  const [kwh, setKwh] = useState(String(cur.kwh));
  const [depleted, setDepleted] = useState(false);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      onResult(await api("/api/return", { battery_id: cur.battery_ids[0], driver_id: cur.driver_id, km: Number(km), kwh_used: Number(kwh), depleted_early: depleted }));
    } catch (e) {
      onResult({ learned: false, message: e instanceof ApiError ? e.message : "The return could not be recorded. Try again" });
    } finally { setBusy(false); }
  };
  return (
    <form className="mt-4 grid grid-cols-2 sm:grid-cols-[1.4fr_1fr_1fr_auto] gap-3 items-end" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <label className="flex flex-col gap-2 text-[12px] text-muted col-span-2 sm:col-span-1">Pack
        <select className="input" value={cur.id} onChange={(e) => onSelect(e.target.value)}>
          {out.map((o) => <option key={o.id} value={o.id}>{o.battery_ids.join(" + ")} from {o.driver}</option>)}
        </select>
      </label>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Driven, km
        <input className="input num" type="number" min={1} step="any" required value={km} onChange={(e) => setKm(e.target.value)} /></label>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Used, kWh
        <input className="input num" type="number" min={0.01} step="any" required value={kwh} onChange={(e) => setKwh(e.target.value)} /></label>
      <button className="btn btn-secondary" disabled={busy}><Undo2 size={14} strokeWidth={1.5} /> Record return</button>
      <label className="col-span-2 sm:col-span-4 flex items-center gap-2 text-[13px] text-fg2">
        <input type="checkbox" className="accent-[#7cc4e4]" checked={depleted} onChange={(e) => setDepleted(e.target.checked)} /> Depleted before the next swap
      </label>
    </form>
  );
}
