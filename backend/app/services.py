"""Swap workflow on top of the database: recommend, reserve, hand over, learn."""
from __future__ import annotations

import math
import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .db import Battery, Driver, Event, Journey, Reservation, Station, VehicleModel, aware, now
from .engine.demand import estimate_demand
from .engine.eligibility import HARD_BLOCKS, exclusions, pack_energy, safety_exclusions
from .engine.fallback import REACH_SAFETY, ROAD_FACTOR, StationView, build_fallbacks, smallest_covering
from .engine.matcher import QueueRequest, first_come, solve
from .engine.recommend import recommend
from .engine.types import LIMITS, DriverProfile, PackView, TripContext, VehicleSpec
from .seed import HERE

HOLD_TTL = timedelta(minutes=3)
REDIRECT_MIN_PER_KM = 4    # city traffic, about 15 km/h
REDIRECT_BUFFER_MIN = 10   # added to travel time before a hold at another station expires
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

def _free(s: Session, r: Reservation, status: str) -> None:
    """End a hold and put its packs back."""
    r.status = status
    for bid in r.battery_ids:
        s.execute(update(Battery).where(Battery.id == bid, Battery.reserved_by == r.id)
                  .values(status="available", reserved_by=None, version=Battery.version + 1))


def _cancel_planned_journey(s: Session, first: Reservation) -> None:
    """If the first pack is never handed over, the pack held at the second station is freed too."""
    j = s.scalar(select(Journey).where(Journey.first_id == first.id, Journey.status == "planned"))
    if not j:
        return
    j.status = "cancelled"
    second = s.get(Reservation, j.second_id)
    if second.status == "held":
        _free(s, second, "released")
        log(s, "released", f"Released {', '.join(second.battery_ids)}: first leg was not taken", driver_id=j.driver_id)


def expire_holds(s: Session) -> list[str]:
    """Expire abandoned holds and put their packs back."""
    expired = []
    for r in s.scalars(select(Reservation).where(Reservation.status == "held")).all():
        if r.status == "held" and aware(r.expires_at) < now():
            _free(s, r, "expired")
            log(s, "expired", f"Hold on {', '.join(r.battery_ids)} expired", driver_id=r.driver_id)
            _cancel_planned_journey(s, r)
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


def open_requests(s: Session) -> dict[str, dict]:
    """Drivers who are escalated or waiting for a pack. Read from the event log, so there is no second record to keep in step.

    A handover or a redirect settles it. A reservation alone does not, because it can still be cancelled or run out.
    """
    out: dict[str, dict] = {}
    settled = set()
    for e in s.scalars(select(Event).where(Event.kind.in_(("fallback", "issued", "closed"))).order_by(Event.id.desc())):
        if e.driver_id in settled or e.driver_id in out:
            continue
        kind = e.payload.get("kind") if e.kind == "fallback" else None
        if kind == "shorter_leg":       # settled by its handover, not by the plan
            continue
        if kind not in ("wait", "escalate"):
            settled.add(e.driver_id)
            continue
        item = {"kind": kind, "at": aware(e.at).isoformat(), "required_km": e.payload.get("required_km"),
                "context": e.payload.get("context") or {}, "pack_id": None, "pack_state": None, "ready_min": None}
        if kind == "wait":
            b = s.get(Battery, e.battery_id)
            here = b is not None and b.station_id == HERE
            item["pack_id"] = e.battery_id
            item["pack_state"] = b.status if here and b.status in ("charging", "available") else "gone"
            item["ready_min"] = pack_view(b).charge_eta_min if here else None
        out[e.driver_id] = item
    return out


