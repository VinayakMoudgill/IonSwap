# IonSwap

**Right battery, right driver.** At every swap, IonSwap recommends a compatible pack that covers the driver's next trip, tells the operator why in one sentence, and gives a practical next step when no pack qualifies.

Built for Battery Smart HackSmart, Track 01. All data is synthetic.

![Swap console](docs/console.png)

## Screens

| No pack qualifies | Queue match |
|---|---|
| ![No pack qualifies](docs/no-pack.png) | ![Queue match](docs/queue.png) |

| Simulation | Acceptance tests |
|---|---|
| ![Simulation](docs/simulation.png) | ![Acceptance tests](docs/tests.png) |

## Run it

```bash
make setup   # Python venv + npm install
make api     # API on :8000 (SQLite, zero setup)
make web     # Console on :3000
make test    # 23 acceptance scenarios
```

Or everything in Docker with PostgreSQL:

```bash
docker compose up --build   # console :3000, API :8000, Postgres :5433
```

## Deploy

**API and database on Render:** New → Blueprint → pick this repo. `render.yaml` creates the API and a free Postgres database. Copy the API URL when it's live.

**Console on Vercel:** Add New → Project → pick this repo, set **Root Directory** to `frontend`, and add the environment variable `NEXT_PUBLIC_API` = your Render API URL. Deploy.

## What's on screen

| Page | What it shows |
|---|---|
| **Swap console** `1` | Queue → identify → energy estimate → recommended pack with expected vs required range, confidence and reason → reserve → scan → commit. The rack shows every pack's usable energy against the dashed **requirement line** for the selected trip. Battery history is one tap away. |
| **Queue match** `2` | OR-Tools joint allocation of the waiting queue against first come, fullest pack. Includes the two-driver example from the design notes. |
| **Simulation** `3` | SimPy replays one day of identical arrivals against three policies, with an injected fault, a concurrent race and a peak stockout. Reports completed trips per request, unmet demand, p95 wait and decision time, utilisation, wear, fairness, unsafe and duplicate allocations, and a labelled business case. |
| **Acceptance tests** `4` | All 20 exceptions from the design notes plus the worked example, boundary values and joint allocation, run live against a fresh copy of the station. |

## How a swap works

1. **Identify.** Asks for distance or load only when the usual pattern is missing or has changed.
2. **Estimate demand.** Distance from the declared plan, the usual trip (75th percentile) or the remaining shift. Wh/km from the driver's personal median, blended with a conservative vehicle average (+10%) when history is sparse. Adjusted for extra passengers, cargo, hills, traffic, heat, cold and rain. Margin from observed variability: 15–30%.
3. **Filter.** Excludes faults and overheating (hard blocks, no override), missing or stale telemetry, conflicting SoC sensors, uncommissioned packs, incompatible types and unavailable packs.
4. **Match.** Usable energy = nominal × SoH × SoC, or the BMS-reported usable energy without applying SoH twice. New packs are rated conservatively, and cold or high-resistance packs are derated. Among packs that cover the target, the ranking prefers the smallest surplus, then higher confidence, lower wear, and keeping top-capacity packs for long trips. Unrounded comparison: a pack exactly at the target qualifies.
5. **Reserve and issue.** Conditional `UPDATE … WHERE status='available' AND version=?`, so exactly one request wins. A 3-minute hold, idempotent request IDs, and a handover scan that must match ID, status, version and a fresh safety check.
6. **Learn.** At return, actual Wh/km is compared with the estimate. Shortfalls above 125% are held out of the model and investigated. Repeated shortfalls quarantine the pack.

The worked example comes out exactly as in the notes: *"Issue B102. It covers the planned 65 km plus the 13 km margin. Its estimated range is 82 km, leaving B101 available for a longer trip."*

## Architecture

```
frontend/   Next.js 15 operator console (React 19, Tailwind 4, lucide), WebSocket live updates
backend/
  app/engine/      pure decision engine, no database
    demand.py        step 02
    eligibility.py   step 03, energy model
    recommend.py     step 04, ranking and explanation
    fallback.py      wait / another station / two legs with a second swap (consent) / escalate
    matcher.py       OR-Tools CP-SAT queue matching with time budget and fallback
    simulation.py    SimPy replay of three policies
  app/services.py  reserve, handover, return, forecast on PostgreSQL / SQLite
  app/scenarios.py the 20 exceptions as runnable acceptance tests
  app/main.py      FastAPI + WebSocket + telemetry heartbeat
```

The engine is database-free, so the API, the tests and the simulator all run the same rules.

**Next steps:** replace vehicle averages with LightGBM on trip history, use SHAP for per-decision explanations, add Redis for multi-station caching, and forecast from real arrivals per station and hour.

## About the simulation numbers

The three policies are:

- **Charge only:** a random safe pack that reads as charged. The trip isn't estimated.
- **First eligible:** the first pack in rack order that covers the trip.
- **IonSwap:** joint CP-SAT matching of the queue.

Most of the gain comes from being demand-aware: partially charged packs can serve short trips, and long trips never get a pack that falls short. Joint matching adds a smaller gain on top, mostly at peak and in p95 wait. Results vary by seed, and the page lets you change it. These are proposed tests, not measured Battery Smart results.

## Credits

Interface designed following [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky ([@heydamir](https://x.com/heydamir)), CC BY 4.0.
