"""FastAPI app: ingestion, REST, WebSocket live feed, dashboard, demo mode.

Run:  uvicorn api.main:app --reload
Demo: DEMO_MODE=1 uvicorn api.main:app   (simulator feeds dashboard live)
"""
from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from api.store import Store
from detector.anomaly import AnomalyDetector
from simulator.edge_filter import EdgeFilter
from simulator.sensors import FaultType, Reading, SensorSimulator

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_DIR = ROOT / "dashboard"


class ReadingIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    ts: float | None = None
    temperature_c: float = Field(ge=-40, le=60)
    humidity_pct: float = Field(ge=0, le=100)
    door_open: bool = False
    stuck_suspected: bool = False


class DeviceIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=64)
    name: str = ""
    location: str = ""


class FaultIn(BaseModel):
    fault_type: FaultType
    duration_ticks: int = Field(default=90, ge=1, le=100_000)


def create_app(database_url: str | None = None, demo_mode: bool | None = None) -> FastAPI:
    store = Store(database_url)
    detector = AnomalyDetector()
    subscribers: set[asyncio.Queue] = set()
    demo = {
        "enabled": demo_mode if demo_mode is not None else os.environ.get("DEMO_MODE") == "1",
        "simulator": SensorSimulator(device_id="demo-fridge-01", seed=7, interval_s=60.0),
        "filter": EdgeFilter(),
        "task": None,
        # Credit-saver: pause simulation when nobody is watching so the host
        # (Railway free tier) can sleep the container instead of burning
        # monthly credits 24/7. Resumes instantly on WS connect / REST poll.
        "last_client_seen": 0.0,
        "paused": True,
    }

    def note_client() -> None:
        demo["last_client_seen"] = time.time()

    async def broadcast(event: dict) -> None:
        for queue in list(subscribers):
            queue.put_nowait(event)

    async def process(reading: Reading) -> dict:
        payload = reading.to_dict()
        payload.pop("stuck_suspected", None)  # detector signal, not a column
        saved = store.add_reading(payload)
        new_alerts = []
        for candidate in detector.observe(reading):
            alert, created = store.raise_alert(
                {
                    "device_id": candidate.device_id,
                    "alert_type": candidate.alert_type,
                    "severity": candidate.severity,
                    "message": candidate.message,
                    "score": candidate.score,
                    "ts": candidate.ts,
                }
            )
            if created:
                new_alerts.append(alert)
                await broadcast({"type": "alert", "alert": alert})
        await broadcast({"type": "reading", "reading": saved})
        return {"reading": saved, "alerts": new_alerts}

    async def demo_loop() -> None:
        store.upsert_device("demo-fridge-01", "Demo Mess Fridge", "Hostel Block A")
        while True:
            idle_pause_s = float(os.environ.get("DEMO_IDLE_PAUSE_S", "60"))
            watching = bool(subscribers) or (
                time.time() - demo["last_client_seen"] < idle_pause_s
            )
            demo["paused"] = not watching
            if not watching:
                await asyncio.sleep(2.0)
                continue
            reading = demo["simulator"].tick()
            # Demo clock = wall clock so the dashboard shows "now".
            reading.ts = time.time()
            sent = demo["filter"].offer(reading)
            if sent is not None:
                await process(sent)
            await asyncio.sleep(float(os.environ.get("DEMO_TICK_S", "1.0")))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if demo["enabled"]:
            demo["task"] = asyncio.create_task(demo_loop())
        yield
        if demo["task"] is not None:
            demo["task"].cancel()

    app = FastAPI(title="coldchain-sentinel", version="1.0.0", lifespan=lifespan)
    app.state.store = store
    app.state.demo = demo
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def check_ingest_key(x_api_key: str | None) -> None:
        expected = os.environ.get("INGEST_API_KEY")
        if expected and x_api_key != expected:
            raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "demo_mode": demo["enabled"], "demo_paused": demo["paused"], "clients": len(subscribers), "time": time.time()}

    @app.post("/devices", status_code=201)
    async def register_device(payload: DeviceIn) -> dict:
        return store.upsert_device(payload.device_id, payload.name, payload.location)

    @app.get("/devices")
    async def list_devices() -> list[dict]:
        return store.list_devices()

    @app.post("/ingest", status_code=201)
    async def ingest(payload: ReadingIn, x_api_key: str | None = Header(default=None)) -> dict:
        check_ingest_key(x_api_key)
        reading = Reading(
            device_id=payload.device_id,
            ts=payload.ts if payload.ts is not None else time.time(),
            temperature_c=payload.temperature_c,
            humidity_pct=payload.humidity_pct,
            door_open=payload.door_open,
            stuck_suspected=payload.stuck_suspected,
        )
        return await process(reading)

    @app.post("/ingest/batch", status_code=201)
    async def ingest_batch(
        payload: list[ReadingIn], x_api_key: str | None = Header(default=None)
    ) -> dict:
        check_ingest_key(x_api_key)
        alerts: list[dict] = []
        for item in payload:
            result = await process(
                Reading(
                    device_id=item.device_id,
                    ts=item.ts if item.ts is not None else time.time(),
                    temperature_c=item.temperature_c,
                    humidity_pct=item.humidity_pct,
                    door_open=item.door_open,
                    stuck_suspected=item.stuck_suspected,
                )
            )
            alerts.extend(result["alerts"])
        return {"ingested": len(payload), "alerts": alerts}

    @app.get("/readings")
    async def list_readings(device_id: str | None = None, limit: int = 200) -> list[dict]:
        note_client()
        return store.list_readings(device_id=device_id, limit=limit)

    @app.get("/alerts")
    async def list_alerts(status: str | None = None, limit: int = 100) -> list[dict]:
        note_client()
        return store.list_alerts(status=status, limit=limit)

    @app.post("/alerts/{alert_id}/ack")
    async def ack_alert(alert_id: int) -> dict:
        alert = store.transition_alert(alert_id, "acknowledged")
        if alert is None:
            raise HTTPException(status_code=404, detail="alert not found")
        await broadcast({"type": "alert_updated", "alert": alert})
        return alert

    @app.post("/alerts/{alert_id}/resolve")
    async def resolve_alert(alert_id: int) -> dict:
        alert = store.transition_alert(alert_id, "resolved")
        if alert is None:
            raise HTTPException(status_code=404, detail="alert not found")
        await broadcast({"type": "alert_updated", "alert": alert})
        return alert

    @app.post("/demo/inject-fault")
    async def inject_fault(payload: FaultIn) -> dict:
        if not demo["enabled"]:
            raise HTTPException(
                status_code=409, detail="demo mode off; start with DEMO_MODE=1"
            )
        demo["simulator"].inject_fault(payload.fault_type, payload.duration_ticks)
        return {
            "injected": payload.fault_type.value,
            "duration_ticks": payload.duration_ticks,
            "device_id": demo["simulator"].device_id,
        }

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        await websocket.accept()
        note_client()
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        subscribers.add(queue)
        try:
            await websocket.send_json({"type": "hello", "demo_mode": demo["enabled"]})
            while True:
                event = await queue.get()
                await websocket.send_json(event)
        except WebSocketDisconnect:
            pass
        finally:
            subscribers.discard(queue)

    # Dashboard last: API routes above win; static mount serves /, assets.
    # Relative asset paths keep the same files deployable standalone on Vercel.
    if DASHBOARD_DIR.exists():
        app.mount("/", StaticFiles(directory=DASHBOARD_DIR, html=True), name="dashboard")

    return app


app = create_app()