def close_request(s: Session, driver_id: str, operator: str = "OP-17") -> dict:
    """The operator is done with an escalated or waiting driver: take them off the queue."""
    d = _lock_driver(s, driver_id)
    req = open_requests(s).get(d.id)
    if not req or not d.in_queue:
        raise SwapError(409, "nothing_open", f"{d.name} has no open escalation or wait")
    _refuse_second_hold(s, d)
    d.in_queue = False
    what = "Escalation closed" if req["kind"] == "escalate" else "Wait ended"
    log(s, "closed", f"{what} for {d.name}, who left the queue", driver_id=d.id, operator_id=operator)
    s.commit()
    return {"ok": True}


def queue_public(s: Session) -> list[dict]:
    out = []
    requests = open_requests(s)
    for d in s.scalars(select(Driver).where(Driver.in_queue).order_by(Driver.queued_at)):
        v = s.get(VehicleModel, d.vehicle_model_id)
        out.append({
            "id": d.id, "name": d.name, "vehicle": v.name, "vehicle_id": v.id, "vehicle_reg": d.vehicle_reg,
            "packs_required": v.packs_required, "zone": d.zone, "scenario": d.scenario,
            "wait_min": (now() - aware(d.queued_at)).total_seconds() / 60 if d.queued_at else 0,
            "trips": len(d.trips), "preset": d.preset, "request": requests.get(d.id),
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
        "journeys": journeys_public(s),
        "out": packs_out(s),
        "events": [{"id": e.id, "at": aware(e.at).isoformat(), "kind": e.kind, "message": e.message,
                    "driver_id": e.driver_id, "battery_id": e.battery_id, "operator_id": e.operator_id} for e in events],
        "limits": LIMITS,
        "server_time": now().isoformat(),
    }


def reservation_public(r: Reservation) -> dict:
    return {"id": r.id, "request_id": r.request_id, "driver_id": r.driver_id, "battery_ids": r.battery_ids,
            "status": r.status, "expires_at": aware(r.expires_at).isoformat(), "target_kwh": r.target_kwh,
            "override": r.override, "offline_mode": r.offline_mode,
            "station_id": r.station_id, "estimate": r.estimate}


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


def _fallbacks(s: Session, d: Driver, spec: VehicleSpec, demand, here: list[PackView], ctx: TripContext) -> dict:
    station = s.get(Station, HERE)
    others = []
    for st in s.scalars(select(Station).where(Station.id != HERE)):
        rows = s.scalars(select(Battery).where(Battery.station_id == st.id)).all()
        others.append(StationView(st.id, st.name, _distance(station, st), st.is_open, st.queue_len,
                                  [pack_view(b) for b in rows]))
    incoming_range = d.incoming_kwh * 1000 / demand.wh_per_km
    out = build_fallbacks(demand, spec, here, others, incoming_range, ctx.ambient_c)
    out["incoming_range_km"] = incoming_range
    return out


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
        out["fallback"] = _fallbacks(s, d, spec, demand, here, ctx)
        if not body.get("resume"):   # reopening a held swap is not a new unmet request
            log(s, "no_pack", f"No pack qualifies for {d.name}: needs {demand.required_km:.0f} km", driver_id=d.id,
                payload={"target_kwh": demand.target_kwh})
    s.commit()
    return out


# ---------------------------------------------------------------- reserve / issue

def _lock_driver(s: Session, driver_id: str) -> Driver:
    """Take the driver's row, so two terminals cannot reserve for the same driver at once."""
    d = s.get(Driver, driver_id, with_for_update=True)
    if not d:
        raise SwapError(404, "unknown_driver", "Driver not found. Scan the driver card again")
    return d


def _refuse_second_hold(s: Session, d: Driver) -> None:
    r = s.scalar(select(Reservation).where(Reservation.driver_id == d.id, Reservation.status == "held"))
    if r:
        raise SwapError(409, "already_held", f"{d.name} already has {' + '.join(r.battery_ids)} reserved at "
                                             f"{s.get(Station, r.station_id).name}. Commit or cancel that first")


def reserve(s: Session, body: dict, journey: bool = False) -> dict:
    """Conditional update: a pack is reserved only if its status and version still match."""
    expire_holds(s)
    request_id = body["request_id"]
    d = _lock_driver(s, body["driver_id"])
    existing = s.scalar(select(Reservation).where(Reservation.request_id == request_id))
    if existing:
        # Duplicate submit: return the same hold, never reserve twice.
        return {"reservation": reservation_public(existing), "duplicate": True}

    if not journey:   # a two-leg journey holds its second pack in the same transaction
        _refuse_second_hold(s, d)
    station = s.get(Station, HERE)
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


def _hold_remote(s: Session, request_id: str, driver_id: str, station_id: str, ids: list[str], travel_km: float,
                 target_kwh: float, estimate: dict, operator: str) -> tuple[Reservation, int]:
    """Hold packs at another station until the driver can get there. The caller commits."""
    if not s.get(Station, HERE).online:
        raise SwapError(503, "offline_paused", "Offline: packs at another station cannot be reserved. Escalate to operations")
    res_id, versions = "R-" + uuid.uuid4().hex[:8].upper(), {}
    for bid in ids:
        b = s.get(Battery, bid)
        won = s.execute(update(Battery).where(Battery.id == bid, Battery.status == "available", Battery.version == b.version)
                        .values(status="reserved", reserved_by=res_id, version=Battery.version + 1))
        if won.rowcount != 1:
            s.rollback()
            raise SwapError(409, "options_changed", f"{bid} was taken a moment ago. Recommending again")
        s.refresh(b)
        versions[bid] = b.version
    minutes = math.ceil(travel_km * REDIRECT_MIN_PER_KM + REDIRECT_BUFFER_MIN)
    res = Reservation(id=res_id, request_id=request_id, driver_id=driver_id, station_id=station_id, battery_ids=ids,
                      versions=versions, status="held", expires_at=now() + timedelta(minutes=minutes),
                      target_kwh=target_kwh, estimate=estimate, operator_id=operator)
    s.add(res)
    return res, minutes


def choose_fallback(s: Session, body: dict) -> dict:
    """Act on the operator's choice when no pack qualifies.

    The options are rebuilt from live data, so a choice that is no longer possible is refused.
    """
    expire_holds(s)
    operator = body.get("operator_id", "OP-17")
    d = _lock_driver(s, body["driver_id"])
    existing = s.scalar(select(Reservation).where(Reservation.request_id == body["request_id"]))
    if existing:
        return {"kind": body["kind"], "message": "Already recorded", "reservation": reservation_public(existing), "duplicate": True}
    _refuse_second_hold(s, d)
    v = s.get(VehicleModel, d.vehicle_model_id)
    spec, ctx = vehicle_spec(v), _ctx(body.get("context") or {})
    demand = estimate_demand(driver_profile(d), spec, ctx)
    here = [pack_view(b) for b in s.scalars(select(Battery).where(Battery.station_id == HERE).order_by(Battery.slot))]
    if recommend(demand, spec, here, ambient_c=ctx.ambient_c).status == "ok":
        raise SwapError(409, "options_changed", "A pack now covers this trip. Recommending again")
    options = _fallbacks(s, d, spec, demand, here, ctx)["options"]
    kind = body["kind"]
    opt = next((o for o in options if o["kind"] == kind), None)
    if not opt or opt.get("pack_id") != body.get("pack_id") or opt.get("station_id") != body.get("station_id") \
            or opt.get("next_pack_id") != body.get("next_pack_id"):
        raise SwapError(409, "options_changed", "The options changed since they were shown. Recommending again")
    if opt["requires_consent"] and not body.get("consent"):
        raise SwapError(422, "consent_required", "The driver must agree to a shorter first leg")

    need = f"{demand.required_km:.0f} km"
    payload = {"kind": kind, "option": opt, "target_kwh": demand.target_kwh, "consent": bool(body.get("consent")),
               "required_km": demand.required_km, "context": ctx.__dict__}

    if kind == "shorter_leg":
        pack = next(p for p in here if p.id == opt["pack_id"])
        kwh = min(pack_energy(pack).kwh, pack_energy(pack, ctx.ambient_c).kwh)
        mid = s.get(Station, opt["station_id"])
        # Both packs are held in one transaction, so the driver never leaves without a second pack waiting.
        second, _ = _hold_remote(s, body["request_id"] + "-leg2", d.id, mid.id, [opt["next_pack_id"]], opt["leg_km"],
                                 opt["next_kwh"], demand.as_dict(), operator)
        res = reserve(s, {"request_id": body["request_id"], "driver_id": d.id, "battery_ids": [pack.id],
                          "target_kwh": kwh, "operator_id": operator,
                          "estimate": {**demand.as_dict(), "context": ctx.__dict__}}, journey=True)
        s.add(Journey(id="J-" + uuid.uuid4().hex[:8].upper(), driver_id=d.id, station_id=mid.id, status="planned",
                      first_id=res["reservation"]["id"], second_id=second.id, leg1_km=opt["leg_km"], leg2_km=opt["next_km"],
                      leg2_kwh=opt["next_kwh"], wh_per_km=demand.wh_per_km))
        message = f"{d.name} agreed to two legs: {pack.id} now, then {opt['next_pack_id']} held at {mid.name}"
        log(s, "fallback", message, driver_id=d.id, battery_id=pack.id, operator_id=operator, payload=payload)
        s.commit()
        return {"kind": kind, "message": message, **res}

    if kind == "station":
        there, ids = s.get(Station, opt["station_id"]), opt["pack_ids"]
        res, minutes = _hold_remote(s, body["request_id"], d.id, there.id, ids, opt["road_km"], demand.target_kwh,
                                    demand.as_dict(), operator)
        d.in_queue = False
        message = f"{d.name} redirected to {there.name}. {' + '.join(ids)} held there for {minutes} min"
        log(s, "fallback", message, driver_id=d.id, battery_id=ids[0], operator_id=operator, payload=payload)
        s.commit()
        return {"kind": kind, "message": message, "reservation": reservation_public(res), "duplicate": False}

    if kind == "wait":
        message = f"{d.name} will wait for {opt['pack_id']}, ready in about {opt['eta_min']:.0f} min"
    else:
        message = f"Escalated {d.name} to operations: no pack covers {need}"
    log(s, "fallback", message, driver_id=d.id, battery_id=opt.get("pack_id"), operator_id=operator, payload=payload)
    s.commit()
    return {"kind": kind, "message": message, "reservation": None, "duplicate": False}


def release(s: Session, reservation_id: str, reason: str) -> dict:
    r = s.get(Reservation, reservation_id)
    if not r or r.status != "held":
        raise SwapError(404, "no_hold", "No active hold to release")
    _free(s, r, "released")
    log(s, "released", f"Released {', '.join(r.battery_ids)}: {reason}", driver_id=r.driver_id)
    _cancel_planned_journey(s, r)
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
    second_leg = s.scalar(select(Journey).where(Journey.second_id == r.id))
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
    if second_leg:
        if second_leg.status != "leg1":
            raise SwapError(409, "journey_state", "The first leg has not started. Hand over the first pack before the second")
        _return_first_pack(s, second_leg)
        second_leg.status = "leg2"
    first_leg = s.scalar(select(Journey).where(Journey.first_id == r.id, Journey.status == "planned"))
    if first_leg:
        first_leg.status = "leg1"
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


# ---------------------------------------------------------------- two-leg journeys

def _return_first_pack(s: Session, j: Journey) -> None:
    """The first pack stays at the second station to charge. Use is planned, not measured, so nothing is learned from it."""
    st = s.get(Station, j.station_id)
    for bid in s.get(Reservation, j.first_id).battery_ids:
        b = s.get(Battery, bid)
        b.soc = max(b.soc - j.leg1_km * j.wh_per_km / 1000 / (b.nominal_kwh * b.soh), 0.03)
        b.status, b.station_id, b.charge_rate = "charging", st.id, 0.02
        b.version += 1
        log(s, "returned", f"{bid} returned to {st.name} and charging", driver_id=j.driver_id, battery_id=bid)


def journeys_public(s: Session) -> list[dict]:
    out = []
    rows = s.scalars(select(Journey).where(Journey.status.in_(("leg1", "leg2", "complete")))
                     .order_by(Journey.created_at.desc()).limit(5))
    for j in rows:
        first, second = s.get(Reservation, j.first_id), s.get(Reservation, j.second_id)
        out.append({"id": j.id, "driver": s.get(Driver, j.driver_id).name, "station": s.get(Station, j.station_id).name,
                    "status": j.status, "first_packs": first.battery_ids, "second_packs": second.battery_ids,
                    "leg1_km": j.leg1_km, "leg2_km": j.leg2_km, "second": reservation_public(second)})
    return out


def journey_rebook(s: Session, journey_id: str) -> dict:
    """The hold at the second station ran out: hold another pack that covers the last leg.

    Looks at the planned station first, then at the nearest open one within the first leg's margin.
    """
    expire_holds(s)
    j = s.get(Journey, journey_id)
    if not j or j.status != "leg1":
        raise SwapError(404, "no_journey", "No first leg in progress")
    old = s.get(Reservation, j.second_id)
    if old.status == "held":
        return {"reservation": reservation_public(old), "duplicate": True}
    d = s.get(Driver, j.driver_id)
    spec = vehicle_spec(s.get(VehicleModel, d.vehicle_model_id))
    planned = s.get(Station, j.station_id)
    spare_km = j.leg1_km * old.estimate.get("margin_pct", 0) * REACH_SAFETY
    nearby = sorted((_distance(planned, st) * ROAD_FACTOR, st.id, st) for st in s.scalars(select(Station)) if st.is_open)
    for road_km, _, st in nearby:
        if st.id != planned.id and road_km > spare_km:
            continue
        packs = [pack_view(b) for b in s.scalars(select(Battery).where(Battery.station_id == st.id))]
        pack = smallest_covering(packs, spec, j.leg2_kwh)
        if pack:
            break
    else:
        raise SwapError(409, "no_pack", f"No pack at {planned.name} or a station within reach covers the last "
                                        f"{j.leg2_km:.0f} km. Escalate to operations")
    res, minutes = _hold_remote(s, f"{j.id}-{uuid.uuid4().hex[:6]}", d.id, st.id, [pack.id], road_km, j.leg2_kwh,
                                old.estimate, old.operator_id)
    j.second_id, j.station_id = res.id, st.id
    moved = "" if st.id == planned.id else f". {planned.name} has none left"
    log(s, "reserved", f"{pack.id} held at {st.name} for {d.name}, {minutes} min{moved}", driver_id=d.id, battery_id=pack.id)
    s.commit()
    return {"reservation": reservation_public(res), "duplicate": False}


def journey_complete(s: Session, journey_id: str) -> dict:
    j = s.get(Journey, journey_id)
    if not j or j.status not in ("leg2", "complete"):
        raise SwapError(409, "journey_state", "The second swap has to happen before the trip can be completed")
    if j.status == "leg2":
        j.status = "complete"
        log(s, "completed", f"{s.get(Driver, j.driver_id).name} completed the {j.leg1_km + j.leg2_km:.0f} km trip on two packs",
            driver_id=j.driver_id)
        s.commit()
    return {"id": j.id, "status": j.status}


# ---------------------------------------------------------------- learn

def _issued_under(s: Session, battery_id: str, driver_id: str | None = None) -> Reservation | None:
    """The latest committed reservation this pack went out under."""
    q = select(Reservation).where(Reservation.status == "committed").order_by(Reservation.created_at.desc())
    if driver_id:
        q = q.where(Reservation.driver_id == driver_id)
    return next((r for r in s.scalars(q) if battery_id in r.battery_ids), None)


def packs_out(s: Session) -> list[dict]:
    """Sets that can come back here. A pack on a first leg is due at the second station instead."""
    first_legs = {j.first_id for j in s.scalars(select(Journey).where(Journey.status == "leg1"))}
    seen, out = set(), []
    for bid in s.scalars(select(Battery.id).where(Battery.status == "issued").order_by(Battery.id)):
        r = _issued_under(s, bid)
        if not r or r.id in seen or r.id in first_legs:
            continue
        seen.add(r.id)
        j = s.scalar(select(Journey).where(Journey.second_id == r.id))
        km = j.leg2_km if j else r.estimate.get("distance_km") or 0
        out.append({"id": r.id, "battery_ids": r.battery_ids, "driver_id": r.driver_id, "driver": s.get(Driver, r.driver_id).name,
                    "km": round(km), "kwh": round(km * (r.estimate.get("wh_per_km") or 40) / 1000, 2)})
    return out


def record_return(s: Session, body: dict) -> dict:
    """Compare actual use with the estimate. Investigate unusual shortfalls before learning."""
    b = s.get(Battery, body["battery_id"])
    d = s.get(Driver, body["driver_id"])
    km, kwh_used = float(body["km"]), float(body["kwh_used"])
    depleted = bool(body.get("depleted_early", False))
    if not b or not d:
        raise SwapError(404, "unknown_return", "Pack or driver not found")
    if b.status != "issued":
        raise SwapError(409, "not_out", f"{b.id} is not out with a driver. It may already be returned")
    if not (km > 0 and kwh_used > 0 and math.isfinite(km) and math.isfinite(kwh_used)):
        raise SwapError(422, "bad_return", "Enter the distance driven and the energy used, both above zero")
    res = _issued_under(s, b.id, d.id)
    # Packs issued as a set come back as a set. The energy is the total for the trip.
    packs = [s.get(Battery, i) for i in res.battery_ids] if res else [b]
    ids = " + ".join(p.id for p in packs)
    est = res.estimate if res else {}
    est_kwh_for_km = (est.get("wh_per_km") or 40) * km / 1000
    ratio = kwh_used / est_kwh_for_km if est_kwh_for_km else 1.0
    outcome: dict = {"actual_wh_per_km": kwh_used * 1000 / km if km else None, "ratio": ratio}
    if ratio > SHORTFALL_RATIO or depleted:
        outcome["learned"] = False
        outcome["message"] = (f"Used {ratio:.0%} of the expected energy. Held out of the model until investigated")
        for p in packs:
            p.shortfall_count += 1
            p.status = "quarantined" if p.shortfall_count >= 2 else "charging"
            if p.status == "quarantined":
                outcome["message"] += f". {p.id} has {p.shortfall_count} unexplained shortfalls and is quarantined for inspection"
        if depleted:
            outcome["assist"] = "Driver assistance dispatched for early depletion"
        log(s, "shortfall", outcome["message"], driver_id=d.id, battery_id=b.id)
    else:
        d.trips = [*d.trips, {"km": km, "wh_per_km": round(kwh_used * 1000 / km, 1), "at": now().isoformat()}]
        for p in packs:
            p.status = "charging"
        outcome["learned"] = True
        outcome["message"] = f"{ids} returned, within expected range ({ratio:.0%}). Added to {d.name}'s history"
        log(s, "learned", outcome["message"], driver_id=d.id, battery_id=b.id)
    share = 1 / len(packs)
    for p in packs:
        p.station_id = HERE
        p.soc = max(p.soc - kwh_used * share / (p.nominal_kwh * p.soh), 0.03)
        p.charge_rate = 0.02
        p.version += 1
        p.history = [*p.history, {"at": now().isoformat(), "km": km, "est_kwh": round(est_kwh_for_km * share, 2),
                                  "actual_kwh": round(kwh_used * share, 2), "soh": p.soh, "temp_max_c": p.temp_c}]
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
