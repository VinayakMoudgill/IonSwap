"""Database models. PostgreSQL in Docker, SQLite for zero-setup local runs."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./ionswap.db")
# Hosts like Render hand out postgres:// URLs; SQLAlchemy needs the psycopg driver named.
for prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(prefix):
        DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len(prefix):]
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def now() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class Base(DeclarativeBase):
    pass


class Station(Base):
    __tablename__ = "stations"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    area: Mapped[str] = mapped_column(String)
    x_km: Mapped[float] = mapped_column(Float)
    y_km: Mapped[float] = mapped_column(Float)
    is_open: Mapped[bool] = mapped_column(Boolean, default=True)
    queue_len: Mapped[int] = mapped_column(Integer, default=0)
    online: Mapped[bool] = mapped_column(Boolean, default=True)
    local_authority: Mapped[bool] = mapped_column(Boolean, default=True)


class VehicleModel(Base):
    __tablename__ = "vehicle_models"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    battery_type: Mapped[str] = mapped_column(String)
    packs_required: Mapped[int] = mapped_column(Integer, default=1)
    base_wh_per_km: Mapped[float] = mapped_column(Float)
    max_passengers: Mapped[int] = mapped_column(Integer)
    max_cargo_kg: Mapped[float] = mapped_column(Float)


class Battery(Base):
    __tablename__ = "batteries"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    station_id: Mapped[str | None] = mapped_column(ForeignKey("stations.id"), nullable=True)
    battery_type: Mapped[str] = mapped_column(String)
    nominal_kwh: Mapped[float] = mapped_column(Float)
    soc: Mapped[float] = mapped_column(Float)
    soc_secondary: Mapped[float | None] = mapped_column(Float, nullable=True)
    soh: Mapped[float] = mapped_column(Float)
    cycle_count: Mapped[int] = mapped_column(Integer)
    age_days: Mapped[int] = mapped_column(Integer)
    temp_c: Mapped[float] = mapped_column(Float)
    resistance_mohm: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String, index=True)
    fault: Mapped[str | None] = mapped_column(String, nullable=True)
    telemetry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    telemetry_live: Mapped[bool] = mapped_column(Boolean, default=True)
    commissioned: Mapped[bool] = mapped_column(Boolean, default=True)
    measured_history: Mapped[bool] = mapped_column(Boolean, default=True)
    usable_kwh_reported: Mapped[float | None] = mapped_column(Float, nullable=True)
    charge_rate: Mapped[float] = mapped_column(Float, default=0.0)  # SoC per minute while charging
    version: Mapped[int] = mapped_column(Integer, default=1)
    reserved_by: Mapped[str | None] = mapped_column(String, nullable=True)
    shortfall_count: Mapped[int] = mapped_column(Integer, default=0)
    slot: Mapped[int] = mapped_column(Integer, default=0)
    repairs: Mapped[list] = mapped_column(JSON, default=list)
    history: Mapped[list] = mapped_column(JSON, default=list)   # discharge events


class Driver(Base):
    __tablename__ = "drivers"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    vehicle_model_id: Mapped[str] = mapped_column(ForeignKey("vehicle_models.id"))
    vehicle_reg: Mapped[str] = mapped_column(String)
    zone: Mapped[str] = mapped_column(String)
    trips: Mapped[list] = mapped_column(JSON, default=list)  # [{km, wh_per_km, at}]
    inconsistency_count: Mapped[int] = mapped_column(Integer, default=0)
    incoming_kwh: Mapped[float] = mapped_column(Float, default=0.6)  # energy left in the pack being returned
    in_queue: Mapped[bool] = mapped_column(Boolean, default=False)
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scenario: Mapped[str | None] = mapped_column(String, nullable=True)   # demo hint
    preset: Mapped[dict] = mapped_column(JSON, default=dict)               # demo trip context


class Reservation(Base):
    __tablename__ = "reservations"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    request_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    driver_id: Mapped[str] = mapped_column(ForeignKey("drivers.id"))
    station_id: Mapped[str] = mapped_column(ForeignKey("stations.id"))
    battery_ids: Mapped[list] = mapped_column(JSON)
    versions: Mapped[dict] = mapped_column(JSON)       # battery id -> version at reserve time
    status: Mapped[str] = mapped_column(String)        # held | committed | released | expired
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    target_kwh: Mapped[float] = mapped_column(Float)
    estimate: Mapped[dict] = mapped_column(JSON)       # demand snapshot, for learning at return
    operator_id: Mapped[str] = mapped_column(String)
    override: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    offline_mode: Mapped[bool] = mapped_column(Boolean, default=False)


class Journey(Base):
    """One trip covered by two packs, with a swap at another station in between."""
    __tablename__ = "journeys"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    driver_id: Mapped[str] = mapped_column(ForeignKey("drivers.id"))
    station_id: Mapped[str] = mapped_column(ForeignKey("stations.id"))   # where the second swap happens
    status: Mapped[str] = mapped_column(String)          # planned | leg1 | leg2 | complete | cancelled
    first_id: Mapped[str] = mapped_column(String, index=True)    # reservation for the first pack
    second_id: Mapped[str] = mapped_column(String, index=True)   # reservation for the second pack
    leg1_km: Mapped[float] = mapped_column(Float)
    leg2_km: Mapped[float] = mapped_column(Float)
    leg2_kwh: Mapped[float] = mapped_column(Float)       # second leg including the margin
    wh_per_km: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    kind: Mapped[str] = mapped_column(String, index=True)
    station_id: Mapped[str | None] = mapped_column(String, nullable=True)
    driver_id: Mapped[str | None] = mapped_column(String, nullable=True)
    battery_id: Mapped[str | None] = mapped_column(String, nullable=True)
    operator_id: Mapped[str | None] = mapped_column(String, nullable=True)
    message: Mapped[str] = mapped_column(String)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
