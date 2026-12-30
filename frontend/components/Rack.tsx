"use client";

import { Battery, Evaluated, cx, fmt } from "@/lib/api";

const H = 132; // gauge height in px
const SCALE = 5; // kWh at full gauge height

type Look = { fill: string; border: string; label: string; tone: string; hatch?: string; dim?: boolean };

function look(b: Battery, ev: Evaluated | undefined, best: string[], held: Set<string>): Look {
  const hard = b.safety.some((x) => x.hard);
  if (best.includes(b.id)) return { fill: "var(--color-accent)", border: "var(--color-accent)", label: "Recommended", tone: "text-accent" };
  if (hard) return { fill: "rgb(229 72 77 / 0.55)", border: "rgb(229 72 77 / 0.5)", label: b.fault ? "Fault" : "Too hot", tone: "text-neg", hatch: "rgb(229 72 77 / 0.25)" };
  if (b.safety.length) return { fill: "rgb(224 168 74 / 0.45)", border: "rgb(224 168 74 / 0.4)", label: "Unverified", tone: "text-warn", hatch: "rgb(224 168 74 / 0.2)" };
  if (b.status === "quarantined") return { fill: "rgb(161 161 166 / 0.25)", border: "rgb(237 237 237 / 0.1)", label: "Quarantined", tone: "text-muted", hatch: "rgb(237 237 237 / 0.06)" };
  if (b.status === "reserved" || held.has(b.id)) return { fill: "rgb(237 237 237 / 0.55)", border: "rgb(237 237 237 / 0.5)", label: "Reserved", tone: "text-fg" };
  if (b.status === "charging") return { fill: "rgb(161 161 166 / 0.35)", border: "rgb(237 237 237 / 0.1)", label: "Charging", tone: "text-fg2" };
  if (ev && ev.excluded.some((x) => x.code === "incompatible")) return { fill: "rgb(161 161 166 / 0.3)", border: "rgb(237 237 237 / 0.08)", label: "Other type", tone: "text-muted", dim: true };
  if (ev && ev.meets && ev.eligible) return { fill: "rgb(76 195 138 / 0.7)", border: "rgb(76 195 138 / 0.45)", label: "Covers", tone: "text-pos" };
  if (ev && ev.eligible && !ev.meets) return { fill: "rgb(161 161 166 / 0.5)", border: "rgb(237 237 237 / 0.1)", label: "Short", tone: "text-fg2" };
  return { fill: "rgb(237 237 237 / 0.7)", border: "rgb(237 237 237 / 0.12)", label: "Ready", tone: "text-fg2" };
}

