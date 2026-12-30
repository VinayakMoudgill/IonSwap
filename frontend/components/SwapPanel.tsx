"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle, ArrowRight, Check, ChevronDown, Clock, MapPin, PhoneCall, RotateCcw, ScanLine, Split,
} from "lucide-react";
import { ApiError, Demand, Evaluated, FallbackOption, Hold, OpenRequest, Option, QueueItem, Recommendation, api, cx, fmt } from "@/lib/api";
import RangeBar from "./RangeBar";

type Ctx = {
  declared_km: string; declared_reason: string; extra_passengers: number; extra_cargo_kg: number;
  hilly: boolean; traffic: string; ambient_c: number; rain: boolean;
  override_wh_per_km?: number; override_margin?: number;
};

const blank: Ctx = { declared_km: "", declared_reason: "", extra_passengers: 0, extra_cargo_kg: 0, hilly: false, traffic: "normal", ambient_c: 31, rain: false };

function fromPreset(p: Record<string, unknown>): Ctx {
  return {
    ...blank,
    declared_km: p.declared_km != null ? String(p.declared_km) : "",
    declared_reason: (p.declared_reason as string) ?? "",
    extra_passengers: (p.extra_passengers as number) ?? 0,
    extra_cargo_kg: (p.extra_cargo_kg as number) ?? 0,
    override_wh_per_km: p.override_wh_per_km as number | undefined,
    override_margin: p.override_margin as number | undefined,
  };
}

function fromContext(c: Record<string, unknown>): Ctx {
  return {
    ...fromPreset(c), hilly: !!c.hilly, rain: !!c.rain,
    traffic: (c.traffic as string) ?? blank.traffic, ambient_c: (c.ambient_c as number) ?? blank.ambient_c,
  };
}

const rid = () => "req-" + Math.random().toString(36).slice(2, 10);

