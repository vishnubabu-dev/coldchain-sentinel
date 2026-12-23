"""Edge deadband / change-only reporting filter.

The edge device only transmits when a value moves beyond its deadband,
the door state changes, or a heartbeat is due. This is the bandwidth
saving measured in docs/BENCHMARKS.md.
"""
from __future__ import annotations

import json

from simulator.sensors import Reading


class EdgeFilter:
    def __init__(
        self,
        temp_deadband_c: float = 0.2,
        humidity_deadband_pct: float = 2.0,
        heartbeat_ticks: int = 30,
    ) -> None:
        self.temp_deadband_c = temp_deadband_c
        self.humidity_deadband_pct = humidity_deadband_pct
        self.heartbeat_ticks = heartbeat_ticks
        self._last_sent: Reading | None = None
        self._since_sent = 0
        self._last_raw_temp: float | None = None
        self._identical_streak = 0
        self._stuck_flagged = False
        self.raw_count = 0
        self.sent_count = 0
        self.raw_bytes = 0
        self.sent_bytes = 0

    @staticmethod
    def _size(reading: Reading) -> int:
        return len(json.dumps(reading.to_dict(), separators=(",", ":")).encode())

    def offer(self, reading: Reading) -> Reading | None:
        """Return the reading if it should be transmitted, else None."""
        self.raw_count += 1
        self.raw_bytes += self._size(reading)
        self._since_sent += 1

        if reading.temperature_c == self._last_raw_temp:
            self._identical_streak += 1
        else:
            self._identical_streak = 1
            self._stuck_flagged = False
        self._last_raw_temp = reading.temperature_c
        stuck_now = self._identical_streak >= 15 and not self._stuck_flagged

        send = False
        if stuck_now:
            send = True  # edge-detected stuck sensor: always report
        if self._last_sent is None:
            send = True
        elif reading.door_open != self._last_sent.door_open:
            send = True  # door events are always safety-relevant
        elif abs(reading.temperature_c - self._last_sent.temperature_c) >= self.temp_deadband_c:
            send = True
        elif abs(reading.humidity_pct - self._last_sent.humidity_pct) >= self.humidity_deadband_pct:
            send = True
        elif self._since_sent >= self.heartbeat_ticks:
            send = True

        if not send:
            return None
        if stuck_now:
            reading.stuck_suspected = True
            self._stuck_flagged = True
        self._last_sent = reading
        self._since_sent = 0
        self.sent_count += 1
        self.sent_bytes += self._size(reading)
        return reading

    @property
    def bandwidth_saved_pct(self) -> float:
        if self.raw_bytes == 0:
            return 0.0
        return 100.0 * (1.0 - self.sent_bytes / self.raw_bytes)
