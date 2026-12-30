"""IonSwap API."""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, inspect, select

from . import scenarios, services as svc
from .db import Base, Battery, SessionLocal, Station, engine
from .engine.simulation import SimParams, run_simulation
from .seed import reset_and_seed

TICK_S = 5


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def broadcast(self, msg: dict) -> None:
        dead = []
        for ws in self.clients:
            try:
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


hub = Hub()


async def ticker() -> None:
    last = time.monotonic()
    while True:
        await asyncio.sleep(TICK_S)
        t = time.monotonic()
        minutes = (t - last) / 60
        last = t
        with SessionLocal() as s:
            svc.tick(s, minutes)
            s.commit()
        await hub.broadcast({"type": "tick"})


@asynccontextmanager
async def lifespan(app: FastAPI):
    needs_seed = not inspect(engine).has_table("stations")
    Base.metadata.create_all(engine)   # adds tables that are new since the database was made
    if not needs_seed:
        with SessionLocal() as s:
            needs_seed = s.scalar(select(func.count()).select_from(Station)) == 0
    if needs_seed:
        reset_and_seed()
    task = asyncio.create_task(ticker())
    yield
    task.cancel()


app = FastAPI(title="IonSwap", version="1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(svc.SwapError)
async def swap_error(_, e: svc.SwapError):
    return JSONResponse(status_code=e.status, content={"code": e.code, "message": e.message, **e.extra})


async def changed(kind: str) -> None:
    await hub.broadcast({"type": "changed", "kind": kind})


# ------------------------------------------------------------------ models

class RecommendBody(BaseModel):
    driver_id: str
    declared_km: float | None = None
    declared_reason: str | None = None
    extra_passengers: int = 0
    extra_cargo_kg: float = 0
    hilly: bool = False
    traffic: str = "normal"
    ambient_c: float = 30
    rain: bool = False
    shift_hours_left: float | None = None
    override_wh_per_km: float | None = None
    override_margin: float | None = None
    resume: bool = False


class ReserveBody(BaseModel):
    request_id: str
    driver_id: str
    battery_ids: list[str]
    target_kwh: float
    operator_id: str = "OP-17"
    estimate: dict = {}
    override: dict | None = None


class FallbackBody(BaseModel):
    request_id: str
    driver_id: str
    kind: str
    pack_id: str | None = None
    station_id: str | None = None
    next_pack_id: str | None = None
    consent: bool = False
    context: dict = {}
    operator_id: str = "OP-17"


class HandoverBody(BaseModel):
    reservation_id: str
    scanned_ids: list[str]


class ReleaseBody(BaseModel):
    reservation_id: str
    reason: str = "Released by operator"


class ReturnBody(BaseModel):
    battery_id: str
    driver_id: str
    km: float
    kwh_used: float
    depleted_early: bool = False


class OnlineBody(BaseModel):
    online: bool
    local_authority: bool = True


class SimBody(BaseModel):
    seed: int = 7
    n_packs: int = Field(50, ge=5, le=300)
    chargers: int = Field(8, ge=1, le=100)
    peak_scale: float = Field(1.6, ge=0.1, le=5)
    margin: float = Field(0.20, ge=0, le=1)
    inject: bool = True
    cost_per_interruption: float = Field(450, ge=0)
    extra_ops_cost_per_day: float = 600


# ------------------------------------------------------------------ routes

@app.get("/api/health")
def health():
    return {"ok": True, "db": engine.dialect.name}


@app.get("/api/state")
def get_state():
    with SessionLocal() as s:
        out = svc.state(s)
        s.commit()
        return out


@app.get("/api/batteries/{bid}")
def battery(bid: str):
    with SessionLocal() as s:
        b = s.get(Battery, bid)
        if not b:
            raise svc.SwapError(404, "unknown_pack", "Pack not found")
        out = svc.battery_public(b)
        out["history"] = b.history
        out["repairs"] = b.repairs
        return out


@app.post("/api/recommend")
async def recommend(body: RecommendBody):
    t0 = time.perf_counter()
    with SessionLocal() as s:
        out = svc.run_recommendation(s, body.driver_id, body.model_dump(exclude={"driver_id"}))
    out["decision_ms"] = (time.perf_counter() - t0) * 1000
    return out


@app.post("/api/reserve")
async def reserve(body: ReserveBody):
    with SessionLocal() as s:
        out = svc.reserve(s, body.model_dump())
    await changed("reserved")
    return out


@app.post("/api/fallback")
async def fallback(body: FallbackBody):
    with SessionLocal() as s:
        out = svc.choose_fallback(s, body.model_dump())
    await changed("fallback")
    return out


@app.post("/api/drivers/{did}/close")
async def close_request(did: str):
    with SessionLocal() as s:
        out = svc.close_request(s, did)
    await changed("closed")
    return out


@app.post("/api/handover")
async def handover(body: HandoverBody):
    with SessionLocal() as s:
        out = svc.handover(s, body.reservation_id, body.scanned_ids)
    await changed("issued")
    return out


@app.post("/api/journeys/{jid}/rebook")
async def journey_rebook(jid: str):
    with SessionLocal() as s:
        out = svc.journey_rebook(s, jid)
    await changed("journey")
    return out


@app.post("/api/journeys/{jid}/complete")
async def journey_complete(jid: str):
    with SessionLocal() as s:
        out = svc.journey_complete(s, jid)
    await changed("journey")
    return out


@app.post("/api/release")
async def release(body: ReleaseBody):
    with SessionLocal() as s:
        out = svc.release(s, body.reservation_id, body.reason)
    await changed("released")
    return out


@app.post("/api/return")
async def battery_return(body: ReturnBody):
    with SessionLocal() as s:
        out = svc.record_return(s, body.model_dump())
    await changed("returned")
    return out


@app.post("/api/queue/match")
def queue_match():
    with SessionLocal() as s:
        return svc.match_queue(s)


@app.get("/api/forecast")
def get_forecast(start_hour: int | None = None):
    with SessionLocal() as s:
        return svc.forecast(s, start_hour)


@app.post("/api/station/online")
async def online(body: OnlineBody):
    with SessionLocal() as s:
        out = svc.set_online(s, body.online, body.local_authority)
    await changed("connectivity")
    return out


@app.post("/api/simulate")
def simulate(body: SimBody):
    return run_simulation(SimParams(**body.model_dump()))


@app.get("/api/scenarios")
def scenario_catalog():
    return scenarios.catalog()


@app.post("/api/scenarios/{sid}/run")
def scenario_run(sid: str):
    return scenarios.run(sid)


@app.post("/api/reset")
async def reset():
    reset_and_seed()
    await changed("reset")
    return {"ok": True}


@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    hub.clients.add(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.clients.discard(websocket)
