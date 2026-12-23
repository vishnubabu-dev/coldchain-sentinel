"""Persistence: SQLite locally, PostgreSQL (Supabase) via DATABASE_URL.

SQLAlchemy Core keeps one code path for both. No ORM magic: three
tables (devices, readings, alerts), explicit queries, alert dedup
against still-open alerts of the same type for the same device.
"""
from __future__ import annotations

import os
import time

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    select,
    update,
)

metadata = MetaData()

devices = Table(
    "devices",
    metadata,
    Column("device_id", String(64), primary_key=True),
    Column("name", String(128), nullable=False),
    Column("location", String(128), default=""),
    Column("created_at", Float, nullable=False),
    Column("last_seen_at", Float),
)

readings = Table(
    "readings",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("device_id", String(64), index=True, nullable=False),
    Column("ts", Float, index=True, nullable=False),
    Column("temperature_c", Float, nullable=False),
    Column("humidity_pct", Float, nullable=False),
    Column("door_open", Boolean, nullable=False),
)

alerts = Table(
    "alerts",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("device_id", String(64), index=True, nullable=False),
    Column("alert_type", String(64), nullable=False),
    Column("severity", String(16), nullable=False),
    Column("message", String(512), nullable=False),
    Column("score", Float, nullable=False),
    Column("status", String(16), nullable=False, default="raised"),  # raised|acknowledged|resolved
    Column("raised_at", Float, nullable=False),
    Column("last_seen_at", Float, nullable=False),
    Column("occurrences", Integer, nullable=False, default=1),
    Column("acknowledged_at", Float),
    Column("resolved_at", Float),
)


def normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


class Store:
    def __init__(self, database_url: str | None = None) -> None:
        url = normalize_database_url(
            database_url or os.environ.get("DATABASE_URL", "sqlite:///./coldchain.db")
        )
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        self.engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
        metadata.create_all(self.engine)

    # -- devices -----------------------------------------------------
    def upsert_device(self, device_id: str, name: str = "", location: str = "") -> dict:
        now = time.time()
        with self.engine.begin() as conn:
            row = conn.execute(
                select(devices).where(devices.c.device_id == device_id)
            ).mappings().first()
            if row is None:
                conn.execute(
                    devices.insert().values(
                        device_id=device_id,
                        name=name or device_id,
                        location=location,
                        created_at=now,
                        last_seen_at=now,
                    )
                )
            elif name or location:
                conn.execute(
                    update(devices)
                    .where(devices.c.device_id == device_id)
                    .values(name=name or row["name"], location=location or row["location"])
                )
            return dict(
                conn.execute(
                    select(devices).where(devices.c.device_id == device_id)
                ).mappings().one()
            )

    def list_devices(self) -> list[dict]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(devices).order_by(devices.c.device_id)).mappings()
            return [dict(r) for r in rows]

    # -- readings ----------------------------------------------------
    def add_reading(self, reading: dict) -> dict:
        with self.engine.begin() as conn:
            exists = conn.execute(
                select(devices.c.device_id).where(devices.c.device_id == reading["device_id"])
            ).first()
            if exists is None:
                conn.execute(
                    devices.insert().values(
                        device_id=reading["device_id"],
                        name=reading["device_id"],
                        location="",
                        created_at=time.time(),
                        last_seen_at=reading["ts"],
                    )
                )
            else:
                conn.execute(
                    update(devices)
                    .where(devices.c.device_id == reading["device_id"])
                    .values(last_seen_at=reading["ts"])
                )
            result = conn.execute(readings.insert().values(**reading))
            return {**reading, "id": result.inserted_primary_key[0]}

    def list_readings(self, device_id: str | None = None, limit: int = 200) -> list[dict]:
        stmt = select(readings).order_by(readings.c.ts.desc()).limit(min(limit, 5000))
        if device_id:
            stmt = stmt.where(readings.c.device_id == device_id)
        with self.engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(stmt).mappings()]
        return list(reversed(rows))  # chronological for charting

    # -- alerts ------------------------------------------------------
    def raise_alert(self, candidate: dict) -> tuple[dict, bool]:
        """Insert, or bump occurrences if an open alert of same type exists.

        Returns (alert, created). This is the dedup layer: a fridge at
        12C for an hour is one alert with occurrences, not 60 alerts.
        """
        with self.engine.begin() as conn:
            open_row = conn.execute(
                select(alerts)
                .where(
                    alerts.c.device_id == candidate["device_id"],
                    alerts.c.alert_type == candidate["alert_type"],
                    alerts.c.status.in_(["raised", "acknowledged"]),
                )
                .order_by(alerts.c.id.desc())
            ).mappings().first()
            if open_row is not None:
                conn.execute(
                    update(alerts)
                    .where(alerts.c.id == open_row["id"])
                    .values(
                        last_seen_at=candidate["ts"],
                        occurrences=open_row["occurrences"] + 1,
                        score=candidate["score"],
                        message=candidate["message"],
                    )
                )
                row = conn.execute(
                    select(alerts).where(alerts.c.id == open_row["id"])
                ).mappings().one()
                return dict(row), False
            result = conn.execute(
                alerts.insert().values(
                    device_id=candidate["device_id"],
                    alert_type=candidate["alert_type"],
                    severity=candidate["severity"],
                    message=candidate["message"],
                    score=candidate["score"],
                    status="raised",
                    raised_at=candidate["ts"],
                    last_seen_at=candidate["ts"],
                    occurrences=1,
                )
            )
            row = conn.execute(
                select(alerts).where(alerts.c.id == result.inserted_primary_key[0])
            ).mappings().one()
            return dict(row), True

    def list_alerts(self, status: str | None = None, limit: int = 100) -> list[dict]:
        stmt = select(alerts).order_by(alerts.c.id.desc()).limit(min(limit, 1000))
        if status:
            stmt = stmt.where(alerts.c.status == status)
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(stmt).mappings()]

    def transition_alert(self, alert_id: int, status: str) -> dict | None:
        values: dict = {"status": status}
        if status == "acknowledged":
            values["acknowledged_at"] = time.time()
        elif status == "resolved":
            values["resolved_at"] = time.time()
        with self.engine.begin() as conn:
            result = conn.execute(
                update(alerts).where(alerts.c.id == alert_id).values(**values)
            )
            if result.rowcount == 0:
                return None
            row = conn.execute(
                select(alerts).where(alerts.c.id == alert_id)
            ).mappings().one()
            return dict(row)