export default function Rack({
  batteries, evaluated, best = [], targetPerPack, whPerKm, onOpen, held = new Set(), lineLabel,
}: {
  batteries: Battery[]; evaluated?: Evaluated[]; best?: string[]; targetPerPack?: number; whPerKm?: number;
  onOpen: (id: string) => void; held?: Set<string>; lineLabel?: string;
}) {
  const evById = new Map((evaluated ?? []).map((e) => [e.id, e]));
  const rows: Battery[][] = [];
  for (let i = 0; i < batteries.length; i += 10) rows.push(batteries.slice(i, i + 10));
  const lineY = targetPerPack ? Math.min(targetPerPack / SCALE, 1) * H : null;

  return (
    <div className="overflow-x-auto -mx-1 px-1 -mt-3 pt-3 -mb-2 pb-2">
      <div className="min-w-[880px] flex flex-col gap-6">
        {rows.map((row, ri) => (
          <div key={ri} className={cx("relative", lineY != null && "pr-14")}>
            <div className="grid grid-cols-10 gap-3">
              {row.map((b) => {
                const ev = evById.get(b.id);
                const l = look(b, ev, best, held);
                const kwh = ev?.energy_kwh ?? b.energy_kwh;
                const h = Math.max(Math.min(kwh / SCALE, 1) * H, 3);
                const cap = (b.nominal_kwh / SCALE) * H;
                const well = cap - 6; // inside of the casing
                const range = whPerKm ? (kwh * 1000) / whPerKm : null;
                return (
                  <button key={b.id} onClick={() => onOpen(b.id)}
                    className="group flex flex-col text-left rounded-xl p-1 -m-1 transition-colors hover:bg-raised"
                    aria-label={`${b.id}, ${l.label}, ${kwh.toFixed(2)} kWh`}>
                    <div className={cx("relative mx-auto w-full", l.dim && "opacity-45")} style={{ height: H }}>
                      {/* casing at nominal capacity */}
                      <div className="absolute inset-x-0 bottom-0 rounded-lg bg-deep"
                        style={{ height: cap, border: `1px solid ${l.border}` }} />
                      {/* usable energy: its top edge sits at the true value, so it reads against the requirement line */}
                      <div className="absolute inset-x-[3px] bottom-[3px] rounded-[5px] overflow-hidden" style={{ height: well }}>
                        <div className="h-full rounded-[5px] transition-transform duration-500 ease-out"
                          style={{
                            transform: `translateY(${well - Math.min(Math.max(h - 3, 2), well)}px)`,
                            background: l.hatch
                              ? `repeating-linear-gradient(135deg, ${l.fill} 0 6px, ${l.hatch} 6px 12px)`
                              : l.fill,
                          }} />
                      </div>
                      {/* terminals */}
                      <div className="absolute left-[22%] w-[18%] h-[4px] rounded-t-[2px]" style={{ bottom: cap, background: l.border }} />
                      <div className="absolute right-[22%] w-[18%] h-[4px] rounded-t-[2px]" style={{ bottom: cap, background: l.border }} />
                    </div>
                    <div className="mt-2 font-mono text-[12px] leading-4 text-fg num">{b.id}</div>
                    <div className={cx("w-full text-[12px] leading-4 num truncate", l.tone)}>
                      {range != null && !l.dim && !b.safety.length && b.status !== "charging" && b.status !== "quarantined"
                        ? `${Math.round(range)} km` : l.label}
                    </div>
                    {l.label === "Charging" && b.charge_eta_min != null && (
                      <div className="text-[12px] leading-4 num text-muted">{fmt.min(b.charge_eta_min)} left</div>
                    )}
                  </button>
                );
              })}
            </div>
            {lineY != null && (
              <div className="pointer-events-none absolute inset-x-0 z-10 flex items-center -translate-y-1/2" style={{ top: H - lineY }}>
                <div className="reqline reqline-over flex-1" />
                <span className="w-14 shrink-0 text-right text-[12px] leading-4 font-mono text-accent num">{lineLabel}</span>
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

export function RackLegend({ withTarget, withBest }: { withTarget: boolean; withBest: boolean }) {
  const Item = ({ c, t, hatch }: { c: string; t: string; hatch?: boolean }) => (
    <span className="inline-flex items-center gap-2">
      <span className="size-2.5 rounded-[3px]" style={{ background: hatch ? `repeating-linear-gradient(135deg, ${c} 0 2px, transparent 2px 4px)` : c }} />
      {t}
    </span>
  );
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[12px] text-muted">
      {withTarget && (
        <span className="inline-flex items-center gap-2"><span className="w-4 reqline" /> Needed for this trip</span>
      )}
      {withBest && <Item c="var(--color-accent)" t="Recommended" />}
      {!withTarget && <Item c="rgb(237 237 237 / 0.7)" t="Ready" />}
      {withTarget && <Item c="rgb(76 195 138 / 0.8)" t="Covers" />}
      <Item c="rgb(229 72 77 / 0.7)" t="Blocked" hatch />
      <Item c="rgb(224 168 74 / 0.7)" t="Unverified" hatch />
      <Item c="rgb(161 161 166 / 0.5)" t={withTarget ? "Charging or short" : "Charging"} />
    </div>
  );
}
