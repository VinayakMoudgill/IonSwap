"""Synthetic demo data. B101-B105 match the worked example in the design notes."""
from __future__ import annotations

import random
from datetime import timedelta

from sqlalchemy.orm import Session

from .db import Base, Battery, Driver, Event, Reservation, Station, VehicleModel, engine, now

HERE = "OKH"
L3, LOADER, L5 = "LFP-51V-4", "LFP-51V-4", "LFP-60V-5"


def _trips(rng: random.Random, n: int, km: tuple[float, float], wh: tuple[float, float]) -> list[dict]:
    t0 = now() - timedelta(days=n)
    return [{"km": round(rng.uniform(*km), 1), "wh_per_km": round(rng.uniform(*wh), 1),
             "at": (t0 + timedelta(days=i)).isoformat()} for i in range(n)]


def _history(rng: random.Random, n: int, nominal: float, soh: float) -> list[dict]:
    t0 = now() - timedelta(days=n * 2)
    out = []
    for i in range(n):
        km = rng.uniform(30, 75)
        est = km * 40 * 1.2 / 1000
        actual = km * rng.uniform(37, 45) / 1000
        out.append({"at": (t0 + timedelta(days=i * 2)).isoformat(), "km": round(km, 1),
                    "est_kwh": round(est, 2), "actual_kwh": round(actual, 2),
                    "soh": round(min(soh + (n - i) * 0.002, 1.0), 3), "temp_max_c": round(rng.uniform(31, 41), 1)})
    return out


