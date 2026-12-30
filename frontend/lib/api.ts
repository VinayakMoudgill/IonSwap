"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export const API = process.env.NEXT_PUBLIC_API ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) {
    super(message);
  }
}

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API}${path}`, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data.code ?? "error", data.message ?? data.detail ?? res.statusText);
  return data as T;
}

/** Subscribe to server pushes. Calls onMessage for every tick or change. */
export function useLive(onMessage: (m: { type: string; kind?: string }) => void) {
  const [connected, setConnected] = useState(false);
  const cb = useRef(onMessage);
  cb.current = onMessage;
  useEffect(() => {
    let ws: WebSocket | null = null;
    let stop = false;
    let retry: ReturnType<typeof setTimeout>;
    const open = () => {
      ws = new WebSocket(API.replace(/^http/, "ws") + "/ws");
      ws.onopen = () => setConnected(true);
      ws.onmessage = (e) => {
        try { cb.current(JSON.parse(e.data)); } catch {}
      };
      ws.onclose = () => {
        setConnected(false);
        if (!stop) retry = setTimeout(open, 2000);
      };
    };
    open();
    return () => { stop = true; clearTimeout(retry); ws?.close(); };
  }, []);
  return connected;
}

export function useStationState() {
  const [state, setState] = useState<StationState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    try {
      setState(await api<StationState>("/api/state"));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "API unreachable");
    }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  const connected = useLive(() => refresh());
  return { state, error, refresh, connected };
}

// ------------------------------------------------------------------ types

export type Exclusion = { code: string; label: string; hard: boolean };

export type Battery = {
  id: string; station_id: string | null; slot: number; battery_type: string; nominal_kwh: number;
  soc: number; soc_secondary: number | null; soh: number; status: string; fault: string | null;
  temp_c: number; resistance_mohm: number; cycle_count: number; age_days: number;
  telemetry_age_s: number | null; commissioned: boolean; measured_history: boolean;
  usable_kwh_reported: number | null; charge_eta_min: number | null; energy_kwh: number;
  confidence: number; energy_notes: string[]; safety: Exclusion[]; verified: boolean; version: number;
  reserved_by: string | null; shortfall_count: number;
  history?: { at: string; km: number; est_kwh: number; actual_kwh: number; soh: number; temp_max_c: number }[];
  repairs?: { at: string; note: string }[];
};

/** An escalation or a wait that has not been settled by a handover yet. */
export type OpenRequest = { kind: "wait" | "escalate"; at: string; required_km: number | null; context: Record<string, unknown>;
  pack_id: string | null; pack_state: "charging" | "available" | "gone" | null; ready_min: number | null };

export type QueueItem = {
  id: string; name: string; vehicle: string; vehicle_id: string; vehicle_reg: string; packs_required: number;
  zone: string; scenario: string | null; wait_min: number; trips: number; preset: Record<string, unknown>;
  request: OpenRequest | null;
};

export type Hold = { id: string; request_id: string; driver_id: string; battery_ids: string[]; status: string;
  expires_at: string; target_kwh: number; override: Record<string, string> | null; offline_mode: boolean;
  station_id: string; estimate: Demand & { context?: Record<string, unknown> } };

export type Journey = { id: string; driver: string; station: string; status: "leg1" | "leg2" | "complete";
  first_packs: string[]; second_packs: string[]; leg1_km: number; leg2_km: number; second: Hold };

export type PackOut = { id: string; battery_ids: string[]; driver_id: string; driver: string; km: number; kwh: number };

export type EventRow = { id: number; at: string; kind: string; message: string; driver_id: string | null;
  battery_id: string | null; operator_id: string | null };

export type StationState = {
  station: { id: string; name: string; area: string; online: boolean; local_authority: boolean; is_open: boolean };
  batteries: Battery[];
  counts: Record<string, number>;
  queue: QueueItem[];
  holds: Hold[];
  journeys: Journey[];
  out: PackOut[];
  events: EventRow[];
  server_time: string;
};

export type Flag = { code: string; message: string; action: string; severity: "info" | "warn" | "block" };

export type Demand = {
  distance_km: number; distance_source: string; usual_km: number | null; wh_per_km: number; base_wh_per_km: number;
  wh_source: string; factors: { label: string; pct: number }[]; trip_kwh: number; margin_pct: number;
  margin_km: number; required_km: number; target_kwh: number; confidence: "high" | "medium" | "low";
  confidence_score: number; history_trips: number; questions: string[]; flags: Flag[];
};

export type Option = { pack_ids: string[]; energy_kwh: number; range_km: number; surplus_kwh: number;
  confidence: number; score: number; score_parts: Record<string, number> };

export type Evaluated = { id: string; battery_type: string; status: string; soc: number; soh: number; energy_kwh: number;
  range_km: number; confidence: number; notes: string[]; eligible: boolean; meets: boolean; shortfall_kwh: number;
  excluded: Exclusion[] };

export type FallbackOption = { kind: "wait" | "station" | "shorter_leg" | "escalate"; title: string; detail: string;
  requires_consent: boolean; pack_id?: string; pack_ids?: string[]; station_id?: string; next_pack_id?: string; note?: string | null; eta_min?: number };

export type Recommendation = {
  status: "ok" | "no_pack"; best: Option | null; alternatives: Option[]; evaluated: Evaluated[]; reason: string;
  demand: Demand; context: Record<string, unknown>; decision_ms: number; station_online: boolean;
  driver: { id: string; name: string; vehicle: string; vehicle_id: string; battery_type: string; packs_required: number;
    vehicle_reg: string; zone: string; trips: { km: number; wh_per_km: number; at: string }[];
    inconsistency_count: number; incoming_kwh: number };
  fallback?: { options: FallbackOption[]; capacity_shortage: { message: string; action: string; maintenance: string[] } | null;
    incoming_range_km: number };
};

// ------------------------------------------------------------------ format

export const fmt = {
  km: (v: number) => `${Math.round(v)} km`,
  kwh: (v: number) => `${v.toFixed(2)} kWh`,
  pct: (v: number) => `${Math.round(v * 100)}%`,
  /** Text of several sentences ends with a period, single phrases do not. */
  prose: (s: string) => (/[.?!]\s/.test(s) && !/[.?!]$/.test(s) ? `${s}.` : s),
  ago: (iso: string) => { const m = Math.floor((Date.now() - Date.parse(iso)) / 60000); return m < 1 ? "just now" : `${m} min ago`; },
  min: (v: number) => `${Math.max(0, Math.round(v))} min`,
};

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(" ");
}
