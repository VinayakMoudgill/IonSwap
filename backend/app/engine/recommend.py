"""Step 04: compare usable energy with demand and pick the best eligible option.

Ranking, among options that already cover the target:
  surplus  - smaller is better, keeps big packs free for long trips
  confidence - uncertain packs need a bigger surplus to win
  wear     - very deep discharge of a small pack costs cycle life
  scarcity - extra cost for using a top-capacity pack when long trips are forecast
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

from .demand import DemandEstimate
from .eligibility import Exclusion, PackEnergy, exclusions, pack_energy
from .types import PackView, VehicleSpec


@dataclass
class Evaluated:
    pack: PackView
    energy: PackEnergy
    excluded: list[Exclusion]
    meets: bool

    @property
    def eligible(self) -> bool:
        return not self.excluded

    def as_dict(self, wh_per_km: float, target_kwh: float) -> dict:
        p = self.pack
        return {
            "id": p.id,
            "battery_type": p.battery_type,
            "status": p.status,
            "soc": p.soc,
            "soh": p.soh,
            "energy_kwh": self.energy.kwh,
            "range_km": self.energy.kwh * 1000 / wh_per_km,
            "confidence": self.energy.confidence,
            "notes": self.energy.notes,
            "eligible": self.eligible,
            "meets": self.meets,
            "shortfall_kwh": max(target_kwh - self.energy.kwh, 0.0),
            "excluded": [e.as_dict() for e in self.excluded],
        }


@dataclass
class Option:
    packs: list[Evaluated]
    score: float
    score_parts: dict

    @property
    def kwh(self) -> float:
        return sum(e.energy.kwh for e in self.packs)

    @property
    def confidence(self) -> float:
        return min(e.energy.confidence for e in self.packs)

    @property
    def ids(self) -> list[str]:
        return [e.pack.id for e in self.packs]


@dataclass
class Recommendation:
    status: str                       # ok | no_pack
    best: Option | None
    alternatives: list[Option]
    evaluated: list[Evaluated]
    reason: str
    demand: DemandEstimate
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        d = self.demand
        def opt(o: Option) -> dict:
            return {
                "pack_ids": o.ids,
                "energy_kwh": o.kwh,
                "range_km": o.kwh * 1000 / d.wh_per_km,
                "surplus_kwh": o.kwh - d.target_kwh,
                "confidence": o.confidence,
                "score": o.score,
                "score_parts": o.score_parts,
            }
        return {
            "status": self.status,
            "best": opt(self.best) if self.best else None,
            "alternatives": [opt(o) for o in self.alternatives],
            "evaluated": [e.as_dict(d.wh_per_km, d.target_kwh) for e in self.evaluated],
            "reason": self.reason,
            "notes": self.notes,
            "demand": d.as_dict(),
        }


def evaluate(packs: list[PackView], vehicle: VehicleSpec, target_per_pack: float, ambient_c: float) -> list[Evaluated]:
    out = []
    for p in packs:
        en = pack_energy(p, ambient_c)
        ex = exclusions(p, vehicle)
        # Compare unrounded values. A pack exactly at the target qualifies.
        out.append(Evaluated(p, en, ex, meets=en.kwh >= target_per_pack))
    return out


def _score(option_kwh: float, conf: float, target: float, n_packs: int, top_capacity: float, long_trips_expected: int) -> tuple[float, dict]:
    surplus = (option_kwh - target) / target
    uncertainty = (1 - conf) * 0.8
    dod = target / option_kwh if option_kwh else 1.0
    wear = 0.05 if dod > 0.97 else 0.0
    scarcity = 0.15 if (long_trips_expected > 0 and option_kwh / n_packs >= top_capacity * 0.97) else 0.0
    parts = {"surplus": surplus, "uncertainty": uncertainty, "wear": wear, "scarcity": scarcity}
    return sum(parts.values()), parts


def recommend(
    demand: DemandEstimate,
    vehicle: VehicleSpec,
    packs: list[PackView],
    *,
    ambient_c: float = 30.0,
    long_trips_expected: int = 0,
) -> Recommendation:
    target = demand.target_kwh
    n = vehicle.packs_required
    evaluated = evaluate(packs, vehicle, target / n, ambient_c)
    eligible = [e for e in evaluated if e.eligible]
    top = max((e.energy.kwh for e in eligible), default=0.0)

    options: list[Option] = []
    if n == 1:
        for e in eligible:
            if e.meets:
                s, parts = _score(e.energy.kwh, e.energy.confidence, target, 1, top, long_trips_expected)
                options.append(Option([e], s, parts))
    else:
        # Multi-pack: validate the complete combination (same approved type, combined energy).
        for combo in combinations(eligible, n):
            kwh = sum(c.energy.kwh for c in combo)
            if kwh >= target and len({c.pack.battery_type for c in combo}) == 1:
                conf = min(c.energy.confidence for c in combo)
                s, parts = _score(kwh, conf, target, n, top, long_trips_expected)
                options.append(Option(list(combo), s, parts))
        # Mark individual packs as meeting if they are part of any valid set.
        in_set = {e.pack.id for o in options for e in o.packs}
        for e in evaluated:
            e.meets = e.pack.id in in_set or e.meets

    options.sort(key=lambda o: o.score)
    if not options:
        return Recommendation("no_pack", None, [], evaluated, _no_pack_reason(demand, evaluated), demand)

    best = options[0]
    return Recommendation("ok", best, options[1:4], evaluated, explain(best, options[1:], demand, evaluated), demand)


def explain(best: Option, others: list[Option], d: DemandEstimate, evaluated: list[Evaluated]) -> str:
    rng = best.kwh * 1000 / d.wh_per_km
    ids = " + ".join(best.ids)
    s = (f"Issue {ids}. It covers the planned {d.distance_km:.0f} km plus the "
         f"{d.margin_km:.0f} km margin. Its estimated range is {rng:.0f} km")
    bigger = [o for o in others if o.kwh > best.kwh + 0.2]
    if bigger:
        big = max(bigger, key=lambda o: o.kwh)
        s += f", leaving {' + '.join(big.ids)} available for a longer trip"
    elif others and best.score_parts.get("uncertainty", 0) < others[0].score_parts.get("uncertainty", 0):
        s += f". Chosen over {' + '.join(others[0].ids)} because its readings are more certain"
    return s


def _no_pack_reason(d: DemandEstimate, evaluated: list[Evaluated]) -> str:
    safe_avail = [e for e in evaluated if e.eligible]
    if not safe_avail:
        return f"No verified, compatible pack is available. Needed {d.target_kwh:.2f} kWh for {d.required_km:.0f} km"
    best = max(safe_avail, key=lambda e: e.energy.kwh)
    rng = best.energy.kwh * 1000 / d.wh_per_km
    return (f"No pack covers {d.required_km:.0f} km. The best available, {best.pack.id}, "
            f"reaches about {rng:.0f} km. Do not issue a pack known to fall short")
