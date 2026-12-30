"""Step 03: exclude incompatible, unsafe, unverified and unavailable packs.

Energy estimate per pack lives here too, so the filter and the match use the
same numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .types import LIMITS, PackView, VehicleSpec

# Exclusions that no operator override may bypass.
HARD_BLOCKS = {"fault", "overheat", "too_cold"}


@dataclass
class Exclusion:
    code: str
    label: str

    def as_dict(self) -> dict:
        return {"code": self.code, "label": self.label, "hard": self.code in HARD_BLOCKS}


@dataclass
class PackEnergy:
    kwh: float
    confidence: float
    notes: list[str] = field(default_factory=list)


def pack_energy(p: PackView, ambient_c: float = 30.0, *, at_full_charge: bool = False) -> PackEnergy:
    notes: list[str] = []
    soc = 1.0 if at_full_charge else p.soc
    if p.usable_kwh_reported is not None and not at_full_charge:
        kwh = p.usable_kwh_reported
        notes.append("BMS reports usable energy, so SoH is not applied twice")
    else:
        kwh = p.nominal_kwh * p.soh * soc
    conf = 0.95
    if not p.measured_history:
        rated = p.nominal_kwh * soc * LIMITS["new_pack_derate"]
        if rated < kwh:
            kwh = rated
        notes.append("New pack: conservative rated capacity until measured history exists")
        conf -= 0.15
    if ambient_c <= 12:
        kwh *= LIMITS["cold_derate"]
        notes.append("Cold ambient derate")
    if p.resistance_mohm >= LIMITS["resistance_warn_mohm"]:
        kwh *= LIMITS["resistance_derate"]
        notes.append(f"High internal resistance {p.resistance_mohm:.0f} mΩ")
        conf -= 0.10
    if p.soh < 0.80:
        conf -= 0.10
    age = p.telemetry_age_s or 0
    if age > 120:
        conf -= 0.05
    return PackEnergy(kwh=kwh, confidence=max(conf, 0.3), notes=notes)


def safety_exclusions(p: PackView) -> list[Exclusion]:
    """Checks that make a pack unsafe or unverified, regardless of status."""
    out: list[Exclusion] = []
    if p.fault:
        out.append(Exclusion("fault", f"Active fault: {p.fault}. Blocked, no override"))
    if p.temp_c > LIMITS["max_temp_c"]:
        out.append(Exclusion("overheat", f"Pack at {p.temp_c:.0f}°C, above {LIMITS['max_temp_c']:.0f}°C limit. Blocked"))
    elif p.temp_c < LIMITS["min_temp_c"]:
        out.append(Exclusion("too_cold", f"Pack at {p.temp_c:.0f}°C, below operating window"))
    if p.telemetry_age_s is None:
        out.append(Exclusion("no_telemetry", "No telemetry. Safety status unknown, treated as unverified"))
    elif p.telemetry_age_s > LIMITS["telemetry_max_age_s"]:
        out.append(Exclusion("stale_telemetry", f"Telemetry {p.telemetry_age_s / 60:.0f} min old. Unverified"))
    if p.soc_secondary is not None and abs(p.soc - p.soc_secondary) > LIMITS["sensor_conflict_soc"]:
        out.append(Exclusion(
            "sensor_conflict",
            f"BMS says {p.soc:.0%}, independent estimate {p.soc_secondary:.0%}. Hold for verification"))
    if not p.commissioned:
        out.append(Exclusion("not_commissioned", "Identity or commissioning data not verified"))
    return out


def exclusions(p: PackView, vehicle: VehicleSpec) -> list[Exclusion]:
    out = safety_exclusions(p)
    if p.battery_type != vehicle.battery_type:
        out.append(Exclusion("incompatible", f"{p.battery_type} is not approved for {vehicle.name}"))
    if p.status != "available":
        label = {
            "charging": f"Charging, ready in {p.charge_eta_min:.0f} min" if p.charge_eta_min is not None else "Charging",
            "reserved": "Reserved for another driver",
            "issued": "Issued",
            "quarantined": "Quarantined",
        }.get(p.status, p.status.capitalize())
        out.append(Exclusion(p.status, label))
    return out
