import pytest
from fastapi.testclient import TestClient

from api.main import create_app


@pytest.fixture()
def client(tmp_path):
    app = create_app(database_url=f"sqlite:///{tmp_path}/test.db", demo_mode=False)
    with TestClient(app) as c:
        yield c


def ingest(client, temp, ts, device="fridge-01", door=False, humidity=55.0):
    return client.post(
        "/ingest",
        json={
            "device_id": device,
            "ts": ts,
            "temperature_c": temp,
            "humidity_pct": humidity,
            "door_open": door,
        },
    )


def test_health_and_dashboard(client):
    assert client.get("/health").json()["status"] == "ok"
    page = client.get("/")
    assert page.status_code == 200
    assert "coldchain-sentinel" in page.text


def test_device_registry(client):
    res = client.post(
        "/devices",
        json={"device_id": "fridge-01", "name": "Mess Fridge", "location": "Block A"},
    )
    assert res.status_code == 201
    devices = client.get("/devices").json()
    assert devices[0]["name"] == "Mess Fridge"


def test_ingest_to_alert_lifecycle(client):
    # Healthy baseline past detector warmup.
    for i in range(40):
        res = ingest(client, 3.5 + (0.1 if i % 2 else -0.1), ts=1000.0 + i * 60)
        assert res.status_code == 201
    assert client.get("/alerts").json() == []

    # Compressor failure ramp.
    alert_ids = []
    for i in range(90):  # long enough to pass detector cooldown -> dedup bumps
        res = ingest(client, min(3.5 + 0.25 * i, 12.0), ts=1000.0 + (40 + i) * 60)
        alert_ids.extend(a["id"] for a in res.json()["alerts"])
    assert alert_ids, "no alert raised during ramp"

    alerts = client.get("/alerts").json()
    assert alerts[0]["status"] == "raised"
    # Dedup: sustained fault bumps occurrences instead of spamming alerts.
    assert any(a["occurrences"] > 1 for a in alerts)

    alert_id = alerts[0]["id"]
    acked = client.post(f"/alerts/{alert_id}/ack").json()
    assert acked["status"] == "acknowledged"
    assert acked["acknowledged_at"] is not None
    resolved = client.post(f"/alerts/{alert_id}/resolve").json()
    assert resolved["status"] == "resolved"
    assert client.get("/alerts?status=resolved").json()[0]["id"] == alert_id
    assert client.post("/alerts/99999/ack").status_code == 404


def test_batch_ingest_and_readings(client):
    payload = [
        {"device_id": "fridge-02", "ts": 2000.0 + i * 60, "temperature_c": 3.4,
         "humidity_pct": 54.0, "door_open": False}
        for i in range(10)
    ]
    res = client.post("/ingest/batch", json=payload)
    assert res.status_code == 201
    assert res.json()["ingested"] == 10
    readings = client.get("/readings?device_id=fridge-02").json()
    assert len(readings) == 10
    assert readings[0]["ts"] < readings[-1]["ts"]  # chronological


def test_validation_rejects_bad_reading(client):
    res = client.post(
        "/ingest",
        json={"device_id": "x", "temperature_c": 999, "humidity_pct": 50},
    )
    assert res.status_code == 422


def test_websocket_live_feed(client):
    with client.websocket_connect("/ws/live") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        ingest(client, 3.6, ts=3000.0)
        event = ws.receive_json()
        assert event["type"] == "reading"
        assert event["reading"]["temperature_c"] == 3.6