def reset_and_seed(eng=engine) -> None:
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    rng = random.Random(42)
    t = now()
    with Session(eng) as s:
        s.add_all([
            Station(id=HERE, name="Okhla Phase 2", area="South Delhi", x_km=0, y_km=0, queue_len=8),
            Station(id="GVP", name="Govindpuri", area="South Delhi", x_km=1.6, y_km=1.8, queue_len=4),
            Station(id="KLK", name="Kalkaji", area="South Delhi", x_km=-1.2, y_km=2.9, queue_len=2),
            Station(id="NHP", name="Nehru Place", area="South Delhi", x_km=-2.8, y_km=3.1, queue_len=6),
            Station(id="SRT", name="Sarita Vihar", area="South Delhi", x_km=3.9, y_km=-3.2, queue_len=1),
            Station(id="LJN", name="Lajpat Nagar", area="South Delhi", x_km=-4.6, y_km=5.4, queue_len=3, is_open=False),
        ])
        s.add_all([
            VehicleModel(id="L3", name="E-rickshaw L3", battery_type=L3, packs_required=1, base_wh_per_km=40, max_passengers=4, max_cargo_kg=250),
            VehicleModel(id="LDR", name="E-loader", battery_type=LOADER, packs_required=2, base_wh_per_km=62, max_passengers=1, max_cargo_kg=500),
            VehicleModel(id="L5", name="E-auto L5", battery_type=L5, packs_required=1, base_wh_per_km=52, max_passengers=3, max_cargo_kg=150),
        ])
        s.flush()  # parents first: Postgres enforces the foreign keys

        def pack(id, soc, soh, *, status="available", type_=L3, nominal=4.0, **kw):
            hist_n = kw.pop("hist_n", 10)
            return Battery(
                id=id, station_id=kw.pop("station", HERE), battery_type=type_, nominal_kwh=nominal,
                soc=soc, soh=soh, status=status,
                cycle_count=kw.pop("cycles", int((1 - soh) * 4000 + rng.randint(40, 120))),
                age_days=kw.pop("age", int((1 - soh) * 2400 + rng.randint(20, 90))),
                temp_c=kw.pop("temp", round(rng.uniform(29, 35), 1)),
                resistance_mohm=kw.pop("res", round(30 + (1 - soh) * 80 + rng.uniform(-3, 3), 1)),
                telemetry_at=kw.pop("tel", t), charge_rate=kw.pop("rate", 0.0),
                history=_history(rng, hist_n, nominal, soh) if hist_n else [],
                repairs=kw.pop("repairs", []), slot=kw.pop("slot", 0), **kw)

        here = [
            pack("B101", 1.00, 0.98), pack("B102", 1.00, 0.82), pack("B103", 0.95, 0.75),
            pack("B104", 0.90, 0.95), pack("B105", 1.00, 0.96, fault="Cell imbalance (BMS code 0x2C)"),
            pack("B106", 0.62, 0.93), pack("B107", 0.48, 0.90, status="charging", rate=0.02),
            pack("B108", 0.80, 0.88),
            pack("B109", 1.00, 0.91, temp=51.0),
            pack("B110", 0.97, 0.94, tel=None, telemetry_live=False),
            pack("B111", 0.92, 0.90, soc_secondary=0.74),
            pack("B112", 1.00, 1.00, commissioned=False, measured_history=False, hist_n=0, cycles=0, age=2),
            pack("B113", 1.00, 1.00, measured_history=False, hist_n=0, cycles=3, age=6),
            pack("B114", 0.70, 0.87, status="charging", rate=0.018),
            pack("B115", 0.99, 0.89, usable_kwh_reported=3.45),
            pack("B116", 1.00, 0.94, type_=L5, nominal=5.0),
            pack("B117", 0.85, 0.92, type_=L5, nominal=5.0),
            pack("B118", 0.55, 0.79, status="charging", rate=0.012),
            pack("B119", 1.00, 0.78, status="quarantined",
                 repairs=[{"at": (t - timedelta(days=3)).isoformat(), "note": "Connector pitting, awaiting inspection"}]),
            pack("B120", 0.76, 0.97, res=68.0),
        ]
        for i, b in enumerate(here):
            b.slot = i + 1
        s.add_all(here)

        # Remote stock.
        remote = {
            "GVP": [(0.60, 0.84), (0.40, 0.90), (1.0, 0.80)],
            "KLK": [(1.0, 0.99), (1.0, 0.97), (0.85, 0.93), (0.7, 0.88)],
            "NHP": [(1.0, 0.92), (0.9, 0.86)],
            "SRT": [(0.75, 0.81), (0.5, 0.92)],
            "LJN": [(1.0, 0.99)],
        }
        n = 200
        for sid, packs in remote.items():
            for j, (soc, soh) in enumerate(packs):
                s.add(pack(f"B{n}", soc, soh, station=sid, slot=j + 1, hist_n=4))
                n += 1

        D = lambda **kw: Driver(**kw)
        s.add_all([
            D(id="D01", name="Ramesh Kumar", vehicle_model_id="L3", vehicle_reg="DL 1E 4821", zone="Okhla",
              trips=_trips(rng, 14, (58, 68), (39, 41)), incoming_kwh=0.5, scenario="Worked example",
              preset={"declared_km": 65, "override_wh_per_km": 40, "override_margin": 0.20}),
            D(id="D02", name="Sunita Devi", vehicle_model_id="L3", vehicle_reg="DL 1E 7710", zone="Govindpuri",
              trips=_trips(rng, 20, (34, 48), (38, 42)), incoming_kwh=0.7, scenario="Usual pattern"),
            D(id="D03", name="Imran Khan", vehicle_model_id="L3", vehicle_reg="DL 1E 9034", zone="Okhla",
              trips=[], incoming_kwh=0.4, scenario="New driver"),
            D(id="D04", name="Pooja Yadav", vehicle_model_id="L3", vehicle_reg="DL 1E 3367", zone="Kalkaji",
              trips=_trips(rng, 18, (32, 44), (39, 42)), inconsistency_count=3, incoming_kwh=0.6,
              scenario="Declared distance above pattern", preset={"declared_km": 95}),
            D(id="D05", name="Arjun Singh", vehicle_model_id="L3", vehicle_reg="DL 1E 5502", zone="Sarita Vihar",
              trips=_trips(rng, 16, (70, 90), (40, 43)), incoming_kwh=0.55, scenario="No pack qualifies",
              preset={"declared_km": 105, "declared_reason": "long_trip"}),
            D(id="D06", name="Mohan Lal", vehicle_model_id="LDR", vehicle_reg="DL 1L 2209", zone="Okhla",
              trips=_trips(rng, 12, (40, 52), (60, 66)), incoming_kwh=0.8, scenario="Two-pack vehicle, extra cargo",
              preset={"extra_cargo_kg": 150}),
            D(id="D07", name="Farida Begum", vehicle_model_id="L5", vehicle_reg="DL 1R 8840", zone="Nehru Place",
              trips=_trips(rng, 15, (55, 70), (50, 54)), incoming_kwh=0.9, scenario="Different battery type"),
            D(id="D08", name="Vikram Rao", vehicle_model_id="L3", vehicle_reg="DL 1E 6198", zone="Lajpat Nagar",
              trips=_trips(rng, 7, (20, 70), (34, 50)), incoming_kwh=0.5, scenario="Load over vehicle limit",
              preset={"extra_passengers": 6}),
        ])
        for i, did in enumerate(["D01", "D02", "D03", "D04", "D05", "D06", "D07", "D08"]):
            d = s.get(Driver, did)
            d.in_queue = True
            d.queued_at = t - timedelta(minutes=14 - i * 1.5)
        s.add(Event(kind="system", station_id=HERE, message="Station data loaded (synthetic)"))
        s.commit()
