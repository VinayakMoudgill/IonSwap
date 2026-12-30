"""Plain data types shared by the decision engine, the API and the simulator.

The engine never touches the database: callers convert rows into these views,
so every rule can be unit tested and replayed in simulation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


# Approved limits. In production these come from the equipment provider.
LIMITS = {
    "max_temp_c": 45.0,          # block issue above this pack temperature
    "min_temp_c": 0.0,           # block issue below this pack temperature
    "telemetry_max_age_s": 300,  # older than this = unverified
    "sensor_conflict_soc": 0.08, # BMS vs independent SoC estimate disagreement
    "resistance_warn_mohm": 60,  # derate and lower confidence
    "new_pack_derate": 0.90,     # conservative rated performance for packs with no history
    "cold_derate": 0.93,         # usable energy at ambient <= 12 C
    "resistance_derate": 0.96,
}


@dataclass
class VehicleSpec:
    id: str
    name: str
    battery_type: str          # approved battery configuration
    packs_required: int        # packs per swap
    base_wh_per_km: float      # fleet average for this vehicle
    max_passengers: int
    max_cargo_kg: float


@dataclass
class DriverProfile:
    id: str
    name: str
    trips: list[tuple[float, float]] = field(default_factory=list)  # (km, wh_per_km), oldest first
    inconsistency_count: int = 0


@dataclass
class TripContext:
    declared_km: Optional[float] = None
    declared_reason: Optional[str] = None   # route_change | extra_shift | long_trip | other
    extra_passengers: int = 0               # above the driver's usual load
    extra_cargo_kg: float = 0.0
    hilly: bool = False
    traffic: str = "normal"                 # light | normal | heavy
    ambient_c: float = 30.0
    rain: bool = False
    shift_hours_left: Optional[float] = None
    # Worked-example mode: pin values instead of estimating them.
    override_wh_per_km: Optional[float] = None
    override_margin: Optional[float] = None


@dataclass
class PackView:
    id: str
    battery_type: str
    nominal_kwh: float
    soc: float
    soh: float
    status: str                       # available | charging | reserved | issued | quarantined
    fault: Optional[str] = None
    temp_c: float = 30.0
    telemetry_age_s: Optional[float] = 0.0   # None = no telemetry at all
    soc_secondary: Optional[float] = None    # independent estimate (coulomb count)
    commissioned: bool = True
    measured_history: bool = True
    usable_kwh_reported: Optional[float] = None
    resistance_mohm: float = 40.0
    cycle_count: int = 300
    charge_eta_min: Optional[float] = None
    station_id: str = ""


@dataclass
class Flag:
    code: str
    message: str
    action: str
    severity: str = "info"   # info | warn | block

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "action": self.action, "severity": self.severity}
