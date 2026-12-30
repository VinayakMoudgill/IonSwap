"""Step 02: estimate energy to the next swap, with a margin for uncertainty."""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .types import DriverProfile, Flag, TripContext, VehicleSpec

DEFAULT_NEW_DRIVER_KM = 70.0   # conservative fleet trip when nothing is known
CITY_KMPH = 11.0               # average e-rickshaw speed incl. stops
INFLATED_RATIO = 1.6           # declared > 1.6x usual -> ask


@dataclass
class DemandEstimate:
    distance_km: float
    distance_source: str
    usual_km: float | None
    wh_per_km: float            # effective, after load and conditions
    base_wh_per_km: float       # before adjustments
    wh_source: str
    factors: list[dict]
    trip_kwh: float
    margin_pct: float
    target_kwh: float
    confidence: str
    confidence_score: float
    history_trips: int
    questions: list[str] = field(default_factory=list)
    flags: list[Flag] = field(default_factory=list)

    @property
    def margin_km(self) -> float:
        return self.distance_km * self.margin_pct

    @property
    def required_km(self) -> float:
        return self.distance_km * (1 + self.margin_pct)

    def as_dict(self) -> dict:
        return {
            "distance_km": self.distance_km,
            "distance_source": self.distance_source,
            "usual_km": self.usual_km,
            "wh_per_km": self.wh_per_km,
            "base_wh_per_km": self.base_wh_per_km,
            "wh_source": self.wh_source,
            "factors": self.factors,
            "trip_kwh": self.trip_kwh,
            "margin_pct": self.margin_pct,
            "margin_km": self.margin_km,
            "required_km": self.required_km,
            "target_kwh": self.target_kwh,
            "confidence": self.confidence,
            "confidence_score": self.confidence_score,
            "history_trips": self.history_trips,
            "questions": self.questions,
            "flags": [f.as_dict() for f in self.flags],
        }


