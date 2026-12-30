"""When no pack qualifies: offer a wait, another station, a shorter leg (with consent), or escalate."""
from __future__ import annotations

from dataclasses import dataclass

from .demand import DemandEstimate
from .eligibility import pack_energy, safety_exclusions
from .recommend import recommend
from .types import PackView, VehicleSpec

ROAD_FACTOR = 1.3      # straight-line km to road km
REACH_SAFETY = 0.85    # only send a driver where 85% of their remaining range gets them


@dataclass
class StationView:
    id: str
    name: str
    distance_km: float     # straight-line from this station
    is_open: bool
    queue_len: int
    packs: list[PackView]


def smallest_covering(packs: list[PackView], vehicle: VehicleSpec, target_kwh: float, ambient_c: float = 30.0) -> PackView | None:
    """The smallest safe, compatible pack that covers the target."""
    fits = [(pack_energy(p, ambient_c).kwh, p.id, p) for p in packs
            if p.status == "available" and p.battery_type == vehicle.battery_type and not safety_exclusions(p)]
    fits = [f for f in fits if f[0] >= target_kwh]
    return min(fits)[2] if fits else None


def build_fallbacks(
    demand: DemandEstimate,
    vehicle: VehicleSpec,
    here: list[PackView],
    others: list[StationView],
    incoming_range_km: float,
    ambient_c: float = 30.0,
) -> dict:
    target = demand.target_kwh
    options: list[dict] = []

    # 1. Wait for a charging pack that will cover the trip when full.
    waits = []
    for p in here:
        if p.status != "charging" or p.battery_type != vehicle.battery_type:
            continue
        if any(e.code in {"fault", "overheat", "no_telemetry", "not_commissioned", "sensor_conflict"} for e in safety_exclusions(p)):
            continue
        full = pack_energy(p, ambient_c, at_full_charge=True).kwh
        if full * vehicle.packs_required >= target and p.charge_eta_min is not None:
            waits.append((p.charge_eta_min, p, full))
    if waits:
        eta, p, full = min(waits, key=lambda w: w[0])
        options.append({
            "kind": "wait",
            "title": f"Wait {eta:.0f} min for {p.id}",
            "detail": f"{p.id} reaches about {full * 1000 / demand.wh_per_km:.0f} km when full. "
                      "Its condition is rechecked after charging before the handover is promised",
            "pack_id": p.id,
            "eta_min": eta,
            "requires_consent": False,
        })

    # 2. Another station the driver can reach on the current pack.
    remote = []
    for s in others:
        road_km = s.distance_km * ROAD_FACTOR
        if not s.is_open or road_km > incoming_range_km * REACH_SAFETY:
            continue
        rec = recommend(demand, vehicle, s.packs, ambient_c=ambient_c)
        if rec.status == "ok":
            remote.append((road_km + s.queue_len * 1.5, s, rec, road_km))
    if remote:
        _, s, rec, road_km = min(remote, key=lambda r: r[0])
        options.append({
            "kind": "station",
            "title": f"Go to {s.name}, {road_km:.1f} km away",
            "detail": f"{' + '.join(rec.best.ids)} there covers the trip. Queue of {s.queue_len}. "
                      f"Reachable on the current pack ({incoming_range_km:.0f} km left). Reserve before redirecting",
            "station_id": s.id,
            "pack_ids": rec.best.ids,
            "road_km": road_km,
            "requires_consent": False,
        })

    # 3. Shorter first leg - only with the driver's agreement and a verified intermediate swap.
    safe_here = [p for p in here if p.status == "available" and p.battery_type == vehicle.battery_type and not safety_exclusions(p)]
    if safe_here and vehicle.packs_required == 1:
        best = max(safe_here, key=lambda p: pack_energy(p, ambient_c).kwh)
        leg_km = pack_energy(best, ambient_c).kwh * 1000 / demand.wh_per_km / (1 + demand.margin_pct)
        next_km = max(demand.distance_km - leg_km, 0.0)
        next_kwh = next_km * demand.wh_per_km / 1000 * (1 + demand.margin_pct)
        mids, skipped = [], []
        for s in others:
            road_km = s.distance_km * ROAD_FACTOR
            if not s.is_open or road_km > leg_km * REACH_SAFETY:
                continue
            second = smallest_covering(s.packs, vehicle, next_kwh, ambient_c)
            if second:
                mids.append((road_km, s, second))
            else:
                skipped.append((road_km, s))
        if mids:
            road_km, s, second = max(mids, key=lambda m: m[0])
            # Say why a station that would have been preferred is not the one offered.
            passed = max((x for x in skipped if x[0] > road_km), key=lambda x: x[0], default=None)
            note = None
            if passed:
                left = smallest_covering(passed[1].packs, vehicle, 0.0, ambient_c)
                why = f"has no pack that covers the last {next_km:.0f} km" if left else "has no packs left"
                note = f"{passed[1].name} {why}, so {s.name} is offered"
            options.append({
                "kind": "shorter_leg",
                "title": f"Take {best.id} and swap again at {s.name}",
                "detail": f"{best.id} covers up to {leg_km:.0f} km. {second.id} at {s.name}, {road_km:.1f} km from here, "
                          f"covers the last {next_km:.0f} km and will be held for the driver. Only if the driver agrees",
                "pack_id": best.id,
                "station_id": s.id,
                "next_pack_id": second.id,
                "note": note,
                "leg_km": leg_km,
                "next_km": next_km,
                "next_kwh": next_kwh,
                "requires_consent": True,
            })

    # 4. Escalate. Always available, always recorded.
    options.append({
        "kind": "escalate",
        "title": "Escalate to operations",
        "detail": "Request assistance or replenishment. The unmet request and its reason are recorded",
        "requires_consent": False,
    })

    # Capacity shortage: packs exist but are all too degraded.
    shortage = None
    avail = [p for p in here if p.status == "available" and p.battery_type == vehicle.battery_type and not safety_exclusions(p)]
    if avail and all(p.soh < 0.85 for p in avail):
        shortage = {
            "message": f"All {len(avail)} available compatible packs are degraded (SoH below 85%)",
            "action": "Report capacity shortage, request rebalancing",
            "maintenance": sorted(p.id for p in avail),
        }

    return {"options": options, "capacity_shortage": shortage}
