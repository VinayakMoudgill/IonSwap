"""Joint allocation of the waiting queue with OR-Tools CP-SAT.

Hard: verified, compatible packs that cover demand; each pack used once;
multi-pack sets assigned together.
First priority: maximise covered requests (queue age breaks ties).
Secondary: minimise surplus (keeps scarce high-capacity packs), uncertainty.
If the time budget runs out we keep the best feasible result; if there is
none, we match the most constrained requests first.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from itertools import combinations

from ortools.sat.python import cp_model

from .eligibility import exclusions, pack_energy
from .types import PackView, VehicleSpec


@dataclass
class QueueRequest:
    id: str
    name: str
    vehicle: VehicleSpec
    target_kwh: float
    wh_per_km: float
    wait_min: float = 0.0
    required_km: float = 0.0


def _options(req: QueueRequest, packs: list[PackView], ambient_c: float) -> list[tuple[tuple[str, ...], float, float]]:
    ok = []
    for p in packs:
        if not exclusions(p, req.vehicle):
            e = pack_energy(p, ambient_c)
            ok.append((p.id, e.kwh, e.confidence))
    out = []
    for combo in combinations(ok, req.vehicle.packs_required):
        kwh = sum(c[1] for c in combo)
        if kwh >= req.target_kwh:
            out.append((tuple(c[0] for c in combo), kwh, min(c[2] for c in combo)))
    return out


def first_come(requests: list[QueueRequest], packs: list[PackView], ambient_c: float = 30.0) -> dict:
    """Baseline: serve in queue order, hand each driver the fullest pack that fits."""
    t0 = time.perf_counter()
    used: set[str] = set()
    assign = {}
    for r in sorted(requests, key=lambda r: -r.wait_min):
        opts = [o for o in _options(r, packs, ambient_c) if not used.intersection(o[0])]
        if opts:
            ids, kwh, _ = max(opts, key=lambda o: o[1])
            used.update(ids)
            assign[r.id] = {"pack_ids": list(ids), "energy_kwh": kwh, "range_km": kwh * 1000 / r.wh_per_km}
    return {"method": "first_come", "assignments": assign, "covered": len(assign),
            "solve_ms": (time.perf_counter() - t0) * 1000, "status": "heuristic"}


def solve(requests: list[QueueRequest], packs: list[PackView], *, ambient_c: float = 30.0, time_budget_s: float = 1.0) -> dict:
    t0 = time.perf_counter()
    model = cp_model.CpModel()
    x: dict[tuple[str, int], cp_model.IntVar] = {}
    opts_by_req: dict[str, list] = {}
    pack_vars: dict[str, list] = {}
    objective = []

    for r in requests:
        opts = _options(r, packs, ambient_c)
        opts_by_req[r.id] = opts
        for k, (ids, kwh, conf) in enumerate(opts):
            v = model.NewBoolVar(f"x_{r.id}_{k}")
            x[(r.id, k)] = v
            for pid in ids:
                pack_vars.setdefault(pid, []).append(v)
            surplus = int(min((kwh - r.target_kwh) / r.target_kwh, 1.0) * 400)
            uncertainty = int((1 - conf) * 300)
            age = int(min(r.wait_min, 60) * 50)
            objective.append(v * (1_000_000 + age - surplus - uncertainty))
        if opts:
            model.Add(sum(x[(r.id, k)] for k in range(len(opts))) <= 1)

    for vs in pack_vars.values():
        model.Add(sum(vs) <= 1)

    model.Maximize(sum(objective) if objective else 0)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_budget_s
    solver.parameters.num_workers = 4
    status = solver.Solve(model)

    assign = {}
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        by_id = {r.id: r for r in requests}
        for (rid, k), v in x.items():
            if solver.Value(v):
                ids, kwh, _ = opts_by_req[rid][k]
                assign[rid] = {"pack_ids": list(ids), "energy_kwh": kwh, "range_km": kwh * 1000 / by_id[rid].wh_per_km}
        status_name = "optimal" if status == cp_model.OPTIMAL else "feasible (time budget hit)"
    else:
        # Fallback: most constrained first.
        used: set[str] = set()
        for r in sorted(requests, key=lambda r: len(opts_by_req[r.id])):
            for ids, kwh, _ in sorted(opts_by_req[r.id], key=lambda o: o[1]):
                if not used.intersection(ids):
                    used.update(ids)
                    assign[r.id] = {"pack_ids": list(ids), "energy_kwh": kwh, "range_km": kwh * 1000 / r.wh_per_km}
                    break
        status_name = "fallback: most constrained first"

    return {"method": "optimised", "assignments": assign, "covered": len(assign),
            "solve_ms": (time.perf_counter() - t0) * 1000, "status": status_name,
            "options_count": {rid: len(o) for rid, o in opts_by_req.items()}}