def _percentile(values: list[float], p: float) -> float:
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def estimate_demand(driver: DriverProfile, vehicle: VehicleSpec, ctx: TripContext) -> DemandEstimate:
    recent = driver.trips[-20:]
    n = len(recent)
    flags: list[Flag] = []
    questions: list[str] = []

    # --- Energy per km -------------------------------------------------
    conservative = vehicle.base_wh_per_km * 1.10
    cv = 0.0
    if ctx.override_wh_per_km is not None:
        wh, wh_source = ctx.override_wh_per_km, "Pinned for worked example"
    elif n >= 5:
        whs = [t[1] for t in recent]
        wh = statistics.median(whs)
        cv = statistics.pstdev(whs) / max(statistics.mean(whs), 1e-9)
        wh_source = f"Personal median of last {n} trips"
    elif n >= 1:
        w = n / 5
        wh = w * statistics.median([t[1] for t in recent]) + (1 - w) * conservative
        wh_source = f"Blend of {n} trips and conservative vehicle average"
    else:
        wh = conservative
        wh_source = "Conservative vehicle average (no history)"

    # --- Distance ------------------------------------------------------
    usual = _percentile([t[0] for t in recent], 0.75) if n >= 3 else None
    if ctx.declared_km is not None:
        distance, source = float(ctx.declared_km), "Declared by driver"
        if usual and ctx.declared_km > usual * INFLATED_RATIO:
            if ctx.declared_reason:
                flags.append(Flag(
                    "distance_exception_accepted",
                    f"Declared {ctx.declared_km:.0f} km is above the usual {usual:.0f} km. Reason given: {ctx.declared_reason.replace('_', ' ')}",
                    "Plan for the declared distance", "info"))
            else:
                questions.append(f"Declared {ctx.declared_km:.0f} km is well above the usual {usual:.0f} km. Has the route or shift changed?")
                flags.append(Flag(
                    "distance_above_pattern",
                    f"Declared distance is {ctx.declared_km / usual:.1f}x this driver's usual trip",
                    "Ask about a route or shift change before issue", "warn"))
            if driver.inconsistency_count >= 3:
                flags.append(Flag(
                    "repeated_inconsistency",
                    f"{driver.inconsistency_count} earlier declarations did not match actual use",
                    "Flag for review. Do not refuse service", "warn"))
    elif usual is not None:
        distance, source = usual, f"Usual trip (75th percentile of {n})"
        if ctx.shift_hours_left is not None:
            shift_km = ctx.shift_hours_left * CITY_KMPH
            if shift_km < usual:
                distance, source = shift_km, f"Remaining shift ({ctx.shift_hours_left:g} h)"
    else:
        distance, source = DEFAULT_NEW_DRIVER_KM, "Conservative default (no history)"
        questions.append("No trip history yet. Ask the driver for the planned distance")

    # --- Load and conditions -------------------------------------------
    factors: list[dict] = []

    def add(label: str, pct: float) -> None:
        if pct:
            factors.append({"label": label, "pct": pct})

    add(f"{ctx.extra_passengers} extra passenger{'s' if ctx.extra_passengers != 1 else ''}", 0.04 * ctx.extra_passengers)
    add(f"{ctx.extra_cargo_kg:.0f} kg extra cargo", 0.025 * (ctx.extra_cargo_kg / 25))
    if ctx.hilly:
        add("Hilly route", 0.08)
    if ctx.traffic == "heavy":
        add("Heavy traffic", 0.07)
    if ctx.ambient_c >= 38:
        add(f"Heat {ctx.ambient_c:.0f}°C", 0.05)
    elif ctx.ambient_c <= 12:
        add(f"Cold {ctx.ambient_c:.0f}°C", 0.10)
    if ctx.rain:
        add("Rain", 0.04)

    if ctx.extra_passengers > vehicle.max_passengers or ctx.extra_cargo_kg > vehicle.max_cargo_kg:
        flags.append(Flag(
            "load_over_limit",
            f"Load is outside the approved limit for {vehicle.name} "
            f"(max {vehicle.max_passengers} passengers, {vehicle.max_cargo_kg:.0f} kg)",
            "Review the load with the driver before issue", "warn"))

    adj = 1 + sum(f["pct"] for f in factors)
    eff_wh = wh * adj
    trip_kwh = distance * eff_wh / 1000

    # --- Margin and confidence -----------------------------------------
    if ctx.override_margin is not None:
        margin = ctx.override_margin
    elif n >= 5:
        margin = min(max(0.10 + 1.5 * cv, 0.15), 0.30)
    elif n >= 1:
        margin = 0.25
    else:
        margin = 0.30

    if n >= 2 and cv == 0.0:
        whs = [t[1] for t in recent]
        kms = [t[0] for t in recent]
        # Few trips: spread in energy use and distance both lower confidence.
        cv = max(statistics.pstdev(whs) / statistics.mean(whs), statistics.pstdev(kms) / statistics.mean(kms) / 2)

    score = 0.95
    if n < 5:
        score -= 0.25 if n == 0 else 0.15
    score -= min(cv * 1.5, 0.25)
    score -= 0.03 * len(factors)
    if any(f.code == "distance_above_pattern" for f in flags):
        score -= 0.15
    if ctx.declared_km is None and usual is None:
        score -= 0.10
    score = max(min(score, 0.99), 0.2)
    confidence = "high" if score >= 0.8 else "medium" if score >= 0.6 else "low"

    if confidence == "low" and not questions and ctx.declared_km is None:
        questions.append("Confidence is low. Ask for planned distance, it could change the selection")

    return DemandEstimate(
        distance_km=distance,
        distance_source=source,
        usual_km=usual,
        wh_per_km=eff_wh,
        base_wh_per_km=wh,
        wh_source=wh_source,
        factors=factors,
        trip_kwh=trip_kwh,
        margin_pct=margin,
        target_kwh=trip_kwh * (1 + margin),
        confidence=confidence,
        confidence_score=score,
        history_trips=n,
        questions=questions,
        flags=flags,
    )
