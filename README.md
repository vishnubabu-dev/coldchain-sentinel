# coldchain-sentinel

AIoT spoilage prevention for hostel/mess cold storage. Edge sensors stream
temperature/humidity/door telemetry; an explainable EWMA + rolling z-score
detector flags compressor failure, door-left-open, sensor drift and stuck
sensors **before** food crosses the safety limit — with a live dashboard and
an alert lifecycle (raised → acknowledged → resolved).

Built by Vishnu Babu (SRM KTR, CSE '29). Free-tier deployable end to end:
Render (API) + Supabase (Postgres) + Vercel (dashboard), or one Render
service serving everything.

## Measured results (injected synthetic fault scenarios, seeded)

<!-- METRICS:START -->
- Precision **1.0**, recall **0.95** over 20 seeded fault-injection runs
- Mean detection latency **29.1 min** (median 14, max 89)
- False alerts **0.0/day** on 7 healthy simulated days
- Edge filtering saves **55.8%** bandwidth (6232/14100 readings sent)
<!-- METRICS:END -->

Full protocol + per-fault breakdown: [docs/BENCHMARKS.md](docs/BENCHMARKS.md).
Architecture tradeoffs: [docs/INTERVIEW_DEFENSE.md](docs/INTERVIEW_DEFENSE.md).

## Architecture

```mermaid
flowchart LR
    subgraph Edge["Edge (simulator/ today, ESP32 later)"]
        S[Sensor simulator<br/>temp · humidity · door] --> F[Edge filter<br/>deadband + heartbeat]
    end
    F -->|change-only JSON| API[FastAPI ingestion<br/>api/]
    API --> D[Detector<br/>EWMA + rolling z-score]
    D -->|alert candidates| DB[(SQLite local /<br/>Supabase Postgres)]
    API --> DB
    API -->|WebSocket /ws/live| UI[Dashboard<br/>vanilla JS + canvas]
    API -->|REST polling fallback| UI
    UI -->|ack / resolve / inject fault| API
```

Modules: `simulator/` (sensors + edge filter), `detector/` (anomaly logic),
`api/` (FastAPI + SQLAlchemy store), `dashboard/` (no-build frontend),
`tests/`, `scripts/` (demo + evaluation).

## Quick start (demo, one command)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python scripts/demo.py        # http://127.0.0.1:8000
```

Dashboard shows live simulated telemetry. Click **Compressor failure** and
watch the temperature ramp, the warning alert, then the critical alert;
acknowledge/resolve it from the alert list.

## Run for real devices

```bash
pip install -r requirements.txt
DATABASE_URL=postgresql://... INGEST_API_KEY=<secret> \
  uvicorn api.main:app --host 0.0.0.0 --port 8000
```

Devices `POST /ingest` with header `X-API-Key: <secret>`.

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | Liveness + demo-mode flag |
| POST | `/devices` | Register/update device (`device_id`, `name`, `location`) |
| GET | `/devices` | Device registry with last-seen |
| POST | `/ingest` | Single reading → stored + detector run + alerts |
| POST | `/ingest/batch` | Batch readings (edge reconnect flush) |
| GET | `/readings?device_id=&limit=` | Chronological readings for charting |
| GET | `/alerts?status=&limit=` | Alerts (`raised`/`acknowledged`/`resolved`) |
| POST | `/alerts/{id}/ack` | Acknowledge alert |
| POST | `/alerts/{id}/resolve` | Resolve alert |
| POST | `/demo/inject-fault` | Demo only: `{fault_type, duration_ticks}` |
| WS | `/ws/live` | Live `reading` / `alert` / `alert_updated` events |
| GET | `/` | Dashboard |

Reading payload: `{"device_id", "ts" (epoch s, optional), "temperature_c",
"humidity_pct", "door_open"}` — range-validated, 422 on bad input.

## Detection logic (explainable, no black box)

Per device, after a 20-sample warmup, scored against history *before* the
new sample is absorbed: hard limit ≥ 8 °C → critical; ≥ 6 °C with z ≥ 3 or
EWMA deviation ≥ 1.5 °C → warning; humidity ≥ 80% with z ≥ 3; sustained
≥ 1.2 °C above a slow (hours-scale) EWMA baseline → sensor drift; edge-flagged
identical raw temperature for 15+ samples → stuck sensor; door open 10+
samples → warning.
Per-type 30-sample cooldown + open-alert dedup (occurrences counter) keep a
one-hour fault to one alert. EWMA baseline freezes during critical temps so
the detector never learns "12 °C is normal".

## Environment variables

See [.env.example](.env.example): `DATABASE_URL` (unset = local SQLite),
`INGEST_API_KEY`, `DEMO_MODE`, `DEMO_TICK_S`, `PORT`, `CORS_ORIGINS`.
Never commit real values; `.env` is gitignored.

## Deployment (all free tiers)

1. **Supabase**: create project → copy Postgres connection string.
2. **Render**: New Web Service from this repo (`render.yaml` blueprint) →
   set `DATABASE_URL` to the Supabase string. API + dashboard served from
   one service; `/health` is the health check. Free tier sleeps when idle —
   first request after idle is slow; the dashboard's polling fallback
   handles the wake-up.
3. **Vercel (optional split)**: import repo (`vercel.json` serves
   `dashboard/`), set `window.COLDCHAIN_API_BASE` in `dashboard/config.js`
   to the Render URL, and set `CORS_ORIGINS` on Render to the Vercel origin.

## Tests & evaluation

```bash
python -m pytest -q          # detector, edge filter, simulator, API, WS
python scripts/evaluate.py   # seeded fault injection -> docs/BENCHMARKS.md
```

## Tradeoffs

- **EWMA/z-score vs ML model**: a fridge's healthy band is tight and known;
  statistics give explainable alerts ("z=6.2, EWMA deviation 2.1 °C") with
  zero training data. An ML model (Isolation Forest / LSTM) earns its place
  only with months of real multi-device telemetry — roadmap, not v1.
- **Edge vs cloud**: deadband filtering at the edge cuts bandwidth (measured
  above) and keeps door events instant; detection stays server-side so
  thresholds update without reflashing devices. Cost: detector sees fewer
  samples, so warmup/cooldown are tuned in transmitted samples.
- **SQLite → Postgres, one code path**: SQLAlchemy Core, `DATABASE_URL`
  switch. No ORM, explicit tables/queries — portable and interview-defensible.
- **Vanilla dashboard**: no build step, no CDN; canvas chart by hand. Less
  pretty than React, but zero dependency rot and deployable anywhere static.

## Roadmap to real hardware

1. ESP32 + DS18B20 (temp) + DHT22 (humidity) + reed switch (door);
   firmware posts the same JSON to `/ingest` — simulator is the contract.
2. MQTT (HiveMQ free tier) when device count makes HTTP polling wasteful;
   API becomes an MQTT subscriber, detector unchanged.
3. Telegram/WhatsApp alert push on `raised` critical alerts.
4. Per-device threshold profiles (fridge vs freezer vs cold room).
5. Train Isolation Forest on accumulated real telemetry; A/B against EWMA
   using this repo's evaluation harness.

## License

MIT — see [LICENSE](LICENSE).
