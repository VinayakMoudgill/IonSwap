"use client";

import { useState } from "react";
import { AlertTriangle, ArrowRight, Check, ScanLine } from "lucide-react";
import { ApiError, Journey, api, cx, fmt } from "@/lib/api";

/** Trips covered by two packs: first leg, swap at another station, last leg. */
export default function Journeys({ journeys, here, onDone }: { journeys: Journey[]; here: string; onDone: () => void }) {
  if (!journeys.length) return null;
  return (
    <section className="mt-6 card p-5" aria-label="Journeys">
      <h2 className="font-medium">Two-pack journeys</h2>
      <div className="mt-4 flex flex-col divide-y divide-[rgb(237_237_237/0.08)]">
        {journeys.map((j) => <Row key={j.id} j={j} here={here} onDone={onDone} />)}
      </div>
    </section>
  );
}

const STATUS = { leg1: "On the first leg", leg2: "On the last leg", complete: "Journey complete" } as const;

function Row({ j, here, onDone }: { j: Journey; here: string; onDone: () => void }) {
  const [scan, setScan] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const first = j.first_packs.join(" + "), second = j.second_packs.join(" + ");
  const act = async (path: string, body: unknown = {}) => {
    setBusy(true); setError(null);
    try { await api(path, body); setScan(""); } catch (e) {
      setError(e instanceof ApiError ? e.message : "The station could not be reached. Try again");
    } finally { setBusy(false); onDone(); }
  };

  return (
    <div className="py-5 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className="font-medium">{j.driver}</span>
        <span className={cx("text-[13px] inline-flex items-center gap-2", j.status === "complete" ? "text-pos" : "text-fg2")} role="status">
          {j.status === "complete" && <Check size={14} strokeWidth={1.5} />}{STATUS[j.status]}
        </span>
      </div>

      {/* The trip to scale, with the requirement line where the second swap happens */}
      <div className="mt-4 flex">
        <Leg km={j.leg1_km} pack={first} place={here} state={j.status === "leg1" ? "now" : "done"} />
        <div className="reqline-v shrink-0 h-12 -mt-2" />
        <Leg km={j.leg2_km} pack={second} place={j.station} state={j.status === "leg1" ? "next" : j.status === "leg2" ? "now" : "done"} last />
      </div>

      {j.status === "leg1" && (j.second.status === "held" ? (
        <>
          <p className="mt-4 text-[13px] text-fg2">
            {second} is held at {j.station} until {new Date(j.second.expires_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })}.
            When {j.driver} arrives, scan it to swap. {first} stays there to charge.
          </p>
          <form className="mt-3 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault();
            act("/api/handover", { reservation_id: j.second.id, scanned_ids: scan.split(/[\s,+]+/).filter(Boolean).map((x) => x.toUpperCase()) }); }}>
            <div className="relative flex-1 min-w-[200px]">
              <ScanLine size={16} strokeWidth={1.5} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted" />
              <input className="input pl-9! font-mono uppercase" placeholder={second} value={scan} onChange={(e) => setScan(e.target.value)}
                aria-label={`Scanned pack ID at ${j.station}`} />
            </div>
            <button type="button" className="btn btn-secondary" onClick={() => setScan(j.second_packs.join(" "))}>Use scanner</button>
            <button className="btn btn-primary" disabled={!scan || busy}><Check size={16} strokeWidth={1.5} /> Commit second swap</button>
          </form>
        </>
      ) : (
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <span className="text-[13px] text-warn">The hold on {second} ran out</span>
          <button className="btn btn-secondary" disabled={busy} onClick={() => act(`/api/journeys/${j.id}/rebook`)}>Hold another pack</button>
        </div>
      ))}

      {j.status === "leg2" && (
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <span className="text-[13px] text-fg2">{second} covers the last {fmt.km(j.leg2_km)}. {first} is charging at {j.station}.</span>
          <button className="btn btn-primary" disabled={busy} onClick={() => act(`/api/journeys/${j.id}/complete`)}>
            Complete journey <ArrowRight size={16} strokeWidth={1.5} />
          </button>
        </div>
      )}

      {error && (
        <div className="mt-3 text-[13px] text-neg flex items-center gap-2" role="alert"><AlertTriangle size={14} strokeWidth={1.5} /> {error}</div>
      )}
    </div>
  );
}

function Leg({ km, pack, place, state, last }: { km: number; pack: string; place: string; state: "done" | "now" | "next"; last?: boolean }) {
  return (
    <div className="min-w-[128px]" style={{ flex: `${km} 1 0` }}>
      <div className={cx("h-2", last ? "rounded-r-full" : "rounded-l-full",
        state === "now" ? "bg-accent" : state === "done" ? "bg-fg2/70" : "bg-raised")} />
      <div className={cx("mt-2 text-[13px] num", last && "pl-2")}><span className="font-mono">{pack}</span> <span className="text-fg2">{fmt.km(km)}</span></div>
      <div className={cx("text-[12px] leading-4 text-muted truncate", last && "pl-2")}>{place}</div>
    </div>
  );
}
