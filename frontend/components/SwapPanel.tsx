"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle, ArrowRight, Check, ChevronDown, Clock, MapPin, PhoneCall, RotateCcw, ScanLine, Split,
} from "lucide-react";
import { ApiError, Evaluated, FallbackOption, Hold, Option, QueueItem, Recommendation, api, cx, fmt } from "@/lib/api";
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

const rid = () => "req-" + Math.random().toString(36).slice(2, 10);

export default function SwapPanel({
  driver, onRecommendation, onDone,
}: {
  driver: QueueItem; onRecommendation: (r: Recommendation | null, hold: Hold | null) => void; onDone: () => void;
}) {
  const [ctx, setCtx] = useState<Ctx>(() => fromPreset(driver.preset));
  const [rec, setRec] = useState<Recommendation | null>(null);
  const [loading, setLoading] = useState(false);
  const [hold, setHold] = useState<Hold | null>(null);
  const [issued, setIssued] = useState<Hold | null>(null);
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

  const run = useCallback(async (b = body) => {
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

  // New driver selected: reset and recommend with their preset.
  useEffect(() => {
    const c = fromPreset(driver.preset);
    setCtx(c); setHold(null); setIssued(null); setError(null); setNotice(null); setPicking(false); setShowWhy(false);
    setShowTrip(false);
    reqId.current = rid();
    run({ ...body, ...{
      declared_km: c.declared_km ? Number(c.declared_km) : null, declared_reason: c.declared_reason || null,
      extra_passengers: c.extra_passengers, extra_cargo_kg: c.extra_cargo_kg,
      override_wh_per_km: c.override_wh_per_km ?? null, override_margin: c.override_margin ?? null,
      hilly: false, traffic: "normal", ambient_c: 31, rain: false,
    } });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [driver.id]);

  useEffect(() => { onRecommendation(rec, hold); }, [rec, hold, onRecommendation]);

  const reserve = async (opt: Option, override?: { reason: string; original: string }) => {
    if (!rec) return;
    setError(null); setNotice(null);
    try {
      if (hold) {
        await api("/api/release", { reservation_id: hold.id, reason: override?.reason ?? "Switched pack" });
        setHold(null);
        reqId.current = rid();
      }
      const r = await api<{ reservation: Hold; duplicate: boolean }>("/api/reserve", {
        request_id: reqId.current, driver_id: driver.id, battery_ids: opt.pack_ids, target_kwh: rec.demand.target_kwh,
        operator_id: "OP-17", estimate: rec.demand, override: override ?? null,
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
    if (!rec?.best) return;
    setError(null); setNotice(null);
    const rival = api<{ reservation: Hold }>("/api/reserve", {
      request_id: rid(), driver_id: "D02", battery_ids: rec.best.pack_ids, target_kwh: 0.1, operator_id: "OP-22",
    });
    const mine = reserve(rec.best);
    const [r] = await Promise.allSettled([rival, mine]);
    if (r.status === "fulfilled") {
      setNotice(`Terminal OP-22 won ${rec.best.pack_ids.join(" + ")} by a few milliseconds. Recomputed for ${driver.name}. Duplicate allocations: 0`);
      await api("/api/release", { reservation_id: r.value.reservation.id, reason: "Demo race cleanup" }).catch(() => {});
    } else {
      setNotice(`This terminal won ${rec.best.pack_ids.join(" + ")}. Terminal OP-22 was refused and told to recompute. Duplicate allocations: 0`);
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
    if (!hold) return;
    await api("/api/release", { reservation_id: hold.id, reason: "Cancelled by operator" });
    setHold(null);
    reqId.current = rid();
    run();
  };

  const d = rec?.demand;
  const alternatives: Option[] = useMemo(() => {
    if (!rec) return [];
    return rec.alternatives;
  }, [rec]);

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
          <button className="btn btn-ghost btn-sm" onClick={() => setShowTrip((v) => !v)} aria-expanded={showTrip}>
            Trip details <ChevronDown size={14} strokeWidth={1.5} className={cx("transition-transform", showTrip && "rotate-180")} />
          </button>
        </div>

        {d && (d.questions.length > 0 || d.flags.length > 0) && (
          <div className="mt-4 flex flex-col gap-2">
            {d.questions.map((q) => (
              <div key={q} className="rounded-lg bg-raised border border-line px-3 py-2.5 text-[13px] flex gap-2.5">
                <span className="text-accent font-medium shrink-0">Ask</span>
                <span className="text-fg">{q}</span>
              </div>
            ))}
            {d.flags.map((f) => (
              <div key={f.code} className="rounded-lg border border-line px-3 py-2.5 text-[13px] flex gap-2.5">
                <AlertTriangle size={16} strokeWidth={1.5} className={cx("shrink-0 mt-0.5", f.severity === "warn" ? "text-warn" : "text-muted")} />
                <div><div className="text-fg">{f.message}</div><div className="text-fg2">{f.action}</div></div>
              </div>
            ))}
          </div>
        )}

        {showTrip && (
          <TripForm ctx={ctx} setCtx={setCtx} onApply={() => { reqId.current = rid(); run(); }} loading={loading} />
        )}
      </div>

      {/* Demand */}
      {d && (
        <div className="card p-5 rise">
          <div className="flex items-baseline justify-between">
            <h3 className="text-[13px] text-muted">Energy to next swap</h3>
            <span className="text-[12px] text-muted num">Decided in {rec!.decision_ms.toFixed(0)} ms</span>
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
        <div className="rounded-xl border border-neg/40 bg-neg/10 px-4 py-3 text-[13px] flex gap-2.5 rise">
          <AlertTriangle size={16} strokeWidth={1.5} className="text-neg shrink-0 mt-0.5" />
          <div><div className="text-fg">{error.message}</div><div className="text-fg2 font-mono text-[12px] mt-0.5">{error.code}</div></div>
        </div>
      )}
      {notice && (
        <div className="rounded-xl border border-line bg-raised px-4 py-3 text-[13px] text-fg2 rise">{notice}</div>
      )}

      {/* Recommendation / hold / issued */}
      {issued ? (
        <IssuedCard hold={issued} name={driver.name} onNext={onDone} />
      ) : hold && rec ? (
        <HoldCard hold={hold} rec={rec} onCommit={commit} onRelease={release} onReject={() => setPicking(true)} />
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
          <p className="mt-5 text-[15px] leading-[22px] text-fg">{rec.reason}</p>
          <div className="mt-5 flex flex-wrap items-center gap-2">
            <button className="btn btn-primary" onClick={() => reserve(rec.best!)}>
              Reserve {rec.best.pack_ids.join(" + ")} <ArrowRight size={16} strokeWidth={1.5} />
            </button>
            <button className="btn btn-secondary" onClick={() => setPicking((v) => !v)} disabled={!alternatives.length}>Choose another</button>
            <button className="btn btn-ghost ml-auto" onClick={race} title="Two terminals reserve the same pack at once">Race a second terminal</button>
          </div>
        </div>
      ) : rec?.status === "no_pack" && d ? (
        <NoPackCard rec={rec} />
      ) : loading ? (
        <div className="card p-5 text-muted">Recommending</div>
      ) : null}

      {picking && rec && (
        <PickAlternative rec={rec} options={alternatives} onPick={(o, reason) => reserve(o, { reason, original: rec.best!.pack_ids.join(" + ") })}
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
  const set = (k: keyof Ctx, v: unknown) => setCtx({ ...ctx, [k]: v });
  return (
    <form className="mt-4 pt-4 border-t border-line grid grid-cols-2 sm:grid-cols-4 gap-3" onSubmit={(e) => { e.preventDefault(); onApply(); }}>
      <label className="flex flex-col gap-1.5 text-[12px] text-muted">Declared distance
        <input className="input num" inputMode="decimal" placeholder="Usual pattern" value={ctx.declared_km} onChange={(e) => set("declared_km", e.target.value)} />
      </label>
      <label className="flex flex-col gap-1.5 text-[12px] text-muted">Reason if unusual
        <select className="input" value={ctx.declared_reason} onChange={(e) => set("declared_reason", e.target.value)}>
          <option value="">None given</option><option value="route_change">Route change</option>
          <option value="extra_shift">Extra shift</option><option value="long_trip">Long trip booked</option>
        </select>
      </label>
      <label className="flex flex-col gap-1.5 text-[12px] text-muted">Extra passengers
        <input className="input num" type="number" min={0} value={ctx.extra_passengers} onChange={(e) => set("extra_passengers", Number(e.target.value))} />
      </label>
      <label className="flex flex-col gap-1.5 text-[12px] text-muted">Extra cargo, kg
        <input className="input num" type="number" min={0} step={25} value={ctx.extra_cargo_kg} onChange={(e) => set("extra_cargo_kg", Number(e.target.value))} />
      </label>
      <label className="flex flex-col gap-1.5 text-[12px] text-muted">Traffic
        <select className="input" value={ctx.traffic} onChange={(e) => set("traffic", e.target.value)}>
          <option value="light">Light</option><option value="normal">Normal</option><option value="heavy">Heavy</option>
        </select>
      </label>
      <label className="flex flex-col gap-1.5 text-[12px] text-muted">Air temperature, °C
        <input className="input num" type="number" value={ctx.ambient_c} onChange={(e) => set("ambient_c", Number(e.target.value))} />
      </label>
      <div className="flex items-end gap-4 text-[13px] text-fg2 h-full pb-2">
        <label className="flex items-center gap-2"><input type="checkbox" className="accent-[#7cc4e4]" checked={ctx.hilly} onChange={(e) => set("hilly", e.target.checked)} /> Hills</label>
        <label className="flex items-center gap-2"><input type="checkbox" className="accent-[#7cc4e4]" checked={ctx.rain} onChange={(e) => set("rain", e.target.checked)} /> Rain</label>
      </div>
      <div className="flex items-end">
        <button className="btn btn-secondary w-full" disabled={loading}><RotateCcw size={14} strokeWidth={1.5} /> Recalculate</button>
      </div>
    </form>
  );
}

function HoldCard({ hold, rec, onCommit, onRelease, onReject }: {
  hold: Hold; rec: Recommendation; onCommit: (ids: string[]) => void; onRelease: () => void; onReject: () => void;
}) {
  const [scan, setScan] = useState("");
  const [left, setLeft] = useState(0);
  useEffect(() => {
    const t = () => setLeft((new Date(hold.expires_at).getTime() - Date.now()) / 1000);
    t();
    const i = setInterval(t, 1000);
    return () => clearInterval(i);
  }, [hold.expires_at]);
  const ids = hold.battery_ids;
  const opt = [rec.best, ...rec.alternatives].find((o) => o && o.pack_ids.join() === ids.join());
  return (
    <div className="card p-5 rise">
      <div className="flex items-center justify-between">
        <div className="text-[13px] text-muted">Reserved {hold.override ? "by override" : ""}{hold.offline_mode ? " · offline, local control" : ""}</div>
        <div className={cx("text-[13px] num inline-flex items-center gap-1.5", left < 30 ? "text-warn" : "text-fg2")}>
          <Clock size={14} strokeWidth={1.5} /> Hold expires in {Math.max(0, Math.floor(left / 60))}:{String(Math.max(0, Math.floor(left % 60))).padStart(2, "0")}
        </div>
      </div>
      <div className="mt-1 font-mono text-[40px] leading-[44px] tracking-[-0.02em]">{ids.join(" + ")}</div>
      {opt && <div className="mt-4"><RangeBar distance={rec.demand.distance_km} margin={rec.demand.margin_km} range={opt.range_km} /></div>}
      <div className="mt-5 text-[13px] text-fg2">Scan the pack at handover. The swap commits only if ID, status and reservation still match</div>
      <form className="mt-3 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); onCommit(scan.split(/[\s,+]+/).filter(Boolean).map((s) => s.toUpperCase())); }}>
        <div className="relative flex-1 min-w-[200px]">
          <ScanLine size={16} strokeWidth={1.5} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted" />
          <input className="input pl-9 font-mono uppercase" placeholder={ids.join(" ")} value={scan} onChange={(e) => setScan(e.target.value)} autoFocus aria-label="Scanned pack ID" />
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
      <div className="mt-2 text-fg2">Issued to {name}. Actual use is compared with the estimate when the pack comes back</div>
      <button className="btn btn-primary mt-5" onClick={onNext}>Next driver <ArrowRight size={16} strokeWidth={1.5} /></button>
    </div>
  );
}

const FB_ICON = { wait: Clock, station: MapPin, shorter_leg: Split, escalate: PhoneCall } as const;

function NoPackCard({ rec }: { rec: Recommendation }) {
  const fb = rec.fallback!;
  const [chosen, setChosen] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);
  return (
    <div className="card p-5 rise">
      <div className="text-[13px] text-neg">No pack qualifies</div>
      <p className="mt-2 text-[15px] leading-[22px]">{rec.reason}</p>
      <div className="mt-3 text-[13px] text-fg2 num">The incoming pack has about {fmt.km(fb.incoming_range_km)} left</div>
      {fb.capacity_shortage && (
        <div className="mt-4 rounded-lg border border-warn/40 bg-warn/10 px-3 py-2.5 text-[13px]">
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
              <Icon size={18} strokeWidth={1.5} className={cx("mt-0.5 shrink-0", on ? "text-accent" : "text-muted")} />
              <div className="flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-medium">{o.title}</span>
                  {o.requires_consent && <span className="text-[12px] text-warn">Needs driver consent</span>}
                </div>
                <div className="text-[13px] text-fg2 mt-0.5">{o.detail}</div>
              </div>
            </button>
          );
        })}
      </div>
      {chosen && (
        <div className="mt-4 flex items-center gap-3 flex-wrap">
          {fb.options.find((o) => o.kind === chosen)?.requires_consent && (
            <label className="flex items-center gap-2 text-[13px] text-fg2">
              <input type="checkbox" className="accent-[#7cc4e4]" checked={consent} onChange={(e) => setConsent(e.target.checked)} /> Driver agreed to a shorter first leg
            </label>
          )}
          <button className="btn btn-primary" disabled={fb.options.find((o) => o.kind === chosen)?.requires_consent && !consent}>
            {chosen === "escalate" ? "Contact operations" : chosen === "station" ? "Reserve and redirect" : chosen === "wait" ? "Hold for driver" : "Confirm plan"}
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
      <p className="mt-1 text-[13px] text-fg2">Only packs that pass every check and cover {fmt.km(rec.demand.required_km)} are offered. The choice is logged with operator OP-17, time and reason</p>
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

