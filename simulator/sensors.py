"""Realistic cold-storage sensor simulator.

Models a hostel/mess refrigerator: diurnal ambient swing, compressor
cycling, door-open events, Gaussian sensor noise, and injectable faults
(compressor failure ramp, door left open, sensor drift, stuck sensor).
Deterministic for a given seed so tests and benchmarks are reproducible.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from enum import Enum

import numpy as np


class FaultType(str, Enum):
    COMPRESSOR_FAILURE = "compressor_failure"
    DOOR_LEFT_OPEN = "door_left_open"
    SENSOR_DRIFT = "sensor_drift"
    SENSOR_STUCK = "sensor_stuck"


@dataclass
class Reading:
    device_id: str
    ts: float  # epoch seconds (simulated clock)
    temperature_c: float
    humidity_pct: float
    door_open: bool
    # Set by the edge filter when raw temperature is bit-identical for
    # 15+ samples: the edge sees every sample, the cloud only sees
    # change-only transmissions, so stuck detection starts at the edge.
    stuck_suspected: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


class SensorSimulator:
    """One simulated fridge. Call tick() per sample interval."""

    def __init__(
        self,
        device_id: str = "fridge-01",
        seed: int = 42,
        interval_s: float = 60.0,
        start_ts: float = 1_700_000_000.0,
        base_temp_c: float = 3.5,
        base_humidity_pct: float = 55.0,
    ) -> None:
        self.device_id = device_id
        self.interval_s = interval_s
        self.ts = start_ts
        self.base_temp_c = base_temp_c
        self.base_humidity_pct = base_humidity_pct
        self.rng = np.random.default_rng(seed)
        self.tick_count = 0
        self._fault: FaultType | None = None
        self._fault_ticks_left = 0
        self._fault_age = 0
        self._stuck_value: float | None = None
        self._door_ticks_left = 0

    @property
    def active_fault(self) -> FaultType | None:
        return self._fault if self._fault_ticks_left > 0 else None

    def inject_fault(self, fault: FaultType, duration_ticks: int = 90) -> None:
        self._fault = fault
        self._fault_ticks_left = duration_ticks
        self._fault_age = 0
        self._stuck_value = None

    def clear_fault(self) -> None:
        self._fault = None
        self._fault_ticks_left = 0
        self._fault_age = 0
        self._stuck_value = None

    def tick(self) -> Reading:
        self.tick_count += 1
        self.ts += self.interval_s
        hour = (self.ts % 86_400) / 3_600.0

        # Diurnal ambient influence + compressor cycle (period ~40 min).
        diurnal = 0.35 * math.sin(2 * math.pi * (hour - 14) / 24)
        compressor = 0.25 * math.sin(2 * math.pi * self.tick_count / 40)
        temp = self.base_temp_c + diurnal + compressor
        humidity = self.base_humidity_pct + 4 * math.sin(2 * math.pi * (hour - 6) / 24)

        # Random brief door openings (~2% of ticks start one, lasts 1-3 ticks).
        if self._door_ticks_left == 0 and self.rng.random() < 0.02:
            self._door_ticks_left = int(self.rng.integers(1, 4))
        door_open = self._door_ticks_left > 0
        if door_open:
            self._door_ticks_left -= 1
            temp += 0.8
            humidity += 6.0

        # Fault effects.
        if self.active_fault is not None:
            self._fault_age += 1
            self._fault_ticks_left -= 1
            if self._fault is FaultType.COMPRESSOR_FAILURE:
                # Ramp ~0.18 C/tick, saturating near ambient.
                temp += min(0.18 * self._fault_age, 9.0)
                humidity += min(0.15 * self._fault_age, 12.0)
            elif self._fault is FaultType.DOOR_LEFT_OPEN:
                door_open = True
                temp += min(0.08 * self._fault_age, 5.0)
                humidity += min(0.25 * self._fault_age, 20.0)
            elif self._fault is FaultType.SENSOR_DRIFT:
                temp += 0.03 * self._fault_age
            elif self._fault is FaultType.SENSOR_STUCK:
                if self._stuck_value is None:
                    self._stuck_value = round(temp, 3)
            if self._fault_ticks_left == 0:
                self.clear_fault()

        temp += float(self.rng.normal(0, 0.12))
        humidity += float(self.rng.normal(0, 1.2))
        if self._stuck_value is not None and self.active_fault is FaultType.SENSOR_STUCK:
            temp = self._stuck_value

        return Reading(
            device_id=self.device_id,
            ts=self.ts,
            temperature_c=round(float(temp), 3),
            humidity_pct=round(float(min(max(humidity, 5.0), 99.0)), 2),
            door_open=bool(door_open),
        )
