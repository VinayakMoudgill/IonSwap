"""Live simulation: replay identical arrivals against three allocation policies.

  random     - random eligible pack that reads as charged (SoC >= 95%), trip unknown.
               This is a swap that only checks the charge indicator: it can hand a
               100% SoC, 75% SoH pack to a long trip.
  first      - demand-aware greedy: first pack in rack order that covers the trip
  optimised  - demand-aware joint CP-SAT match of the whole waiting queue

All three pass the same safety filter.

Injected events (same for every policy): an active fault on a pack, a peak-hour
stockout, and two concurrent requests racing for the same pack. All numbers
are synthetic and labelled as such.
"""
from __future__ import annotations

import random as _random
import statistics
import time
from dataclasses import dataclass, field

import simpy

from .eligibility import exclusions, pack_energy
from .matcher import QueueRequest, solve
from .types import PackView, VehicleSpec

VEHICLE = VehicleSpec("L3", "E-rickshaw L3", "LFP-51V", 1, 40.0, 4, 250)
HOURLY = [6, 10, 15, 15, 11, 8, 7, 8, 10, 14, 16, 14, 9, 5]  # arrivals/h from 06:00
MAX_WAIT_MIN = 20
SERVICE_MIN = 2
CHARGER_KW = 1.1
KMPH = 13.0
MIN_ISSUE_SOC = 0.5


@dataclass
class Arrival:
    id: str
    t: float
    km: float
    wh: float
    actual_factor: float
    group: str
    concurrent: bool = False


def make_arrivals(seed: int, peak_scale: float) -> list[Arrival]:
    rng = _random.Random(seed)
    out: list[Arrival] = []
    i = 0
    for h, rate in enumerate(HOURLY):
        lam = rate * peak_scale if (2 <= h <= 4 or 9 <= h <= 11) else rate
        t = h * 60.0
        while True:
            t += rng.expovariate(lam / 60)
            if t >= (h + 1) * 60:
                break
            r = rng.random()
            if r < 0.45:
                km, g = rng.uniform(25, 45), "short"
            elif r < 0.80:
                km, g = rng.uniform(45, 62), "medium"
            else:
                km, g = rng.uniform(62, 78), "long"
            out.append(Arrival(f"R{i:03d}", t, km, rng.uniform(37, 43), rng.lognormvariate(0, 0.07), g))
            i += 1
    # Concurrent request: two long-trip drivers at the exact same instant.
    out.append(Arrival("RC1", 300.0, 74.0, 41.0, 1.0, "long", True))
    out.append(Arrival("RC2", 300.0, 74.0, 41.0, 1.0, "long", True))
    out.sort(key=lambda a: (a.t, a.id))
    return out


def make_packs(seed: int, n: int) -> list[dict]:
    rng = _random.Random(seed + 1)
    packs = []
    for i in range(n):
        soh = rng.choice([rng.uniform(0.72, 0.82), rng.uniform(0.82, 0.92), rng.uniform(0.92, 1.0)])
        packs.append({"id": f"P{i + 1:02d}", "nominal": 4.6 if i % 4 == 0 else 4.2, "soh": soh,
                      "soc": 1.0, "status": "available", "fault": None})
    return packs


def _view(p: dict) -> PackView:
    return PackView(p["id"], "LFP-51V", p["nominal"], p["soc"], p["soh"], p["status"], fault=p["fault"])


