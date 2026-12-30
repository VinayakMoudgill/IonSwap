"""The design notes' exception list as runnable acceptance scenarios.

Each scenario runs against a fresh in-memory copy of the station, so it can be
run live from the UI without touching the demo data. pytest runs the same
functions (tests/test_scenarios.py).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Callable

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from . import services as svc
from .db import Battery, Event, Reservation, now
from .engine.demand import estimate_demand
from .engine.fallback import build_fallbacks
from .engine.matcher import QueueRequest, first_come, solve
from .engine.recommend import recommend
from .engine.simulation import SimParams, run_simulation
from .engine.types import DriverProfile, PackView, TripContext, VehicleSpec
from .seed import reset_and_seed

L3 = VehicleSpec("L3", "E-rickshaw L3", "LFP-51V-4", 1, 40.0, 4, 250)


@dataclass
class Scenario:
    id: str
    group: str
    title: str
    expectation: str
    fn: Callable[["Ctx"], None]


class Ctx:
    def __init__(self) -> None:
        eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        reset_and_seed(eng)
        self.s = Session(eng, expire_on_commit=False)
        self.eng = eng
        self.checks: list[dict] = []
        self.operator: str = ""
        self.action: str = ""

    def check(self, label: str, ok: bool, detail: str = "") -> None:
        self.checks.append({"label": label, "ok": bool(ok), "detail": detail})

    def say(self, operator: str, action: str = "") -> None:
        self.operator, self.action = operator, action

    def rec(self, driver: str, **ctx) -> dict:
        return svc.run_recommendation(self.s, driver, ctx)

    def reserve(self, driver: str, ids: list[str], target: float, rid: str, **kw) -> dict:
        return svc.reserve(self.s, {"request_id": rid, "driver_id": driver, "battery_ids": ids,
                                    "target_kwh": target, **kw})

    def expect_error(self, fn: Callable, code: str) -> svc.SwapError | None:
        try:
            fn()
        except svc.SwapError as e:
            self.s.rollback()
            self.check(f"Refused with '{code}'", e.code == code, e.message)
            return e
        self.check(f"Refused with '{code}'", False, "Call succeeded")
        return None


# --------------------------------------------------------------------------- scenarios

def worked_example(c: Ctx) -> None:
    r = c.rec("D01", declared_km=65, override_wh_per_km=40, override_margin=0.2)
    c.check("Target is 3.12 kWh", abs(r["demand"]["target_kwh"] - 3.12) < 1e-9, f"{r['demand']['target_kwh']:.4f}")
    c.check("B102 recommended", r["best"]["pack_ids"] == ["B102"], str(r["best"]["pack_ids"]))
    ev = {e["id"]: e for e in r["evaluated"]}
    c.check("B103 below target despite 95% SoC", not ev["B103"]["meets"], f"{ev['B103']['energy_kwh']:.2f} kWh")
    c.check("B105 blocked by active fault", any(x["code"] == "fault" for x in ev["B105"]["excluded"]))
    c.check("Reason names the margin and the spare pack", "13 km margin" in r["reason"] and "B101" in r["reason"], r["reason"])
    c.say(r["reason"], "Reserve B102 and scan it at handover")


def boundaries(c: Ctx) -> None:
    v = L3
    d = estimate_demand(DriverProfile("x", "x"), v, TripContext(declared_km=65, override_wh_per_km=40, override_margin=0.2))
    t = d.target_kwh
    mk = lambda i, kwh, **kw: PackView(i, v.battery_type, 4.0, 1.0, 1.0, "available", usable_kwh_reported=kwh, **kw)
    packs = [mk("BELOW", t - 1e-9), mk("AT", t), mk("ABOVE", t + 1e-9), mk("AT_FAULT", t, fault="Isolation fault")]
    r = recommend(d, v, packs)
    ev = {e.pack.id: e for e in r.evaluated}
    c.check("Just below the target fails", not ev["BELOW"].meets, f"{ev['BELOW'].energy.kwh!r}")
    c.check("Exactly at the target qualifies", ev["AT"].meets and ev["AT"].eligible, f"{ev['AT'].energy.kwh!r}")
    c.check("Just above qualifies", ev["ABOVE"].meets)
    c.check("At the target with a fault is still excluded", not ev["AT_FAULT"].eligible)
    c.check("Exact pack wins on smallest surplus", r.best.ids == ["AT"], str(r.best.ids))
    c.say("Unrounded comparison: a pack at the target qualifies only when every other check passes")


def joint_allocation(c: Ctx) -> None:
    reqs = [QueueRequest("A", "Driver A", L3, 60 * 40 / 1000, 40, 5), QueueRequest("B", "Driver B", L3, 95 * 40 / 1000, 40, 2)]
    packs = [PackView("X", L3.battery_type, 4.0, 1.0, 1.0, "available"), PackView("Y", L3.battery_type, 4.0, 0.7, 1.0, "available")]
    fc, opt = first_come(reqs, packs), solve(reqs, packs)
    c.check("First available covers one request", fc["covered"] == 1)
    c.check("Joint allocation covers both", opt["covered"] == 2)
    c.check("Y goes to A, X goes to B", opt["assignments"]["A"]["pack_ids"] == ["Y"] and opt["assignments"]["B"]["pack_ids"] == ["X"])
    c.say("Give Y to A and X to B. Both requests are covered without adding inventory")


def s01_new_driver(c: Ctx) -> None:
    r = c.rec("D03")
    c.check("Asks for planned distance", any("planned distance" in q for q in r["demand"]["questions"]))
    c.check("Uses conservative vehicle average", "Conservative" in r["demand"]["wh_source"])
    c.check("Margin widened to 30%", abs(r["demand"]["margin_pct"] - 0.30) < 1e-9)
    r2 = c.rec("D03", declared_km=40)
    c.check("Declared distance used once given", r2["demand"]["distance_source"] == "Declared by driver")
    c.check("A pack is recommended", r2["status"] == "ok")
    c.say(r2["reason"], "Record actual use at return to personalise later estimates")


def s02_inflated(c: Ctx) -> None:
    r = c.rec("D04", declared_km=95)
    codes = [f["code"] for f in r["demand"]["flags"]]
    c.check("Flags distance above pattern", "distance_above_pattern" in codes)
    c.check("Flags repeated inconsistency for review", "repeated_inconsistency" in codes)
    c.check("Does not silently reduce the trip", r["demand"]["distance_km"] == 95)
    r2 = c.rec("D04", declared_km=95, declared_reason="route_change")
    c.check("Legitimate reason accepted", "distance_exception_accepted" in [f["code"] for f in r2["demand"]["flags"]])
    c.say(r["demand"]["questions"][0], "Ask about a route or shift change. Support it if legitimate, flag repeats for review")


def s03_changed_route(c: Ctx) -> None:
    r1 = c.rec("D02")
    issued = r1["best"]["pack_ids"][0]
    r2 = c.rec("D02", declared_km=95, declared_reason="route_change")
    c.check("Energy target recalculated upward", r2["demand"]["target_kwh"] > r1["demand"]["target_kwh"],
            f"{r1['demand']['target_kwh']:.2f} → {r2['demand']['target_kwh']:.2f} kWh")
    b = c.s.get(Battery, issued)
    pv = svc.pack_view(b)
    from .engine.eligibility import pack_energy
    fits = pack_energy(pv).kwh >= r2["demand"]["target_kwh"]
    from .engine.demand import DemandEstimate  # noqa
    spec = svc.vehicle_spec(c.s.get(svc.VehicleModel, "L3"))
    dem = estimate_demand(svc.driver_profile(c.s.get(svc.Driver, "D02")), spec, TripContext(declared_km=95, declared_reason="route_change"))
    others = []
    from sqlalchemy import select as _sel
    here = c.s.get(svc.Station, "OKH")
    for st in c.s.scalars(_sel(svc.Station).where(svc.Station.id != "OKH")):
        rows = c.s.scalars(_sel(Battery).where(Battery.station_id == st.id)).all()
        from .engine.fallback import StationView
        others.append(StationView(st.id, st.name, svc._distance(here, st), st.is_open, st.queue_len, [svc.pack_view(x) for x in rows]))
    fb = build_fallbacks(dem, spec, [pv], others, incoming_range_km=pack_energy(pv).kwh * 1000 / dem.wh_per_km)
    kinds = [o["kind"] for o in fb["options"]]
    c.check(f"Issued pack {issued} no longer covers the new route", not fits)
    c.check("Offers a reachable intermediate swap", "station" in kinds or "shorter_leg" in kinds, ", ".join(kinds))
    opt = next(o for o in fb["options"] if o["kind"] in ("station", "shorter_leg"))
    c.say(opt["title"] + ". " + opt["detail"], "Reserve at the intermediate station before redirecting")


def s04_higher_load(c: Ctx) -> None:
    base = c.rec("D02")["demand"]["target_kwh"]
    r = c.rec("D02", extra_passengers=2, extra_cargo_kg=50)
    c.check("Demand adjusted for permitted extra load", r["demand"]["target_kwh"] > base * 1.10,
            f"{base:.2f} → {r['demand']['target_kwh']:.2f} kWh")
    r2 = c.rec("D08", extra_passengers=6)
    c.check("Load outside vehicle limit flagged", "load_over_limit" in [f["code"] for f in r2["demand"]["flags"]])
    c.say(next(f["message"] for f in r2["demand"]["flags"] if f["code"] == "load_over_limit"), "Review the load before issue")


def s05_low_confidence(c: Ctx) -> None:
    d = estimate_demand(DriverProfile("x", "x", [(30, 36), (68, 49)]), L3, TripContext())
    c.check("Confidence is low", d.confidence == "low", f"{d.confidence_score:.2f}")
    c.check("Uses a conservative blended estimate", "Blend" in d.wh_source and d.base_wh_per_km > 40)
    c.check("Asks for one missing input", len(d.questions) == 1, d.questions[0] if d.questions else "")
    c.say(d.questions[0], "Ask for planned distance; it could change the selection")


def s06_rejects(c: Ctx) -> None:
    r = c.rec("D01", declared_km=65, override_wh_per_km=40, override_margin=0.2)
    t = r["demand"]["target_kwh"]
    h = c.reserve("D01", ["B102"], t, "req-06a")["reservation"]
    svc.release(c.s, h["id"], "Driver rejected pack")
    c.check("Old reservation released", c.s.get(Battery, "B102").status == "available")
    alt = r["alternatives"][0]["pack_ids"]
    h2 = c.reserve("D01", alt, t, "req-06b")["reservation"]
    c.check(f"Alternative {alt[0]} reserved", h2["status"] == "held")
    c.say(f"B102 covers {r['demand']['required_km']:.0f} km with margin. Offered {alt[0]} instead and released B102",
          "Show how the pack meets demand, then switch")


def s07_disadvantage(c: Ctx) -> None:
    sim = run_simulation(SimParams(policies=["first", "optimised"], inject=False))
    opt = next(x for x in sim["results"] if x["policy"] == "optimised")
    worst = max(opt["groups"].items(), key=lambda kv: kv[1]["unmet_rate"])
    c.check("Compares waits and shortfalls across trip groups", len(opt["groups"]) == 3)
    c.check("Disparity is measured", opt["wait_disparity"] >= 0, f"{opt['wait_disparity']:.1%}")
    c.say(f"Largest unmet rate: {worst[0]} trips at {worst[1]['unmet_rate']:.0%}. Gap across groups {opt['wait_disparity']:.0%}",
          "Investigate systematic gaps and adjust tie-breaking")


def s08_new_battery(c: Ctx) -> None:
    r = c.rec("D02")
    ev = {e["id"]: e for e in r["evaluated"]}
    c.check("New pack uses conservative rated capacity", abs(ev["B113"]["energy_kwh"] - 3.6) < 1e-9, f"{ev['B113']['energy_kwh']:.2f} kWh vs 4.00 nominal")
    c.check("Uncommissioned pack excluded", any(x["code"] == "not_commissioned" for x in ev["B112"]["excluded"]))
    c.say("B112: identity or commissioning data not verified. B113 rated at 3.60 kWh until measured history exists",
          "Verify commissioning data before first issue")


def s09_fault(c: Ctx) -> None:
    e = c.expect_error(lambda: c.reserve("D01", ["B105"], 3.0, "req-09a",
                                         override={"reason": "Driver in a hurry", "original": "B102"}), "hard_block")
    c.expect_error(lambda: c.reserve("D01", ["B109"], 3.0, "req-09b"), "hard_block")
    blocked = c.s.scalars(select(Event).where(Event.kind == "blocked")).all()
    c.check("Block is logged", len(blocked) >= 2)
    c.say(e.message if e else "", "Follow the approved escalation procedure")


def s10_sensors(c: Ctx) -> None:
    ev = {e["id"]: e for e in c.rec("D02")["evaluated"]}
    x = next((x for x in ev["B111"]["excluded"] if x["code"] == "sensor_conflict"), None)
    c.check("Conflicting readings hold the pack", x is not None)
    c.say(x["label"] if x else "", "Compare with recent history and independent diagnostics")


def s11_telemetry(c: Ctx) -> None:
    ev = {e["id"]: e for e in c.rec("D02")["evaluated"]}
    x = next((x for x in ev["B110"]["excluded"] if x["code"] == "no_telemetry"), None)
    c.check("Unknown safety status treated as unverified", x is not None)
    c.expect_error(lambda: c.reserve("D02", ["B110"], 1.0, "req-11"), "ineligible")
    c.say(x["label"] if x else "", "Exclude until approved checks confirm eligibility")


def s12_multi(c: Ctx) -> None:
    r = c.rec("D06", extra_cargo_kg=150)
    ids = r["best"]["pack_ids"]
    c.check("Two-pack set recommended", len(ids) == 2, " + ".join(ids))
    c.expect_error(lambda: c.reserve("D06", ids[:1], r["demand"]["target_kwh"], "req-12a"), "incomplete_set")
    h = c.reserve("D06", ids, r["demand"]["target_kwh"], "req-12b")["reservation"]
    c.check("Both reserved in one transaction", all(c.s.get(Battery, i).status == "reserved" for i in ids))
    svc.release(c.s, h["id"], "test")
    c.check("Both released together", all(c.s.get(Battery, i).status == "available" for i in ids))
    c.say(r["reason"], "Reserve and release the set as one transaction")


def s13_depletion(c: Ctx) -> None:
    r = c.rec("D02")
    ids, t = r["best"]["pack_ids"], r["demand"]["target_kwh"]
    h = c.reserve("D02", ids, t, "req-13", estimate=r["demand"])["reservation"]
    svc.handover(c.s, h["id"], ids)
    out = svc.record_return(c.s, {"battery_id": ids[0], "driver_id": "D02", "km": 30, "kwh_used": 2.4, "depleted_early": True})
    c.check("Driver assistance offered", "assist" in out)
    c.check("Shortfall not learned", out["learned"] is False)
    b = c.s.get(Battery, ids[0])
    b.shortfall_count = 1
    c.s.commit()
    b.status = "issued"
    out2 = svc.record_return(c.s, {"battery_id": ids[0], "driver_id": "D02", "km": 30, "kwh_used": 2.5, "depleted_early": True})
    c.check("Repeated shortfall quarantines the pack", c.s.get(Battery, ids[0]).status == "quarantined")
    c.say(out2["message"], "Inspect the pack")


def s14_no_pack(c: Ctx) -> None:
    r = c.rec("D05", declared_km=105, declared_reason="long_trip")
    c.check("No pack qualifies", r["status"] == "no_pack")
    kinds = [o["kind"] for o in r["fallback"]["options"]]
    c.check("Offers a verified alternative or escalation", "escalate" in kinds and len(kinds) >= 2, ", ".join(kinds))
    best_short = max((e for e in r["evaluated"] if e["eligible"]), key=lambda e: e["energy_kwh"])
    c.expect_error(lambda: c.reserve("D05", [best_short["id"]], r["demand"]["target_kwh"], "req-14"), "falls_short")
    c.say(r["reason"], r["fallback"]["options"][0]["title"])


def s15_degraded(c: Ctx) -> None:
    d = estimate_demand(DriverProfile("x", "x"), L3, TripContext(declared_km=80, override_wh_per_km=40, override_margin=0.2))
    packs = [PackView(f"D{i}", L3.battery_type, 4.0, 1.0, soh, "available") for i, soh in enumerate([0.76, 0.79, 0.81, 0.83])]
    r = recommend(d, L3, packs)
    fb = build_fallbacks(d, L3, packs, [], incoming_range_km=10)
    c.check("No pack qualifies", r.status == "no_pack")
    c.check("Capacity shortage reported", fb["capacity_shortage"] is not None)
    c.check("Packs listed for maintenance review", len(fb["capacity_shortage"]["maintenance"]) == 4)
    c.say(fb["capacity_shortage"]["message"], fb["capacity_shortage"]["action"])


def s16_simultaneous(c: Ctx) -> None:
    other = Session(c.eng, expire_on_commit=False)
    stale = c.s.get(Battery, "B101")
    _ = stale.version  # session A has read the pack
    svc.reserve(other, {"request_id": "req-16b", "driver_id": "D02", "battery_ids": ["B101"], "target_kwh": 1.0})
    err = c.expect_error(lambda: c.reserve("D01", ["B101"], 1.0, "req-16a"), "conflict")
    holds = c.s.scalars(select(Reservation).where(Reservation.status == "held")).all()
    c.check("Exactly one request won the reservation", len([h for h in holds if "B101" in h.battery_ids]) == 1)
    c.say(err.message if err else "", "Recompute for the other driver")


def s17_offline(c: Ctx) -> None:
    svc.set_online(c.s, False, False)
    c.expect_error(lambda: c.reserve("D02", ["B108"], 1.0, "req-17a"), "offline_paused")
    svc.set_online(c.s, False, True)
    res = c.reserve("D02", ["B108"], 1.0, "req-17b")["reservation"]
    c.check("Issue allowed with exclusive local control and fresh checks", res["offline_mode"] is True)
    c.say("Offline: issuing from locally controlled inventory with fresh safety checks only",
          "If exclusivity cannot be verified, pause issue and escalate")


def s18_peak(c: Ctx) -> None:
    f = svc.forecast(c.s, start_hour=7)
    m = svc.match_queue(c.s)
    c.check("Forecast covers the next hours", len(f["hours"]) == 8)
    c.check("Shortage detected and transfer requested", f["action"] is not None, f["action"]["request"] if f["action"] else "")
    c.check("Joint match covers at least as many as first-come", m["optimised"]["covered"] >= m["first_come"]["covered"],
            f"{m['first_come']['covered']} → {m['optimised']['covered']}")
    c.say(f["action"]["message"] if f["action"] else "", f["action"]["request"] if f["action"] else "")


def s19_override(c: Ctx) -> None:
    r = c.rec("D01", declared_km=65, override_wh_per_km=40, override_margin=0.2)
    t = r["demand"]["target_kwh"]
    c.expect_error(lambda: c.reserve("D01", ["B103"], t, "req-19a", operator_id="OP-17",
                                     override={"reason": "Driver asked", "original": "B102"}), "falls_short")
    c.reserve("D01", ["B104"], t, "req-19b", operator_id="OP-17", override={"reason": "Driver prefers B104", "original": "B102"})
    ev = c.s.scalars(select(Event).where(Event.kind == "override")).first()
    c.check("Override logged with operator, time, reason, original", ev is not None and ev.operator_id == "OP-17"
            and ev.payload.get("original") == "B102" and ev.at is not None, ev.message if ev else "")
    c.say(ev.message if ev else "", "Only eligible alternatives can be chosen")


def s20_stale(c: Ctx) -> None:
    h = c.reserve("D02", ["B108"], 1.0, "req-20")["reservation"]
    dup = c.reserve("D02", ["B108"], 1.0, "req-20")
    c.check("Duplicate request returns the same hold", dup["duplicate"] and dup["reservation"]["id"] == h["id"])
    c.expect_error(lambda: svc.handover(c.s, h["id"], ["B106"]), "scan_mismatch")
    res = c.s.get(Reservation, h["id"])
    res.expires_at = now() - timedelta(seconds=1)
    c.s.commit()
    svc.expire_holds(c.s)
    c.s.commit()
    c.check("Abandoned hold expires and pack returns", c.s.get(Battery, "B108").status == "available")
    c.expect_error(lambda: svc.handover(c.s, h["id"], ["B108"]), "hold_expired")
    h2 = c.reserve("D02", ["B108"], 1.0, "req-20b")["reservation"]
    svc.handover(c.s, h2["id"], ["B108"])
    again = svc.handover(c.s, h2["id"], ["B108"])
    c.check("Repeated handover does not issue twice", again["duplicate"])
    c.say("Scanned ID and inventory version rechecked before issue", "Expire abandoned holds, retry duplicates safely")


SCENARIOS: list[Scenario] = [
    Scenario("W", "Core", "Worked example", "Issue B102 for 65 km with a 20% margin", worked_example),
    Scenario("B", "Core", "Boundary values", "Just below fails, at or above passes", boundaries),
    Scenario("J", "Core", "Two drivers, two packs", "Joint allocation covers both", joint_allocation),
    Scenario("01", "Driver", "New driver", "Comparable vehicles and declared distance", s01_new_driver),
    Scenario("02", "Driver", "Inflated distance", "Ask, support exceptions, flag repeats", s02_inflated),
    Scenario("03", "Driver", "Changed route", "Recalculate, offer intermediate swap", s03_changed_route),
    Scenario("04", "Driver", "Higher load", "Adjust demand, flag over-limit loads", s04_higher_load),
    Scenario("05", "Driver", "Low confidence", "Conservative estimate, ask one input", s05_low_confidence),
    Scenario("06", "Driver", "Driver rejects pack", "Offer another, release the old hold", s06_rejects),
    Scenario("07", "Driver", "Repeated disadvantage", "Compare waits and shortfalls by group", s07_disadvantage),
    Scenario("08", "Battery", "New battery", "Verify identity, conservative rating", s08_new_battery),
    Scenario("09", "Battery", "Overheating or fault", "Block issue, no override", s09_fault),
    Scenario("10", "Battery", "Conflicting sensors", "Hold suspect packs", s10_sensors),
    Scenario("11", "Battery", "Missing telemetry", "Treat as unverified", s11_telemetry),
    Scenario("12", "Battery", "Multiple packs", "Validate and reserve the set together", s12_multi),
    Scenario("13", "Battery", "Early depletion", "Assist driver, flag repeats", s13_depletion),
    Scenario("14", "Inventory", "No suitable pack", "Wait, alternative or assistance", s14_no_pack),
    Scenario("15", "Inventory", "All packs degraded", "Report shortage, list for maintenance", s15_degraded),
    Scenario("16", "Inventory", "Simultaneous requests", "Only one wins the reservation", s16_simultaneous),
    Scenario("17", "Inventory", "Internet outage", "Local control only if verifiable", s17_offline),
    Scenario("18", "Inventory", "Peak demand", "Forecast, match jointly, request transfers", s18_peak),
    Scenario("19", "Inventory", "Operator override", "Eligible only, fully logged", s19_override),
    Scenario("20", "Inventory", "Stale inventory", "Recheck ID and version, expire holds", s20_stale),
]


def run(sid: str) -> dict:
    sc = next(x for x in SCENARIOS if x.id == sid)
    c = Ctx()
    error = None
    try:
        sc.fn(c)
    except Exception as e:  # report, don't crash the UI
        error = f"{type(e).__name__}: {e}"
    finally:
        c.s.close()
    passed = error is None and bool(c.checks) and all(x["ok"] for x in c.checks)
    return {"id": sc.id, "group": sc.group, "title": sc.title, "expectation": sc.expectation,
            "passed": passed, "checks": c.checks, "operator_message": c.operator, "next_action": c.action, "error": error}


def catalog() -> list[dict]:
    return [{"id": x.id, "group": x.group, "title": x.title, "expectation": x.expectation} for x in SCENARIOS]
