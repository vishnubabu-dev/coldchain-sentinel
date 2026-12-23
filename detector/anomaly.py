"""EWMA + rolling z-score anomaly detector (NumPy, explainable).

Why not an ML model: a fridge has a tight, well-understood operating
band; EWMA tracks slow drift (diurnal/compressor cycles) while the
rolling z-score catches fast ramps. Every alert carries the exact
numbers that triggered it, which matters when a warden asks "why did
it alarm at 3 AM?". See docs/INTERVIEW_DEFENSE.md.

Rules, evaluated per reading after a warmup window:
- temperature >= hard_limit_c            -> critical (food-safety limit)
- temperature >= warn_limit_c and z >= z_threshold -> warning
- EWMA deviation >= ewma_deviation_c and temp >= warn_limit_c -> warning
- humidity >= humidity_limit_pct and z_h >= z_threshold -> warning
- identical temperature for stuck_window samples -> warning (dead sensor)
- door open continuously for door_open_window samples -> warning

Per-type cooldown suppresses duplicate alerts; the API layer also
dedupes against still-open alerts.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

import numpy as np

from simulator.sensors import Reading


@dataclass
class DetectorConfig:
    warmup_samples: int = 20
    window: int = 60
    ewma_alpha: float = 0.08
    z_threshold: float = 3.0
    warn_limit_c: float = 6.0
    hard_limit_c: float = 8.0
    ewma_deviation_c: float = 1.5
    humidity_limit_pct: float = 80.0
    stuck_window: int = 15
    door_open_window: int = 10
    slow_ewma_alpha: float = 0.01
    drift_deviation_c: float = 1.2
    drift_min_temp_c: float = 5.0
    drift_streak_samples: int = 10
    cooldown_samples: int = 30


@dataclass
class AlertCandidate:
    device_id: str
    alert_type: str
    severity: str  # "warning" | "critical"
    message: str
    score: float
    ts: float


@dataclass
class _DeviceState:
    temps: deque = field(default_factory=lambda: deque(maxlen=60))
    humidities: deque = field(default_factory=lambda: deque(maxlen=60))
    ewma_temp: float | None = None
    slow_ewma_temp: float | None = None
    drift_streak: int = 0
    samples: int = 0
    door_open_streak: int = 0
    last_alert_sample: dict = field(default_factory=dict)


class AnomalyDetector:
    """Stateful per-device detector. One instance serves all devices."""

    def __init__(self, config: DetectorConfig | None = None) -> None:
        self.config = config or DetectorConfig()
        self._states: dict[str, _DeviceState] = {}

    def _state(self, device_id: str) -> _DeviceState:
        if device_id not in self._states:
            st = _DeviceState()
            st.temps = deque(maxlen=self.config.window)
            st.humidities = deque(maxlen=self.config.window)
            self._states[device_id] = st
        return self._states[device_id]

    @staticmethod
    def _zscore(history: deque, value: float) -> float:
        arr = np.fromiter(history, dtype=float)
        std = float(arr.std())
        if std < 1e-9:
            return 0.0
        return float((value - arr.mean()) / std)

    def _cooldown_ok(self, st: _DeviceState, alert_type: str) -> bool:
        last = st.last_alert_sample.get(alert_type, -10**9)
        return st.samples - last >= self.config.cooldown_samples

    def observe(self, reading: Reading) -> list[AlertCandidate]:
        cfg = self.config
        st = self._state(reading.device_id)
        st.samples += 1
        alerts: list[AlertCandidate] = []

        temp = reading.temperature_c
        # Score against history BEFORE absorbing the new sample, so a
        # ramp is judged against the healthy baseline.
        z_temp = self._zscore(st.temps, temp) if len(st.temps) >= 5 else 0.0
        z_hum = (
            self._zscore(st.humidities, reading.humidity_pct)
            if len(st.humidities) >= 5
            else 0.0
        )
        ewma_dev = abs(temp - st.ewma_temp) if st.ewma_temp is not None else 0.0
        warmed = st.samples > cfg.warmup_samples

        def emit(alert_type: str, severity: str, message: str, score: float) -> None:
            if self._cooldown_ok(st, alert_type):
                st.last_alert_sample[alert_type] = st.samples
                alerts.append(
                    AlertCandidate(
                        device_id=reading.device_id,
                        alert_type=alert_type,
                        severity=severity,
                        message=message,
                        score=round(float(score), 3),
                        ts=reading.ts,
                    )
                )

        if temp >= cfg.hard_limit_c:
            emit(
                "temperature_critical",
                "critical",
                f"Temperature {temp:.1f}C >= food-safety limit {cfg.hard_limit_c:.1f}C",
                z_temp,
            )
        elif warmed and temp >= cfg.warn_limit_c and (
            z_temp >= cfg.z_threshold or ewma_dev >= cfg.ewma_deviation_c
        ):
            emit(
                "temperature_high",
                "warning",
                f"Temperature {temp:.1f}C rising abnormally "
                f"(z={z_temp:.1f}, EWMA deviation {ewma_dev:.1f}C)",
                max(z_temp, ewma_dev),
            )

        if warmed and reading.humidity_pct >= cfg.humidity_limit_pct and z_hum >= cfg.z_threshold:
            emit(
                "humidity_high",
                "warning",
                f"Humidity {reading.humidity_pct:.0f}% abnormally high (z={z_hum:.1f})",
                z_hum,
            )

        # Sensor drift: sustained deviation from a slow (hours-scale)
        # baseline. Fast EWMA follows drift and hides it; slow EWMA
        # exposes it. Door-open excluded (legitimate warm spikes).
        if warmed and st.slow_ewma_temp is not None:
            if (
                temp - st.slow_ewma_temp >= cfg.drift_deviation_c
                and temp >= cfg.drift_min_temp_c
                and not reading.door_open
            ):
                st.drift_streak += 1
                if st.drift_streak >= cfg.drift_streak_samples:
                    emit(
                        "sensor_drift",
                        "warning",
                        f"Temperature {temp:.1f}C sustained "
                        f"{temp - st.slow_ewma_temp:.1f}C above slow baseline "
                        f"{st.slow_ewma_temp:.1f}C (drift or slow warming)",
                        temp - st.slow_ewma_temp,
                    )
            else:
                st.drift_streak = 0

        # Stuck sensor: edge flag (raw-sample streak) or identical window.
        if reading.stuck_suspected:
            emit(
                "sensor_stuck",
                "warning",
                f"Edge reports temperature stuck at {temp:.2f}C "
                f"for 15+ raw samples",
                float(cfg.stuck_window),
            )
        if len(st.temps) >= cfg.stuck_window - 1:
            recent = list(st.temps)[-(cfg.stuck_window - 1):] + [temp]
            if len(set(recent)) == 1:
                emit(
                    "sensor_stuck",
                    "warning",
                    f"Temperature stuck at {temp:.2f}C for {cfg.stuck_window} samples",
                    float(cfg.stuck_window),
                )

        st.door_open_streak = st.door_open_streak + 1 if reading.door_open else 0
        if st.door_open_streak >= cfg.door_open_window:
            emit(
                "door_left_open",
                "warning",
                f"Door open for {st.door_open_streak} consecutive samples",
                float(st.door_open_streak),
            )

        # Absorb sample into baseline. Freeze EWMA during critical temps
        # so a long fault does not teach the detector that 12C is normal.
        st.temps.append(temp)
        st.humidities.append(reading.humidity_pct)
        if st.ewma_temp is None:
            st.ewma_temp = temp
            st.slow_ewma_temp = temp
        elif temp < cfg.hard_limit_c:
            st.ewma_temp = cfg.ewma_alpha * temp + (1 - cfg.ewma_alpha) * st.ewma_temp
            st.slow_ewma_temp = (
                cfg.slow_ewma_alpha * temp
                + (1 - cfg.slow_ewma_alpha) * (st.slow_ewma_temp or temp)
            )

        return alerts
