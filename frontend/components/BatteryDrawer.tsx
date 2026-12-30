"use client";

import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { Battery, api, cx, fmt } from "@/lib/api";

export default function BatteryDrawer({ id, onClose }: { id: string | null; onClose: () => void }) {
  const [b, setB] = useState<Battery | null>(null);
  useEffect(() => {
    if (!id) return;
    setB(null);
    api<Battery>(`/api/batteries/${id}`).then(setB).catch(() => setB(null));
  }, [id]);
  useEffect(() => {
    const k = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  if (!id) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 bg-black/50" onClick={onClose} />
      <aside className="relative w-full max-w-[440px] h-full bg-card border-l border-line overflow-y-auto rise">
        <div className="sticky top-0 bg-card/95 backdrop-blur-sm h-14 px-5 flex items-center border-b border-line">
          <div>
            <div className="font-mono text-[15px]">{id}</div>
          </div>
          <span className="ml-3 text-[12px] text-muted">Battery record</span>
          <button className="btn btn-ghost btn-sm ml-auto" onClick={onClose} aria-label="Close"><X size={16} strokeWidth={1.5} /></button>
        </div>
        {!b ? <div className="p-5 text-muted">Loading</div> : <Body b={b} />}
      </aside>
    </div>
  );
}

function Body({ b }: { b: Battery }) {
  const stat = (label: string, value: string, tone?: string) => (
    <div className="py-2.5 flex justify-between border-b border-line last:border-0">
      <span className="text-fg2">{label}</span>
      <span className={cx("num font-mono text-[13px]", tone)}>{value}</span>
    </div>
  );
  const tel = b.telemetry_age_s == null ? "None" : b.telemetry_age_s < 60 ? `${Math.round(b.telemetry_age_s)} s ago` : `${Math.round(b.telemetry_age_s / 60)} min ago`;
  const hist = b.history ?? [];

  return (
    <div className="p-5 flex flex-col gap-6">
      <section>
        <div className="flex items-baseline gap-2">
          <span className="text-[32px] leading-none font-medium num">{b.energy_kwh.toFixed(2)}</span>
          <span className="text-fg2">kWh usable</span>
        </div>
        <div className="mt-2 text-[13px] text-fg2 num">
          {b.usable_kwh_reported != null
            ? `Reported by BMS: ${b.usable_kwh_reported.toFixed(2)} kWh`
            : `${b.nominal_kwh.toFixed(1)} kWh nominal × ${fmt.pct(b.soh)} SoH × ${fmt.pct(b.soc)} SoC`}
        </div>
        {b.energy_notes.map((n) => <div key={n} className="mt-1 text-[13px] text-muted">{n}</div>)}
      </section>

      <section>
        <h3 className="text-[13px] text-muted mb-2">Safety checks</h3>
        {b.safety.length === 0 ? (
          <div className="flex items-center gap-2 text-pos text-[13px]"><span className="size-1.5 rounded-full bg-pos" /> All checks pass</div>
        ) : b.safety.map((s) => (
          <div key={s.code} className={cx("text-[13px] py-1.5 flex gap-2", s.hard ? "text-neg" : "text-warn")}>
            <span className={cx("mt-[7px] size-1.5 shrink-0 rounded-full", s.hard ? "bg-neg" : "bg-warn")} />{s.label}
          </div>
        ))}
      </section>

      <section>
        <h3 className="text-[13px] text-muted mb-1">Live record</h3>
        {stat("Status", b.status)}
        {stat("Type", b.battery_type)}
        {stat("State of charge", fmt.pct(b.soc) + (b.soc_secondary != null ? ` · alt ${fmt.pct(b.soc_secondary)}` : ""), b.soc_secondary != null && Math.abs(b.soc - b.soc_secondary) > 0.08 ? "text-warn" : "")}
        {stat("State of health", fmt.pct(b.soh), b.soh < 0.8 ? "text-warn" : "")}
        {stat("Temperature", `${b.temp_c.toFixed(1)}°C`, b.temp_c > 45 ? "text-neg" : "")}
        {stat("Internal resistance", `${b.resistance_mohm.toFixed(0)} mΩ`, b.resistance_mohm >= 60 ? "text-warn" : "")}
        {stat("Cycles", String(b.cycle_count))}
        {stat("Age", `${b.age_days} days`)}
        {stat("Telemetry", tel, b.telemetry_age_s == null || b.telemetry_age_s > 300 ? "text-warn" : "")}
        {stat("Commissioned", b.commissioned ? "Yes" : "No", b.commissioned ? "" : "text-warn")}
        {stat("Confidence", fmt.pct(b.confidence))}
        {stat("Location", b.station_id ? `Slot ${b.slot}` : "With driver")}
      </section>

      {hist.length > 0 && (
        <section>
          <div className="flex items-baseline justify-between mb-2">
            <h3 className="text-[13px] text-muted">Discharge history</h3>
            <span className="text-[12px] text-muted inline-flex gap-3">
              <span className="inline-flex items-center gap-1.5"><span className="w-3 h-0.5 bg-fg2" />Actual</span>
              <span className="inline-flex items-center gap-1.5"><span className="w-3 reqline" />Estimate</span>
            </span>
          </div>
          <HistoryChart rows={hist} />
          <div className="mt-3 text-[12px] text-muted num">
            Last {hist.length} trips. Average actual {(hist.reduce((a, r) => a + r.actual_kwh, 0) / hist.length).toFixed(2)} kWh against{" "}
            {(hist.reduce((a, r) => a + r.est_kwh, 0) / hist.length).toFixed(2)} kWh planned
          </div>
        </section>
      )}

      <section>
        <h3 className="text-[13px] text-muted mb-2">Repairs and faults</h3>
        {b.fault && <div className="text-[13px] text-neg mb-1">{b.fault}</div>}
        {(b.repairs ?? []).length === 0 && !b.fault ? <div className="text-[13px] text-fg2">None recorded</div> :
          (b.repairs ?? []).map((r, i) => (
            <div key={i} className="text-[13px] text-fg2"><span className="font-mono text-muted mr-2">{r.at.slice(0, 10)}</span>{r.note}</div>
          ))}
        {b.shortfall_count > 0 && <div className="text-[13px] text-warn mt-1">{b.shortfall_count} unexplained shortfall{b.shortfall_count > 1 ? "s" : ""}</div>}
      </section>
    </div>
  );
}

function HistoryChart({ rows }: { rows: NonNullable<Battery["history"]> }) {
  const W = 400, Hh = 120, P = 4;
  const max = Math.max(...rows.flatMap((r) => [r.actual_kwh, r.est_kwh])) * 1.1;
  const x = (i: number) => P + (i / Math.max(rows.length - 1, 1)) * (W - 2 * P);
  const y = (v: number) => Hh - P - (v / max) * (Hh - 2 * P);
  const path = (k: "actual_kwh" | "est_kwh") => rows.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(r[k]).toFixed(1)}`).join(" ");
  return (
    <svg viewBox={`0 0 ${W} ${Hh}`} className="w-full h-[120px]" preserveAspectRatio="none" role="img" aria-label="Actual against estimated energy per trip">
      {[0.25, 0.5, 0.75].map((f) => <line key={f} x1={0} x2={W} y1={Hh * f} y2={Hh * f} stroke="rgb(237 237 237 / 0.06)" />)}
      <path d={path("est_kwh")} fill="none" stroke="#7cc4e4" strokeWidth={1.25} strokeDasharray="4 3" vectorEffect="non-scaling-stroke" />
      <path d={path("actual_kwh")} fill="none" stroke="#a1a1a6" strokeWidth={1.75} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
      {rows.map((r, i) => <circle key={i} cx={x(i)} cy={y(r.actual_kwh)} r={2.5} fill="#ededed" />)}
    </svg>
  );
}
