"""Swap workflow on top of the database: recommend, reserve, hand over, learn."""
from __future__ import annotations

import math
import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .db import Battery, Driver, Event, Reservation, Station, VehicleModel, aware, now
from .engine.demand import estimate_demand
from .engine.eligibility import HARD_BLOCKS, exclusions, pack_energy, safety_exclusions
from .engine.fallback import StationView, build_fallbacks
from .engine.matcher import QueueRequest, first_come, solve
from .engine.recommend import recommend
from .engine.types import LIMITS, DriverProfile, PackView, TripContext, VehicleSpec
from .seed import HERE

HOLD_TTL = timedelta(minutes=3)
SHORTFALL_RATIO = 1.25     # actual energy > 125% of estimate -> investigate before learning


class SwapError(Exception):
    def __init__(self, status: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra or {}


# ---------------------------------------------------------------- converters

def vehicle_spec(v: VehicleModel) -> VehicleSpec:
    return VehicleSpec(v.id, v.name, v.battery_type, v.packs_required, v.base_wh_per_km, v.max_passengers, v.max_cargo_kg)


def driver_profile(d: Driver) -> DriverProfile:
    return DriverProfile(d.id, d.name, [(t["km"], t["wh_per_km"]) for t in d.trips], d.inconsistency_count)


def pack_view(b: Battery) -> PackView:
    t = aware(b.telemetry_at)
    age = None if t is None else (now() - t).total_seconds()
    eta = None
    if b.status == "charging" and b.charge_rate > 0:
        eta = (1 - b.soc) / b.charge_rate
    return PackView(
        id=b.id, battery_type=b.battery_type, nominal_kwh=b.nominal_kwh, soc=b.soc, soh=b.soh,
        status=b.status, fault=b.fault, temp_c=b.temp_c, telemetry_age_s=age, soc_secondary=b.soc_secondary,
        commissioned=b.commissioned, measured_history=b.measured_history,
        usable_kwh_reported=b.usable_kwh_reported, resistance_mohm=b.resistance_mohm,
        cycle_count=b.cycle_count, charge_eta_min=eta, station_id=b.station_id or "")


def log(s: Session, kind: str, message: str, **kw) -> None:
    s.add(Event(kind=kind, message=message, station_id=kw.pop("station_id", HERE), payload=kw.pop("payload", {}), **kw))


# ---------------------------------------------------------------- housekeeping

def expire_holds(s: Session) -> list[str]:
    """Expire abandoned holds and put their packs back."""
    expired = []
    for r in s.scalars(select(Reservation).where(Reservation.status == "held")):
        if aware(r.expires_at) < now():
            r.status = "expired"
            for bid in r.battery_ids:
                s.execute(update(Battery).where(Battery.id == bid, Battery.reserved_by == r.id)
                          .values(status="available", reserved_by=None, version=Battery.version + 1))
            log(s, "expired", f"Hold on {', '.join(r.battery_ids)} expired", driver_id=r.driver_id)
            expired.append(r.id)
    return expired


def tick(s: Session, minutes: float) -> None:
    """Telemetry heartbeat and charging progress."""
    t = now()
    for b in s.scalars(select(Battery)):
        if b.telemetry_live:
            b.telemetry_at = t
        if b.status == "charging" and b.charge_rate > 0:
            b.soc = min(1.0, b.soc + b.charge_rate * minutes)
            if b.soc >= 1.0:
                b.status = "available"
                b.version += 1
                log(s, "charged", f"{b.id} finished charging", battery_id=b.id)
    expire_holds(s)


# ---------------------------------------------------------------- state

def battery_public(b: Battery, ambient_c: float = 30.0) -> dict:
    v = pack_view(b)
    e = pack_energy(v, ambient_c)
    safety = [x.as_dict() for x in safety_exclusions(v)]
    return {
        "id": b.id, "station_id": b.station_id, "slot": b.slot, "battery_type": b.battery_type,
        "nominal_kwh": b.nominal_kwh, "soc": b.soc, "soc_secondary": b.soc_secondary, "soh": b.soh,
        "status": b.status, "fault": b.fault, "temp_c": b.temp_c, "resistance_mohm": b.resistance_mohm,
        "cycle_count": b.cycle_count, "age_days": b.age_days, "telemetry_age_s": v.telemetry_age_s,
        "commissioned": b.commissioned, "measured_history": b.measured_history,
        "usable_kwh_reported": b.usable_kwh_reported, "charge_eta_min": v.charge_eta_min,
        "energy_kwh": e.kwh, "confidence": e.confidence, "energy_notes": e.notes,
        "safety": safety, "verified": not safety, "version": b.version, "reserved_by": b.reserved_by,
        "shortfall_count": b.shortfall_count,
    }


def queue_public(s: Session) -> list[dict]:
    out = []
    for d in s.scalars(select(Driver).where(Driver.in_queue).order_by(Driver.queued_at)):
        v = s.get(VehicleModel, d.vehicle_model_id)
        out.append({
            "id": d.id, "name": d.name, "vehicle": v.name, "vehicle_id": v.id, "vehicle_reg": d.vehicle_reg,
            "packs_required": v.packs_required, "zone": d.zone, "scenario": d.scenario,
            "wait_min": (now() - aware(d.queued_at)).total_seconds() / 60 if d.queued_at else 0,
            "trips": len(d.trips), "preset": d.preset,
        })
    return out


def state(s: Session) -> dict:
    expire_holds(s)
    st = s.get(Station, HERE)
    bats = s.scalars(select(Battery).where(Battery.station_id == HERE).order_by(Battery.slot)).all()
    counts: dict[str, int] = {}
    for b in bats:
        counts[b.status] = counts.get(b.status, 0) + 1
    holds = s.scalars(select(Reservation).where(Reservation.status == "held")).all()
    events = s.scalars(select(Event).order_by(Event.id.desc()).limit(30)).all()
    return {
        "station": {"id": st.id, "name": st.name, "area": st.area, "online": st.online,
                    "local_authority": st.local_authority, "is_open": st.is_open},
        "batteries": [battery_public(b) for b in bats],
        "counts": counts,
        "queue": queue_public(s),
        "holds": [reservation_public(r) for r in holds],
        "events": [{"id": e.id, "at": aware(e.at).isoformat(), "kind": e.kind, "message": e.message,
                    "driver_id": e.driver_id, "battery_id": e.battery_id, "operator_id": e.operator_id} for e in events],
        "limits": LIMITS,
        "server_time": now().isoformat(),
    }


def reservation_public(r: Reservation) -> dict:
    return {"id": r.id, "request_id": r.request_id, "driver_id": r.driver_id, "battery_ids": r.battery_ids,
            "status": r.status, "expires_at": aware(r.expires_at).isoformat(), "target_kwh": r.target_kwh,
            "override": r.override, "offline_mode": r.offline_mode}


# ---------------------------------------------------------------- recommend

def _ctx(body: dict) -> TripContext:
    keys = TripContext.__dataclass_fields__.keys()
    return TripContext(**{k: v for k, v in body.items() if k in keys and v is not None})


def _distance(a: Station, b: Station) -> float:
    return math.hypot(a.x_km - b.x_km, a.y_km - b.y_km)


def long_trips_expected(s: Session) -> int:
    """Cheap forecast: long-trip drivers in the queue beyond the current one."""
    n = 0
    for d in s.scalars(select(Driver).where(Driver.in_queue)):
        if d.trips and sorted(t["km"] for t in d.trips)[len(d.trips) // 2] > 70:
            n += 1
    return n


def run_recommendation(s: Session, driver_id: str, body: dict) -> dict:
    expire_holds(s)
    d = s.get(Driver, driver_id)
    if not d:
        raise SwapError(404, "unknown_driver", "Driver not found. Scan the driver card again")
    v = s.get(VehicleModel, d.vehicle_model_id)
    spec = vehicle_spec(v)
    ctx = _ctx(body)
    demand = estimate_demand(driver_profile(d), spec, ctx)
    here_rows = s.scalars(select(Battery).where(Battery.station_id == HERE).order_by(Battery.slot)).all()
    here = [pack_view(b) for b in here_rows]
    lte = max(long_trips_expected(s) - (1 if (demand.distance_km > 70) else 0), 0)
    rec = recommend(demand, spec, here, ambient_c=ctx.ambient_c, long_trips_expected=lte)
    out = rec.as_dict()
    out["driver"] = {"id": d.id, "name": d.name, "vehicle": v.name, "vehicle_id": v.id,
                     "battery_type": v.battery_type, "packs_required": v.packs_required,
                     "vehicle_reg": d.vehicle_reg, "zone": d.zone, "trips": d.trips[-12:],
                     "inconsistency_count": d.inconsistency_count, "incoming_kwh": d.incoming_kwh}
    out["context"] = ctx.__dict__
    station = s.get(Station, HERE)
    out["station_online"] = station.online
    if rec.status != "ok":
        others = []
        for st in s.scalars(select(Station).where(Station.id != HERE)):
            rows = s.scalars(select(Battery).where(Battery.station_id == st.id)).all()
            others.append(StationView(st.id, st.name, _distance(station, st), st.is_open, st.queue_len,
                                      [pack_view(b) for b in rows]))
        incoming_range = d.incoming_kwh * 1000 / demand.wh_per_km
        out["fallback"] = build_fallbacks(demand, spec, here, others, incoming_range, ctx.ambient_c)
        out["fallback"]["incoming_range_km"] = incoming_range
        log(s, "no_pack", f"No pack qualifies for {d.name}: needs {demand.required_km:.0f} km", driver_id=d.id,
            payload={"target_kwh": demand.target_kwh})
    s.commit()
    return out


# ---------------------------------------------------------------- reserve / issue

def reserve(s: Session, body: dict) -> dict:
    """Conditional update: a pack is reserved only if its status and version still match."""
    expire_holds(s)
    request_id = body["request_id"]
    existing = s.scalar(select(Reservation).where(Reservation.request_id == request_id))
    if existing:
        # Duplicate submit: return the same hold, never reserve twice.
        return {"reservation": reservation_public(existing), "duplicate": True}

    station = s.get(Station, HERE)
    d = s.get(Driver, body["driver_id"])
    v = s.get(VehicleModel, d.vehicle_model_id)
    spec = vehicle_spec(v)
    ids: list[str] = body["battery_ids"]
    target = float(body["target_kwh"])
    operator = body.get("operator_id", "OP-17")
    override = body.get("override")  # {reason, original}

    if not station.online and not station.local_authority:
        log(s, "paused", "Issue paused: offline and exclusive availability cannot be verified", driver_id=d.id, operator_id=operator)
        s.commit()
        raise SwapError(503, "offline_paused", "Station is offline and local inventory is not under exclusive control. "
                                               "Pause issue and escalate to operations")

    if len(ids) != v.packs_required:
        raise SwapError(422, "incomplete_set", f"{v.name} needs {v.packs_required} packs reserved together")

    rows = [s.get(Battery, i) for i in ids]
    if any(r is None for r in rows):
        raise SwapError(404, "unknown_pack", "Pack not found")
    views = [pack_view(r) for r in rows]
    for pv in views:
        ex = exclusions(pv, spec)
        hard = [e for e in ex if e.code in HARD_BLOCKS]
        if hard:
            log(s, "blocked", f"Blocked {pv.id}: {hard[0].label}", battery_id=pv.id, operator_id=operator)
            s.commit()
            raise SwapError(403, "hard_block", f"{pv.id}: {hard[0].label}. No operator override can bypass this")
        if ex:
            code = "conflict" if ex[0].code in {"reserved", "issued"} else "ineligible"
            raise SwapError(409 if code == "conflict" else 403, code, f"{pv.id}: {ex[0].label}")
        if not station.online:
            if (pv.telemetry_age_s or 1e9) > 120:
                raise SwapError(503, "offline_stale", f"Offline: {pv.id} safety check is not fresh. Pause and escalate")
    total = sum(pack_energy(pv).kwh for pv in views)
    if total < target:
        raise SwapError(403, "falls_short", f"{' + '.join(ids)} gives {total:.2f} kWh, below the {target:.2f} kWh target. "
                                            "Only eligible alternatives can be issued")

    res_id = "R-" + uuid.uuid4().hex[:8].upper()
    won = []
    for r in rows:
        result = s.execute(
            update(Battery)
            .where(Battery.id == r.id, Battery.status == "available", Battery.version == r.version)
            .values(status="reserved", reserved_by=res_id, version=Battery.version + 1)
        )
        if result.rowcount != 1:
            s.rollback()
            raise SwapError(409, "conflict", f"{r.id} was taken by another request a moment ago. Recomputing",
                            {"lost": r.id, "won": won})
        won.append(r.id)
    s.flush()
    versions = {r.id: s.get(Battery, r.id).version for r in rows}
    res = Reservation(
        id=res_id, request_id=request_id, driver_id=d.id, station_id=HERE, battery_ids=ids, versions=versions,
        status="held", expires_at=now() + HOLD_TTL, target_kwh=target, estimate=body.get("estimate", {}),
        operator_id=operator, override=override, offline_mode=not station.online)
    s.add(res)
    if override:
        log(s, "override", f"Operator {operator} chose {' + '.join(ids)} over {override.get('original')}: {override.get('reason')}",
            driver_id=d.id, battery_id=ids[0], operator_id=operator, payload=override)
    log(s, "reserved", f"Reserved {' + '.join(ids)} for {d.name}", driver_id=d.id, battery_id=ids[0], operator_id=operator)
    s.commit()
    return {"reservation": reservation_public(res), "duplicate": False}


def release(s: Session, reservation_id: str, reason: str) -> dict:
    r = s.get(Reservation, reservation_id)
    if not r or r.status != "held":
        raise SwapError(404, "no_hold", "No active hold to release")
    for bid in r.battery_ids:
        s.execute(update(Battery).where(Battery.id == bid, Battery.reserved_by == r.id)
                  .values(status="available", reserved_by=None, version=Battery.version + 1))
    r.status = "released"
    log(s, "released", f"Released {', '.join(r.battery_ids)}: {reason}", driver_id=r.driver_id)
    s.commit()
    return {"reservation": reservation_public(r)}


def handover(s: Session, reservation_id: str, scanned: list[str]) -> dict:
    """Commit only if the scanned IDs, status and reservation still match, and safety is fresh."""
    expire_holds(s)
    r = s.get(Reservation, reservation_id)
    if not r:
        raise SwapError(404, "no_hold", "Reservation not found")
    if r.status == "committed":
        return {"reservation": reservation_public(r), "duplicate": True}
    if r.status != "held":
        raise SwapError(409, "hold_" + r.status, f"Hold is {r.status}. Recommend again")
    if sorted(scanned) != sorted(r.battery_ids):
        log(s, "scan_mismatch", f"Scanned {', '.join(scanned)} but reserved {', '.join(r.battery_ids)}", driver_id=r.driver_id)
        s.commit()
        raise SwapError(409, "scan_mismatch", f"Scanned {', '.join(scanned)} does not match the reserved "
                                              f"{', '.join(r.battery_ids)}. Do not hand over")
    for bid in r.battery_ids:
        b = s.get(Battery, bid)
        if b.status != "reserved" or b.reserved_by != r.id or b.version != r.versions.get(bid):
            raise SwapError(409, "stale", f"{bid} changed since it was reserved. Recommend again")
        ex = safety_exclusions(pack_view(b))
        if ex:
            raise SwapError(403, "safety_changed", f"{bid}: {ex[0].label}. Do not hand over")
    for bid in r.battery_ids:
        s.execute(update(Battery).where(Battery.id == bid, Battery.version == r.versions[bid])
                  .values(status="issued", station_id=None, reserved_by=None, version=Battery.version + 1))
    r.status = "committed"
    d = s.get(Driver, r.driver_id)
    d.in_queue = False
    log(s, "issued", f"Issued {' + '.join(r.battery_ids)} to {d.name}", driver_id=d.id, battery_id=r.battery_ids[0],
        operator_id=r.operator_id)
    s.commit()
    return {"reservation": reservation_public(r), "duplicate": False}


# ---------------------------------------------------------------- learn

def record_return(s: Session, body: dict) -> dict:
    """Compare actual use with the estimate. Investigate unusual shortfalls before learning."""
    b = s.get(Battery, body["battery_id"])
    d = s.get(Driver, body["driver_id"])
    km, kwh_used = float(body["km"]), float(body["kwh_used"])
    depleted = bool(body.get("depleted_early", False))
    res = s.scalar(select(Reservation).where(Reservation.driver_id == d.id, Reservation.status == "committed")
                   .order_by(Reservation.created_at.desc()))
    est = res.estimate if res else {}
    est_kwh_for_km = (est.get("wh_per_km") or 40) * km / 1000
    ratio = kwh_used / est_kwh_for_km if est_kwh_for_km else 1.0
    outcome: dict = {"actual_wh_per_km": kwh_used * 1000 / km if km else None, "ratio": ratio}
    if ratio > SHORTFALL_RATIO or depleted:
        b.shortfall_count += 1
        outcome["learned"] = False
        outcome["message"] = (f"Used {ratio:.0%} of the expected energy. Held out of the model until investigated")
        if b.shortfall_count >= 2:
            b.status = "quarantined"
            outcome["message"] += f". {b.id} has {b.shortfall_count} unexplained shortfalls and is quarantined for inspection"
        else:
            b.status = "charging"
        if depleted:
            outcome["assist"] = "Driver assistance dispatched for early depletion"
        log(s, "shortfall", outcome["message"], driver_id=d.id, battery_id=b.id)
    else:
        d.trips = [*d.trips, {"km": km, "wh_per_km": round(kwh_used * 1000 / km, 1), "at": now().isoformat()}]
        b.status = "charging"
        outcome["learned"] = True
        outcome["message"] = f"Within expected range ({ratio:.0%}). Added to {d.name}'s history"
        log(s, "learned", outcome["message"], driver_id=d.id, battery_id=b.id)
    b.station_id = HERE
    b.soc = max(b.soc - kwh_used / (b.nominal_kwh * b.soh), 0.03)
    b.charge_rate = 0.02
    b.version += 1
    b.history = [*b.history, {"at": now().isoformat(), "km": km, "est_kwh": round(est_kwh_for_km * 1.0, 2),
                              "actual_kwh": kwh_used, "soh": b.soh, "temp_max_c": b.temp_c}]
    s.commit()
    return outcome


# ---------------------------------------------------------------- queue matching

def match_queue(s: Session, extra: list[dict] | None = None) -> dict:
    reqs: list[QueueRequest] = []
    for d in s.scalars(select(Driver).where(Driver.in_queue).order_by(Driver.queued_at)):
        v = s.get(VehicleModel, d.vehicle_model_id)
        spec = vehicle_spec(v)
        ctx = _ctx(d.preset or {})
        dem = estimate_demand(driver_profile(d), spec, ctx)
        reqs.append(QueueRequest(d.id, d.name, spec, dem.target_kwh, dem.wh_per_km,
                                 (now() - aware(d.queued_at)).total_seconds() / 60, dem.required_km))
    packs = [pack_view(b) for b in s.scalars(select(Battery).where(Battery.station_id == HERE))]
    fc = first_come(reqs, packs)
    opt = solve(reqs, packs, time_budget_s=1.0)
    return {
        "requests": [{"id": r.id, "name": r.name, "vehicle": r.vehicle.name, "target_kwh": r.target_kwh,
                      "required_km": r.required_km, "wait_min": r.wait_min, "packs_required": r.vehicle.packs_required}
                     for r in reqs],
        "first_come": fc,
        "optimised": opt,
    }


def set_online(s: Session, online: bool, local_authority: bool) -> dict:
    st = s.get(Station, HERE)
    st.online, st.local_authority = online, local_authority
    log(s, "connectivity", ("Back online" if online else "Internet outage") +
        ("" if online else (", local inventory under exclusive control" if local_authority else ", local control not verified")))
    s.commit()
    return {"online": st.online, "local_authority": st.local_authority}


# ---------------------------------------------------------------- forecast

HOURLY_ARRIVALS = [6, 10, 15, 15, 11, 8, 7, 8, 10, 14, 16, 14, 9, 5]   # from 06:00, synthetic profile
LONG_SHARE = 0.20
HIGH_CAP_KWH = 3.4


def forecast(s: Session, start_hour: int | None = None) -> dict:
    """Forecast arrivals and long-trip demand against high-capacity stock."""
    local_hour = (now() + timedelta(hours=5, minutes=30)).hour  # IST
    h0 = start_hour if start_hour is not None else local_hour
    rows = s.scalars(select(Battery).where(Battery.station_id == HERE, Battery.battery_type == "LFP-51V-4")).all()
    high = []
    for b in rows:
        v = pack_view(b)
        if safety_exclusions(v) or b.status in ("quarantined", "issued"):
            continue
        if pack_energy(v, at_full_charge=True).kwh >= HIGH_CAP_KWH:
            high.append(b)
    stock = len([b for b in high if b.status == "available"])
    charging = len([b for b in high if b.status == "charging"])
    hours = []
    supply = stock
    out_by_hour = {}
    first_short = None
    min_supply = supply
    for i in range(8):
        h = (h0 + i) % 24
        idx = h - 6
        arrivals = HOURLY_ARRIVALS[idx] if 0 <= idx < len(HOURLY_ARRIVALS) else 2
        long_demand = arrivals * LONG_SHARE
        if i == 1:
            supply += charging                      # charging packs finish within the hour
        returns = out_by_hour.get(i - 6, 0) * 0.8   # long-trip packs come back after ~6 h, 80% usable
        supply += returns
        supply -= long_demand
        out_by_hour[i] = long_demand
        min_supply = min(min_supply, supply)
        short = supply < 0
        if short and first_short is None:
            first_short = h
        hours.append({"hour": h, "arrivals": arrivals, "long_trips": round(long_demand, 1),
                      "high_cap_left": round(max(supply, 0), 1), "shortage": short})
    action = None
    if first_short is not None:
        need = math.ceil(-min_supply) + 2
        action = {"message": f"High-capacity packs run out around {first_short:02d}:00",
                  "request": f"Request transfer of {max(need, 3)} high-capacity packs from Kalkaji before {(first_short - 1) % 24:02d}:00"}
    return {"start_hour": h0, "high_cap_available": stock, "high_cap_charging": charging, "hours": hours,
            "action": action, "label": "Synthetic hourly profile. Replace with station history"}