def run_policy(policy: str, arrivals: list[Arrival], seed: int, n_packs: int, chargers: int,
               inject: bool, margin: float) -> dict:
    env = simpy.Environment()
    rng = _random.Random(seed + 99)
    packs = make_packs(seed, n_packs)
    by_id = {p["id"]: p for p in packs}
    queue: list[tuple[Arrival, QueueRequest]] = []
    reserved: dict[str, str] = {}     # pack_id -> request id (conditional update)
    m = {"requests": 0, "served": 0, "covered": 0, "unmet": 0, "interrupted": 0,
         "waits": [], "decision_ms": [], "dod": [], "deep": 0, "unsafe": 0, "duplicate": 0,
         "conflicts_resolved": 0, "util": [], "events": [],
         "group": {g: {"n": 0, "unmet": 0, "waits": []} for g in ("short", "medium", "long")},
         "hourly_unmet": [0] * len(HOURLY), "hourly_served": [0] * len(HOURLY)}
    issued_ids: set[str] = set()

    def charger_loop():
        # Every 5 min the station's chargers top up the emptiest docked packs.
        # A docked pack can be issued from 50% if it covers the driver's need.
        while True:
            docked = [p for p in packs if p["status"] in ("available", "charging") and p["soc"] < 1.0]
            docked.sort(key=lambda p: p["soc"])
            for p in docked[:chargers]:
                p["soc"] = min(1.0, p["soc"] + CHARGER_KW * 5 / 60 / (p["nominal"] * p["soh"]))
            for p in packs:
                if p["status"] in ("available", "charging"):
                    p["status"] = "available" if p["soc"] >= MIN_ISSUE_SOC else "charging"
            yield env.timeout(5)

    def trip(a: Arrival, p: dict, target: float):
        energy = p["nominal"] * p["soh"] * p["soc"]
        actual = a.km * a.wh * a.actual_factor / 1000
        m["dod"].append(min(actual / energy, 1.0))
        if actual / energy > 0.9:
            m["deep"] += 1
        if actual > energy:
            m["interrupted"] += 1
            used = energy * 0.98
        else:
            m["covered"] += 1
            used = actual
        yield env.timeout(a.km / KMPH * 60)
        p["soc"] = max(1 - used / (p["nominal"] * p["soh"]), 0.02)
        issued_ids.discard(p["id"])
        p["status"] = "charging"

    def issue(a: Arrival, ids: list[str], target: float):
        for pid in ids:
            # Conditional update: only one request wins the reservation.
            if reserved.get(pid) not in (None, a.id) or by_id[pid]["status"] != "available":
                m["conflicts_resolved"] += 1
                return False
            if pid in issued_ids:
                m["duplicate"] += 1
                return False
        for pid in ids:
            reserved[pid] = a.id
            p = by_id[pid]
            if p["fault"]:
                m["unsafe"] += 1
            p["status"] = "issued"
            issued_ids.add(pid)
            reserved.pop(pid, None)
        wait = env.now - a.t + SERVICE_MIN
        m["served"] += 1
        m["waits"].append(wait)
        m["group"][a.group]["waits"].append(wait)
        m["hourly_served"][min(int(a.t // 60), len(HOURLY) - 1)] += 1
        env.process(trip(a, by_id[ids[0]], target))
        return True

    def arrive(a: Arrival):
        yield env.timeout(a.t)
        m["requests"] += 1
        m["group"][a.group]["n"] += 1
        target = a.km * a.wh * (1 + margin) / 1000
        queue.append((a, QueueRequest(a.id, a.id, VEHICLE, target, a.wh, 0.0, a.km * (1 + margin))))

    def dispatcher():
        while True:
            # Drop drivers who waited too long.
            for item in list(queue):
                a = item[0]
                if env.now - a.t > MAX_WAIT_MIN:
                    queue.remove(item)
                    m["unmet"] += 1
                    m["group"][a.group]["unmet"] += 1
                    m["hourly_unmet"][min(int(a.t // 60), len(HOURLY) - 1)] += 1
            if queue:
                views = [_view(p) for p in packs]
                t0 = time.perf_counter()
                if policy == "optimised":
                    reqs = []
                    for a, q in queue:
                        q.wait_min = env.now - a.t
                        reqs.append(q)
                    res = solve(reqs, views, time_budget_s=0.2)
                    plan = [(a, res["assignments"][a.id]["pack_ids"], q.target_kwh)
                            for a, q in queue if a.id in res["assignments"]]
                else:
                    used: set[str] = set()
                    plan = []
                    for a, q in queue:
                        safe = [v for v in views if v.id not in used and not exclusions(v, VEHICLE)]
                        if policy == "random":
                            # Charge-indicator only: any safe pack that reads as charged.
                            ok = [v for v in safe if v.soc >= 0.95]
                        else:
                            # Demand-aware, greedy: first pack in rack order that covers the trip.
                            ok = [v for v in safe if pack_energy(v).kwh >= q.target_kwh]
                        if ok:
                            pick = rng.choice(ok) if policy == "random" else ok[0]
                            used.add(pick.id)
                            plan.append((a, [pick.id], q.target_kwh))
                m["decision_ms"].append((time.perf_counter() - t0) * 1000)
                done = set()
                for a, ids, target in plan:
                    if issue(a, ids, target):
                        done.add(a.id)
                queue[:] = [it for it in queue if it[0].id not in done]
            m["util"].append(sum(1 for p in packs if p["status"] == "issued") / len(packs))
            yield env.timeout(1)

    def injector():
        if not inject:
            return
        yield env.timeout(180)
        by_id["P05"]["fault"] = "Cell imbalance"
        m["events"].append({"t": 180, "kind": "fault", "text": "P05 reports cell imbalance. Blocked"})
        yield env.timeout(600 - 180)
        moved = [p for p in packs if p["status"] == "available"][:6]
        for p in moved:
            p["status"] = "quarantined"
        m["events"].append({"t": 600, "kind": "stockout", "text": f"{len(moved)} packs pulled for transfer during the evening peak"})
        yield env.timeout(60)
        for p in moved:
            p["status"] = "charging"

    # Concurrent request race: both requests target the same best pack in the same instant.
    def race():
        if not inject:
            return
        yield env.timeout(300)
        avail = [p for p in packs if p["status"] == "available" and not p["fault"]]
        if avail:
            target = max(avail, key=lambda p: p["soh"])
            winner = None
            for rid in ("RACE-A", "RACE-B"):
                if reserved.get(target["id"]) is None and target["status"] == "available":
                    reserved[target["id"]] = rid
                    winner = rid
                else:
                    m["conflicts_resolved"] += 1
            reserved.pop(target["id"], None)
            m["events"].append({"t": 300, "kind": "concurrent",
                                "text": f"Two requests raced for {target['id']}. {winner} won, the other was recomputed"})

    for a in arrivals:
        env.process(arrive(a))
    env.process(dispatcher())
    env.process(charger_loop())
    env.process(injector())
    env.process(race())
    env.run(until=len(HOURLY) * 60 + MAX_WAIT_MIN + 1)

    def p95(xs):
        return sorted(xs)[int(0.95 * (len(xs) - 1))] if xs else 0.0

    groups = {}
    for g, d in m["group"].items():
        groups[g] = {"requests": d["n"], "unmet_rate": d["unmet"] / d["n"] if d["n"] else 0,
                     "wait_p95": p95(d["waits"]), "wait_avg": statistics.mean(d["waits"]) if d["waits"] else 0}
    rates = [v["unmet_rate"] for v in groups.values() if v["requests"]]
    return {
        "policy": policy,
        "requests": m["requests"],
        "served": m["served"],
        "covered": m["covered"],
        "completed_per_request": m["covered"] / m["requests"] if m["requests"] else 0,
        "unmet": m["unmet"],
        "interrupted": m["interrupted"],
        "wait_avg_min": statistics.mean(m["waits"]) if m["waits"] else 0,
        "wait_p95_min": p95(m["waits"]),
        "decision_p95_ms": p95(m["decision_ms"]),
        "utilisation": statistics.mean(m["util"]) if m["util"] else 0,
        "wear_avg_dod": statistics.mean(m["dod"]) if m["dod"] else 0,
        "deep_discharges": m["deep"],
        "unsafe_allocations": m["unsafe"],
        "duplicate_allocations": m["duplicate"],
        "conflicts_resolved": m["conflicts_resolved"],
        "groups": groups,
        "wait_disparity": (max(rates) - min(rates)) if rates else 0,
        "hourly_unmet": m["hourly_unmet"],
        "hourly_served": m["hourly_served"],
        "events": m["events"],
    }


@dataclass
class SimParams:
    seed: int = 7
    n_packs: int = 50
    chargers: int = 8
    peak_scale: float = 1.6
    margin: float = 0.20
    inject: bool = True
    cost_per_interruption: float = 450.0     # INR, assumption
    extra_ops_cost_per_day: float = 600.0    # INR, assumption
    policies: list[str] = field(default_factory=lambda: ["random", "first", "optimised"])


def run_simulation(p: SimParams) -> dict:
    arrivals = make_arrivals(p.seed, p.peak_scale)
    results = [run_policy(pol, arrivals, p.seed, p.n_packs, p.chargers, p.inject, p.margin) for pol in p.policies]
    by = {r["policy"]: r for r in results}
    business = None
    if "optimised" in by and "first" in by:
        base = by["first"]["unmet"] + by["first"]["interrupted"]
        opt = by["optimised"]["unmet"] + by["optimised"]["interrupted"]
        avoided = base - opt
        business = {
            "avoided_interruptions_per_day": avoided,
            "gross_saving_per_day": avoided * p.cost_per_interruption,
            "extra_ops_cost_per_day": p.extra_ops_cost_per_day,
            "net_saving_per_day": avoided * p.cost_per_interruption - p.extra_ops_cost_per_day,
            "label": "Simulated, one station, synthetic arrivals. Not measured Battery Smart results",
            "assumptions": {"cost_per_interruption": p.cost_per_interruption, "extra_ops_cost_per_day": p.extra_ops_cost_per_day},
        }
    return {"params": p.__dict__, "hours": len(HOURLY), "start_hour": 6, "arrivals": len(arrivals),
            "results": results, "business": business}