export default function SwapPanel({
  driver, scanNow = false, resume, rival, onRecommendation, onDone,
}: {
  driver: QueueItem; scanNow?: boolean; resume?: Hold; rival?: string; onRecommendation: (r: Recommendation | null, hold: Hold | null) => void; onDone: () => void;
}) {
  const [ctx, setCtx] = useState<Ctx>(() => resume?.estimate.context ? fromContext(resume.estimate.context) : driver.request ? fromContext(driver.request.context) : fromPreset(driver.preset));
  const [scanned, setScanned] = useState(scanNow || !!resume);
  const [rec, setRec] = useState<Recommendation | null>(null);
  const [loading, setLoading] = useState(false);
  const [hold, setHold] = useState<Hold | null>(resume ?? null);
  const [issued, setIssued] = useState<Hold | null>(null);
  const [planned, setPlanned] = useState<{ kind: FallbackOption["kind"]; message: string } | null>(null);
  const [error, setError] = useState<{ code: string; message: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [showWhy, setShowWhy] = useState(false);
  const [showTrip, setShowTrip] = useState(false);
  const [picking, setPicking] = useState(false);
  const reqId = useRef(rid());

  const body = useMemo(() => ({
    driver_id: driver.id,
    declared_km: ctx.declared_km ? Number(ctx.declared_km) : null,
    declared_reason: ctx.declared_reason || null,
    extra_passengers: ctx.extra_passengers, extra_cargo_kg: ctx.extra_cargo_kg,
    hilly: ctx.hilly, traffic: ctx.traffic, ambient_c: ctx.ambient_c, rain: ctx.rain,
    override_wh_per_km: ctx.override_wh_per_km ?? null, override_margin: ctx.override_margin ?? null,
  }), [driver.id, ctx]);

  const run = useCallback(async (b: typeof body & { resume?: boolean } = body) => {
    setLoading(true);
    try {
      const r = await api<Recommendation>("/api/recommend", b);
      setRec(r);
      setError(null);
    } catch (e) {
      setError({ code: e instanceof ApiError ? e.code : "error", message: e instanceof Error ? e.message : "Failed" });
    } finally {
      setLoading(false);
    }
  }, [body]);

  // The page remounts this panel for every pick, so it always opens on the profile. Nothing is estimated before the scan.
  useEffect(() => {
    if (resume) run({ ...body, resume: true });
    else if (scanNow) run();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => { onRecommendation(rec, hold); }, [rec, hold, onRecommendation]);

  // Put the held packs back. A hold that already ran out has nothing left to release.
  const free = async (reason: string) => {
    if (!hold) return;
    try { await api("/api/release", { reservation_id: hold.id, reason }); } catch (e) {
      if (!(e instanceof ApiError && e.code === "no_hold")) throw e;
    }
    setHold(null);
    reqId.current = rid();
  };

  const fail = (e: unknown) =>
    setError({ code: e instanceof ApiError ? e.code : "error", message: e instanceof Error ? e.message : "Failed" });

  const reserve = async (opt: Option, override?: { reason: string; original: string }) => {
    if (!rec) return;
    setError(null); setNotice(null);
    try {
      await free(override?.reason ?? "Switched pack");
      const r = await api<{ reservation: Hold; duplicate: boolean }>("/api/reserve", {
        request_id: reqId.current, driver_id: driver.id, battery_ids: opt.pack_ids, target_kwh: rec.demand.target_kwh,
        operator_id: "OP-17", estimate: { ...rec.demand, context: rec.context }, override: override ?? null,
      });
      setHold(r.reservation);
      setPicking(false);
      if (r.duplicate) setNotice("Same request seen twice. Returned the existing hold, nothing reserved twice");
    } catch (e) {
      const err = e as ApiError;
      setError({ code: err.code, message: err.message });
      if (err.code === "conflict") {
        reqId.current = rid();
        await run();
      }
    }
  };

  const race = async () => {
    // Two terminals reserve the same pack in the same instant. The conditional update lets exactly one win.
    if (!rec?.best || !rival) return;
    setError(null); setNotice(null);
    const other = api<{ reservation: Hold }>("/api/reserve", {
      request_id: rid(), driver_id: rival, battery_ids: rec.best.pack_ids, target_kwh: 0.1, operator_id: "OP-22",
    });
    const mine = reserve(rec.best);
    const [r] = await Promise.allSettled([other, mine]);
    if (r.status === "fulfilled") {
      setNotice(`Terminal OP-22 won ${rec.best.pack_ids.join(" + ")} by a few milliseconds. Recomputed for ${driver.name}. Duplicate allocations: 0`);
      await api("/api/release", { reservation_id: r.value.reservation.id, reason: "Demo race cleanup" }).catch(() => {});
    } else {
      setNotice(`This terminal won ${rec.best.pack_ids.join(" + ")}. Terminal OP-22 was refused and told to recompute. Duplicate allocations: 0`);
    }
  };

  // Act on the chosen fallback. A shorter leg continues to the normal scan and handover.
  const fallback = async (o: FallbackOption, consent: boolean) => {
    if (!rec) return;
    setError(null); setNotice(null);
    try {
      const r = await api<{ message: string; reservation: Hold | null }>("/api/fallback", {
        request_id: reqId.current, driver_id: driver.id, kind: o.kind, pack_id: o.pack_id ?? null,
        station_id: o.station_id ?? null, next_pack_id: o.next_pack_id ?? null, consent, context: rec.context, operator_id: "OP-17",
      });
      if (o.kind === "shorter_leg") { setHold(r.reservation); setNotice(r.message); }
      else setPlanned({ kind: o.kind, message: r.message });
    } catch (e) {
      const err = e as ApiError;
      if (err.code === "options_changed" || err.code === "conflict") { reqId.current = rid(); await run(); }
      setError({ code: err.code ?? "error", message: err.message });
    }
  };

  const commit = async (scanned: string[]) => {
    if (!hold) return;
    setError(null);
    try {
      const r = await api<{ reservation: Hold }>("/api/handover", { reservation_id: hold.id, scanned_ids: scanned });
      setIssued(r.reservation);
      setHold(null);
    } catch (e) {
      const err = e as ApiError;
      setError({ code: err.code, message: err.message });
    }
  };

  const release = async () => {
    try { await free("Cancelled by operator"); await run(); setNotice(null); } catch (e) { fail(e); }
  };

  // The hold ran out: scan again for a fresh recommendation, or drop it and go back to the profile.
  const expired = async (again: boolean) => {
    try {
      await free("Hold ran out");
      setNotice(null); setPicking(false);
      if (again) await run();
      else { setRec(null); setScanned(false); }
    } catch (e) { fail(e); }
  };

  const d = rec?.demand ?? hold?.estimate;
  // Everything else that covers the trip, apart from the pack currently held or recommended.
  const current = hold?.battery_ids ?? rec?.best?.pack_ids ?? [];
  const alternatives = [rec?.best, ...(rec?.alternatives ?? [])].filter((o): o is Option => !!o && o.pack_ids.join() !== current.join());

  // A pack is held for this exact trip, so the trip cannot change under it. Cancel the hold to edit it.
  const locked = !!(hold || issued || planned);

  if (!scanned && driver.request) return (
    <RequestCard driver={driver} request={driver.request} onScan={() => { setScanned(true); run(); }} onClosed={onDone} />
  );
  if (!scanned) return <Profile driver={driver} ctx={ctx} setCtx={setCtx} onScan={() => { setScanned(true); run(); }} />;

  return (
    <div className="flex flex-col gap-4">
      {/* Identify */}
      <div className="card p-5">
        <div className="flex items-start gap-4">
          <div className="size-10 rounded-full bg-raised border border-line grid place-items-center text-[13px] text-fg2 font-medium">
            {driver.name.split(" ").map((p) => p[0]).join("")}
          </div>
          <div className="flex-1 min-w-0">
            <div className="flex items-baseline gap-2 flex-wrap">
              <h2 className="text-[18px] leading-6 font-medium">{driver.name}</h2>
              <span className="font-mono text-[12px] text-muted">{driver.vehicle_reg}</span>
            </div>
            <div className="text-[13px] text-fg2 mt-0.5">
              {driver.vehicle}{driver.packs_required > 1 ? ` · ${driver.packs_required} packs` : ""} · {driver.trips ? `${driver.trips} trips on record` : "No trips on record"}
            </div>
          </div>
          {!locked && <button className="btn btn-ghost btn-sm" onClick={() => setShowTrip((v) => !v)} aria-expanded={showTrip}>
            Trip details <ChevronDown size={14} strokeWidth={1.5} className={cx("transition-transform", showTrip && "rotate-180")} />
          </button>}
        </div>

        {d && (d.questions.length > 0 || d.flags.length > 0) && (
          <div className="mt-4 flex flex-col gap-2">
            {d.questions.map((q) => (
              <div key={q} className="rounded-lg bg-raised border border-line px-3 py-3 text-[13px] flex gap-2">
                <span className="text-accent font-medium shrink-0">Ask</span>
                <span className="text-fg">{q}</span>
              </div>
            ))}
            {d.flags.map((f) => (
              <div key={f.code} className="rounded-lg border border-line px-3 py-3 text-[13px] flex gap-2">
                <AlertTriangle size={16} strokeWidth={1.5} className={cx("shrink-0 mt-0.5", f.severity === "warn" ? "text-warn" : "text-muted")} />
                <div><div className="text-fg">{f.message}</div><div className="text-fg2">{f.action}</div></div>
              </div>
            ))}
          </div>
        )}

        {showTrip && !locked && (
          <TripForm ctx={ctx} setCtx={setCtx} onApply={() => { reqId.current = rid(); run(); }} loading={loading} />
        )}
      </div>

      {/* Demand */}
      {d && (
        <div className="card p-5 rise">
          <div className="flex items-baseline justify-between">
            <h3 className="text-[13px] text-muted">Energy to next swap</h3>
            {rec && <span className="text-[12px] text-muted num">Decided in {rec.decision_ms.toFixed(0)} ms</span>}
          </div>
          <div className="mt-3 grid grid-cols-2 sm:grid-cols-4 gap-4">
            <Fig label="Trip" value={fmt.km(d.distance_km)} sub={d.distance_source} />
            <Fig label="Energy use" value={`${d.wh_per_km.toFixed(1)} Wh/km`} sub={d.factors.length ? `${d.base_wh_per_km.toFixed(1)} + ${d.factors.map((f) => f.label.toLowerCase()).join(", ")}` : d.wh_source} />
            <Fig label="Margin" value={fmt.pct(d.margin_pct)} sub={`${fmt.km(d.margin_km)}, ${d.confidence} confidence`} />
            <Fig label="Target" value={fmt.kwh(d.target_kwh)} sub={`${d.trip_kwh.toFixed(2)} kWh × ${(1 + d.margin_pct).toFixed(2)}`} strong />
          </div>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-neg/40 bg-neg/10 px-4 py-3 text-[13px] flex gap-2 rise">
          <AlertTriangle size={16} strokeWidth={1.5} className="text-neg shrink-0 mt-0.5" />
          <div><div className="text-fg">{error.message}</div><div className="text-fg2 font-mono text-[12px] mt-0.5">{error.code}</div></div>
        </div>
      )}
      {notice && (
        <div className="rounded-xl border border-line bg-raised px-4 py-3 text-[13px] text-fg2 rise">{fmt.prose(notice)}</div>
      )}

      {/* Recommendation / hold / issued */}
      {issued ? (
        <IssuedCard hold={issued} name={driver.name} onNext={onDone} />
      ) : planned ? (
        <PlannedCard kind={planned.kind} message={planned.message} onNext={onDone} />
      ) : hold && d ? (
        <HoldCard hold={hold} demand={d} rec={rec} onCommit={commit} onRelease={release} onExpired={expired} onReject={() => setPicking(true)} />
      ) : rec?.status === "ok" && rec.best && d ? (
        <div className="card p-5 rise">
          <div className="flex items-start justify-between gap-4 flex-wrap">
            <div>
              <div className="text-[13px] text-muted">Recommended</div>
              <div className="mt-1 font-mono text-[40px] leading-[44px] tracking-[-0.02em] text-accent">{rec.best.pack_ids.join(" + ")}</div>
            </div>
            <div className="grid grid-cols-3 gap-6 text-right">
              <Fig label="Expected range" value={fmt.km(rec.best.range_km)} right />
              <Fig label="Required" value={fmt.km(d.required_km)} right />
              <Fig label="Confidence" value={fmt.pct(Math.min(rec.best.confidence, d.confidence_score))} right />
            </div>
          </div>
          <div className="mt-5"><RangeBar distance={d.distance_km} margin={d.margin_km} range={rec.best.range_km} /></div>
          <p className="mt-5 text-[15px] leading-[22px] text-fg">{fmt.prose(rec.reason)}</p>
          <div className="mt-5 flex flex-wrap items-center gap-2">
            <button className="btn btn-primary" onClick={() => reserve(rec.best!)}>
              Reserve {rec.best.pack_ids.join(" + ")} <ArrowRight size={16} strokeWidth={1.5} />
            </button>
            <button className="btn btn-secondary" onClick={() => setPicking((v) => !v)} disabled={!alternatives.length}>Choose another</button>
            <button className="btn btn-ghost ml-auto" onClick={race} disabled={!rival} title="Two terminals reserve the same pack at once">Race a second terminal</button>
          </div>
        </div>
      ) : rec?.status === "no_pack" && d ? (
        <NoPackCard rec={rec} onChoose={fallback} />
      ) : loading ? (
        <div className="card p-5 text-muted">Recommending</div>
      ) : null}

      {picking && rec && (
        <PickAlternative rec={rec} options={alternatives} onPick={(o, reason) => reserve(o, { reason, original: current.join(" + ") })}
          onCancel={() => setPicking(false)} />
      )}

      {rec && !issued && (
        <div className="card">
          <button className="w-full px-5 h-12 flex items-center justify-between text-[13px] text-fg2 hover:text-fg transition-colors" onClick={() => setShowWhy((v) => !v)} aria-expanded={showWhy}>
            <span>Why not the other packs</span>
            <span className="flex items-center gap-2 text-muted num">{rec.evaluated.filter((e) => !e.eligible || !e.meets).length} excluded or short
              <ChevronDown size={14} strokeWidth={1.5} className={cx("transition-transform", showWhy && "rotate-180")} /></span>
          </button>
          {showWhy && <WhyNot rows={rec.evaluated} best={rec.best?.pack_ids ?? []} />}
        </div>
      )}
    </div>
  );
}

function Profile({ driver, ctx, setCtx, onScan }: { driver: QueueItem; ctx: Ctx; setCtx: (c: Ctx) => void; onScan: () => void }) {
  return (
    <form className="card p-8 h-full flex flex-col" onSubmit={(e) => { e.preventDefault(); onScan(); }}>
      <div className="flex items-center gap-4">
        <div className="size-12 rounded-full bg-raised border border-line grid place-items-center text-fg2 font-medium">
          {driver.name.split(" ").map((p) => p[0]).join("")}
        </div>
        <div>
          <h2 className="text-[22px] leading-7 font-medium">{driver.name}</h2>
          <div className="font-mono text-[13px] text-muted">{driver.vehicle_reg}</div>
        </div>
      </div>
      <div className="mt-6 grid grid-cols-2 sm:grid-cols-5 gap-4">
        <Fig label="Vehicle" value={driver.vehicle} />
        <Fig label="Batteries needed" value={String(driver.packs_required)} />
        <Fig label="Trips on record" value={driver.trips ? String(driver.trips) : "None"} />
        <Fig label="Area" value={driver.zone} />
        <Fig label="Waiting" value={fmt.min(driver.wait_min)} />
      </div>
      <div className="mt-6 pt-6 border-t border-line">
        <h3 className="font-medium">Trip details</h3>
        <p className="mt-1 text-[13px] text-fg2">
          {driver.trips ? "Enter the distance if this trip is different. Leave it empty to use the driver's usual trip."
            : "This driver has no trips on record. Ask for the planned distance."}
        </p>
        <div className="mt-4 grid grid-cols-2 sm:grid-cols-4 gap-3"><TripFields ctx={ctx} setCtx={setCtx} /></div>
      </div>
      <div className="mt-auto pt-6">
        <button className="btn btn-primary"><ScanLine size={16} strokeWidth={1.5} /> Scan driver</button>
      </div>
    </form>
  );
}

/** A driver who was escalated or is waiting. Opens here instead of starting over. */
function RequestCard({ driver, request: r, onScan, onClosed }: { driver: QueueItem; request: OpenRequest; onScan: () => void; onClosed: () => void }) {
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const time = new Date(r.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const escalated = r.kind === "escalate";
  const title = escalated ? `Escalated to operations, ${time}` : r.pack_state === "available" ? `${r.pack_id} is ready`
    : r.pack_state === "charging" ? `Waiting for ${r.pack_id}, about ${fmt.min(r.ready_min ?? 0)}` : `${r.pack_id} is no longer free`;
  const detail = escalated ? "Scan again if stock has changed, or close the escalation once it is dealt with."
    : r.pack_state === "charging" ? "Scan again when it is charged. Another driver can still take it first."
    : r.pack_state === "available" ? "Scan again to check it and reserve it." : "Scan again to see what else is available.";
  const close = async () => {
    setBusy(true); setError(null);
    try { await api(`/api/drivers/${driver.id}/close`, {}); onClosed(); } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not be closed. Try again");
      setBusy(false);
    }
  };
  return (
    <div className="card p-8 h-full flex flex-col">
      <h2 className="text-[22px] leading-7 font-medium">{driver.name}</h2>
      <div className="font-mono text-[13px] text-muted">{driver.vehicle_reg}</div>
      <div className={cx("mt-8 flex items-center gap-2 font-medium", !escalated && r.pack_state === "available" ? "text-pos" : !escalated && r.pack_state === "charging" ? "text-fg" : "text-warn")}>
        {escalated ? <PhoneCall size={16} strokeWidth={1.5} /> : <Clock size={16} strokeWidth={1.5} />} {title}
      </div>
      {r.required_km != null && <p className="mt-2 text-[15px] leading-[22px]">No pack covered the {fmt.km(r.required_km)} needed, margin included</p>}
      <p className="mt-1 text-[13px] text-fg2">{detail}</p>
      {confirm ? (
        <div className="mt-6 rounded-lg border border-line bg-raised px-4 py-3">
          <div className="text-[13px]">{driver.name} will be taken off the queue. This cannot be undone</div>
          <div className="mt-3 flex flex-wrap gap-2">
            <button className="btn btn-primary btn-sm" disabled={busy} onClick={close}>Take off the queue</button>
            <button className="btn btn-ghost btn-sm" disabled={busy} onClick={() => setConfirm(false)}>Keep</button>
          </div>
        </div>
      ) : (
        <div className="mt-6 flex flex-wrap gap-2">
          <button className="btn btn-primary" onClick={onScan}><ScanLine size={16} strokeWidth={1.5} /> Scan again</button>
          <button className="btn btn-secondary" onClick={() => setConfirm(true)}>{escalated ? "Close escalation" : "Driver left"}</button>
        </div>
      )}
      {error && <div className="mt-3 text-[13px] text-neg" role="alert">{error}</div>}
    </div>
  );
}

function Fig({ label, value, sub, strong, right }: { label: string; value: string; sub?: string; strong?: boolean; right?: boolean }) {
  return (
    <div className={right ? "text-right" : ""}>
      <div className="text-[12px] text-muted">{label}</div>
      <div className={cx("mt-1 num", strong ? "text-[22px] leading-7 font-medium" : "text-[18px] leading-6")}>{value}</div>
      {sub && <div className="mt-0.5 text-[12px] leading-4 text-muted">{sub}</div>}
    </div>
  );
}

function TripForm({ ctx, setCtx, onApply, loading }: { ctx: Ctx; setCtx: (c: Ctx) => void; onApply: () => void; loading: boolean }) {
  return (
    <form className="mt-4 pt-4 border-t border-line grid grid-cols-2 sm:grid-cols-4 gap-3" onSubmit={(e) => { e.preventDefault(); onApply(); }}>
      <TripFields ctx={ctx} setCtx={setCtx} />
      <div className="flex items-end">
        <button className="btn btn-secondary w-full" disabled={loading}><RotateCcw size={14} strokeWidth={1.5} /> Recalculate</button>
      </div>
    </form>
  );
}

function TripFields({ ctx, setCtx }: { ctx: Ctx; setCtx: (c: Ctx) => void }) {
  const set = (k: keyof Ctx, v: unknown) => setCtx({ ...ctx, [k]: v });
  return (
    <>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Trip distance, km
        <input className="input num" type="number" min={1} step="any" placeholder="Usual trip" value={ctx.declared_km} onChange={(e) => set("declared_km", e.target.value)} />
      </label>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Reason if unusual
        <select className="input" value={ctx.declared_reason} onChange={(e) => set("declared_reason", e.target.value)}>
          <option value="">None given</option><option value="route_change">Route change</option>
          <option value="extra_shift">Extra shift</option><option value="long_trip">Long trip booked</option>
        </select>
      </label>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Extra passengers
        <input className="input num" type="number" min={0} value={ctx.extra_passengers} onChange={(e) => set("extra_passengers", Number(e.target.value))} />
      </label>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Extra cargo, kg
        <input className="input num" type="number" min={0} step={25} value={ctx.extra_cargo_kg} onChange={(e) => set("extra_cargo_kg", Number(e.target.value))} />
      </label>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Traffic
        <select className="input" value={ctx.traffic} onChange={(e) => set("traffic", e.target.value)}>
          <option value="light">Light</option><option value="normal">Normal</option><option value="heavy">Heavy</option>
        </select>
      </label>
      <label className="flex flex-col gap-2 text-[12px] text-muted">Air temperature, °C
        <input className="input num" type="number" value={ctx.ambient_c} onChange={(e) => set("ambient_c", Number(e.target.value))} />
      </label>
      <div className="flex items-end gap-4 text-[13px] text-fg2 h-full pb-2">
        <label className="flex items-center gap-2"><input type="checkbox" className="accent-[#7cc4e4]" checked={ctx.hilly} onChange={(e) => set("hilly", e.target.checked)} /> Hills</label>
        <label className="flex items-center gap-2"><input type="checkbox" className="accent-[#7cc4e4]" checked={ctx.rain} onChange={(e) => set("rain", e.target.checked)} /> Rain</label>
      </div>
    </>
  );
}

function HoldCard({ hold, demand, rec, onCommit, onRelease, onExpired, onReject }: {
  hold: Hold; demand: Demand; rec: Recommendation | null; onCommit: (ids: string[]) => void; onRelease: () => void; onExpired: (again: boolean) => Promise<void>; onReject: () => void;
}) {
  const [scan, setScan] = useState("");
  const [busy, setBusy] = useState(false);
  const remaining = () => (new Date(hold.expires_at).getTime() - Date.now()) / 1000;
  const [left, setLeft] = useState(remaining);
  useEffect(() => {
    const t = () => setLeft(remaining());
    t();
    const i = setInterval(t, 1000);
    return () => clearInterval(i);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hold.expires_at]);
  const ids = hold.battery_ids;
  // The held packs' own range, so the bar is right even when the reservation is reopened later.
  const held = rec?.evaluated.filter((e) => ids.includes(e.id)) ?? [];
  const range = held.length === ids.length ? held.reduce((a, e) => a + e.range_km, 0) : 0;
  const leave = async (again: boolean) => { setBusy(true); try { await onExpired(again); } finally { setBusy(false); } };
  if (left <= 0) return (
    <div className="card p-5 rise" role="status">
      <div className="flex items-center gap-2 text-warn text-[13px]"><Clock size={16} strokeWidth={1.5} /> Hold expired</div>
      <div className="mt-1 font-mono text-[40px] leading-[44px] tracking-[-0.02em] text-fg2">{ids.join(" + ")}</div>
      <p className="mt-2 text-fg2">{ids.length > 1 ? "The packs went" : "The pack went"} back to the rack. Scan again to check what is available now.</p>
      <div className="mt-5 flex flex-wrap gap-2">
        <button className="btn btn-primary" disabled={busy} onClick={() => leave(true)}>
          <ScanLine size={16} strokeWidth={1.5} /> Scan again
        </button>
        <button className="btn btn-secondary" disabled={busy} onClick={() => leave(false)}>Cancel hold</button>
      </div>
    </div>
  );
  return (
    <div className="card p-5 rise">
      <div className="flex items-center justify-between">
        <div className="text-[13px] text-muted">Reserved {hold.override ? "by override" : ""}{hold.offline_mode ? " · offline, local control" : ""}</div>
        <div className={cx("text-[13px] num inline-flex items-center gap-2", left < 30 ? "text-warn" : "text-fg2")}>
          <Clock size={14} strokeWidth={1.5} /> Hold expires in {Math.max(0, Math.floor(left / 60))}:{String(Math.max(0, Math.floor(left % 60))).padStart(2, "0")}
        </div>
      </div>
      <div className="mt-1 font-mono text-[40px] leading-[44px] tracking-[-0.02em]">{ids.join(" + ")}</div>
      {range >= demand.required_km && <div className="mt-4"><RangeBar distance={demand.distance_km} margin={demand.margin_km} range={range} /></div>}
      <div className="mt-5 text-[13px] text-fg2">Scan the pack at handover. The swap commits only if ID, status and reservation still match.</div>
      <form className="mt-3 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); onCommit(scan.split(/[\s,+]+/).filter(Boolean).map((s) => s.toUpperCase())); }}>
        <div className="relative flex-1 min-w-[200px]">
          <ScanLine size={16} strokeWidth={1.5} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted" />
          <input className="input pl-9! font-mono uppercase" placeholder={ids.join(" ")} value={scan} onChange={(e) => setScan(e.target.value)} autoFocus aria-label="Scanned pack ID" />
        </div>
        <button type="button" className="btn btn-secondary" onClick={() => setScan(ids.join(" "))}>Use scanner</button>
        <button className="btn btn-primary" disabled={!scan}><Check size={16} strokeWidth={1.5} /> Commit swap</button>
      </form>
      <div className="mt-3 flex gap-2">
        <button className="btn btn-ghost btn-sm" onClick={onReject}>Driver rejects pack</button>
        <button className="btn btn-ghost btn-sm" onClick={onRelease}>Cancel hold</button>
      </div>
    </div>
  );
}

function IssuedCard({ hold, name, onNext }: { hold: Hold; name: string; onNext: () => void }) {
  return (
    <div className="card p-5 rise">
      <div className="flex items-center gap-2 text-pos text-[13px]"><Check size={16} strokeWidth={1.5} /> Swap committed</div>
      <div className="mt-1 font-mono text-[40px] leading-[44px] tracking-[-0.02em]">{hold.battery_ids.join(" + ")}</div>
      <div className="mt-2 text-fg2">Issued to {name}. Actual use is compared with the estimate when the pack comes back.</div>
      <button className="btn btn-primary mt-5" onClick={onNext}>Next driver <ArrowRight size={16} strokeWidth={1.5} /></button>
    </div>
  );
}

const FB_ICON = { wait: Clock, station: MapPin, shorter_leg: Split, escalate: PhoneCall } as const;

const FB_ACTION = { wait: "Record wait", station: "Reserve and redirect", shorter_leg: "Reserve both packs", escalate: "Record escalation" } as const;
const FB_DONE = {
  wait: ["Wait recorded", "The driver stays in the queue. Scan them again when the pack is charged"],
  station: ["Driver redirected", "The driver has left this queue"],
  shorter_leg: ["Shorter leg agreed", ""],
  escalate: ["Escalation recorded", "The driver stays in the queue until operations respond"],
} as const;

function PlannedCard({ kind, message, onNext }: { kind: FallbackOption["kind"]; message: string; onNext: () => void }) {
  const [title, detail] = FB_DONE[kind];
  return (
    <div className="card p-5 rise" role="status">
      <div className="flex items-center gap-2 text-pos text-[13px]"><Check size={16} strokeWidth={1.5} /> {title}</div>
      <p className="mt-2 text-[15px] leading-[22px]">{fmt.prose(message)}</p>
      <div className="mt-1 text-[13px] text-fg2">{fmt.prose(detail)}</div>
      <button className="btn btn-primary mt-5" onClick={onNext}>Next driver <ArrowRight size={16} strokeWidth={1.5} /></button>
    </div>
  );
}

function NoPackCard({ rec, onChoose }: { rec: Recommendation; onChoose: (o: FallbackOption, consent: boolean) => Promise<void> }) {
  const fb = rec.fallback!;
  const [chosen, setChosen] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const picked = fb.options.find((o) => o.kind === chosen);
  return (
    <div className="card p-5 rise">
      <div className="text-[13px] text-neg">No pack qualifies</div>
      <p className="mt-2 text-[15px] leading-[22px]">{fmt.prose(rec.reason)}</p>
      <div className="mt-3 text-[13px] text-fg2 num">The incoming pack has about {fmt.km(fb.incoming_range_km)} left</div>
      {fb.capacity_shortage && (
        <div className="mt-4 rounded-lg border border-warn/40 bg-warn/10 px-3 py-3 text-[13px]">
          <div>{fb.capacity_shortage.message}</div>
          <div className="text-fg2">{fb.capacity_shortage.action}. Maintenance review: <span className="font-mono">{fb.capacity_shortage.maintenance.join(", ")}</span></div>
        </div>
      )}
      <div className="mt-5 text-[13px] text-muted">Next step</div>
      <div className="mt-2 flex flex-col gap-2">
        {fb.options.map((o: FallbackOption) => {
          const Icon = FB_ICON[o.kind];
          const on = chosen === o.kind;
          return (
            <button key={o.kind} onClick={() => setChosen(o.kind)}
              className={cx("text-left rounded-xl border px-4 py-3 flex gap-3 transition-colors",
                on ? "border-accent/60 bg-raised" : "border-line hover:bg-raised")}>
              <Icon size={16} strokeWidth={1.5} className={cx("mt-0.5 shrink-0", on ? "text-accent" : "text-muted")} />
              <div className="flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-medium">{o.title}</span>
                  {o.requires_consent && <span className="text-[12px] text-warn">Needs driver consent</span>}
                </div>
                <div className="text-[13px] text-fg2 mt-0.5">{fmt.prose(o.detail)}</div>
                {o.note && <div className="text-[13px] text-fg mt-2">{o.note}</div>}
              </div>
            </button>
          );
        })}
      </div>
      {picked && (
        <div className="mt-4 flex items-center gap-3 flex-wrap">
          {picked.requires_consent && (
            <label className="flex items-center gap-2 text-[13px] text-fg2">
              <input type="checkbox" className="accent-[#7cc4e4]" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> Driver agreed to swap twice
            </label>
          )}
          <button className="btn btn-primary" disabled={busy || (picked.requires_consent && !consent)}
            onClick={async () => { setBusy(true); try { await onChoose(picked, consent); } finally { setBusy(false); } }}>
            {FB_ACTION[picked.kind]}
          </button>
          <span className="text-[12px] text-muted">The trip requirement is never reduced without the driver agreeing</span>
        </div>
      )}
    </div>
  );
}

function PickAlternative({ rec, options, onPick, onCancel }: {
  rec: Recommendation; options: Option[]; onPick: (o: Option, reason: string) => void; onCancel: () => void;
}) {
  const [reason, setReason] = useState("Driver rejected recommended pack");
  return (
    <div className="card p-5 rise">
      <div className="flex items-center justify-between">
        <h3 className="font-medium">Choose another eligible pack</h3>
        <button className="btn btn-ghost btn-sm" onClick={onCancel}>Close</button>
      </div>
      <p className="mt-1 text-[13px] text-fg2">Only packs that pass every check and cover {fmt.km(rec.demand.required_km)} are offered. The choice is logged with operator OP-17, time and reason.</p>
      <select className="input mt-3" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Reason">
        <option>Driver rejected recommended pack</option>
        <option>Recommended pack physically damaged</option>
        <option>Operator judgement</option>
      </select>
      <div className="mt-3 flex flex-col gap-2">
        {options.map((o) => (
          <button key={o.pack_ids.join()} onClick={() => onPick(o, reason)}
            className="rounded-xl border border-line hover:bg-raised px-4 py-3 text-left transition-colors">
            <div className="flex items-baseline justify-between">
              <span className="font-mono">{o.pack_ids.join(" + ")}</span>
              <span className="text-[13px] text-fg2 num">{fmt.km(o.range_km)} range · {fmt.pct(o.confidence)} confidence</span>
            </div>
            <div className="mt-2"><RangeBar compact distance={rec.demand.distance_km} margin={rec.demand.margin_km} range={o.range_km} /></div>
          </button>
        ))}
        {!options.length && <div className="text-[13px] text-muted">No other eligible pack covers this trip</div>}
      </div>
    </div>
  );
}

function WhyNot({ rows, best }: { rows: Evaluated[]; best: string[] }) {
  const sorted = [...rows].sort((a, b) => Number(best.includes(b.id)) - Number(best.includes(a.id)) || Number(b.eligible && b.meets) - Number(a.eligible && a.meets) || b.energy_kwh - a.energy_kwh);
  return (
    <div className="border-t border-line overflow-x-auto">
      <table className="w-full text-[13px] min-w-[560px]">
        <thead>
          <tr className="text-muted text-[12px] text-left">
            <th className="font-normal px-5 py-2">Pack</th><th className="font-normal py-2 text-right">SoC</th>
            <th className="font-normal py-2 text-right">SoH</th><th className="font-normal py-2 text-right">Usable</th>
            <th className="font-normal py-2 text-right pr-4">Range</th><th className="font-normal py-2 pr-5">Outcome</th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((e) => {
            const isBest = best.includes(e.id);
            const ex = e.excluded[0];
            return (
              <tr key={e.id} className={cx("border-t border-line", isBest && "bg-raised")}>
                <td className="px-5 py-2 font-mono">{e.id}</td>
                <td className="py-2 text-right num text-fg2">{fmt.pct(e.soc)}</td>
                <td className="py-2 text-right num text-fg2">{fmt.pct(e.soh)}</td>
                <td className="py-2 text-right num">{e.energy_kwh.toFixed(2)}</td>
                <td className="py-2 text-right num pr-4">{Math.round(e.range_km)} km</td>
                <td className="py-2 pr-5">
                  {isBest ? <span className="text-accent">Recommended</span>
                    : ex ? <span className={ex.hard ? "text-neg" : "text-fg2"}>{ex.label}</span>
                    : e.meets ? <span className="text-pos">Covers, ranked lower</span>
                    : <span className="text-fg2">{e.shortfall_kwh.toFixed(2)} kWh short</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

