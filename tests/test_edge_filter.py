from simulator.edge_filter import EdgeFilter
from simulator.sensors import FaultType, Reading, SensorSimulator


def test_edge_filter_reduces_bandwidth_on_normal_day():
    sim = SensorSimulator(seed=77)
    edge = EdgeFilter()
    for _ in range(1440):  # 1 day at 1 sample/min
        edge.offer(sim.tick())
    assert edge.sent_count < edge.raw_count
    assert edge.bandwidth_saved_pct > 30.0


def test_door_change_always_transmitted():
    edge = EdgeFilter()
    base = Reading("d1", 1000.0, 3.5, 55.0, False)
    assert edge.offer(base) is not None
    # Within deadband, door unchanged -> suppressed.
    assert edge.offer(Reading("d1", 1060.0, 3.55, 55.5, False)) is None
    # Door flips -> transmitted immediately despite tiny temp change.
    assert edge.offer(Reading("d1", 1120.0, 3.56, 55.6, True)) is not None


def test_heartbeat_forces_transmission():
    edge = EdgeFilter(heartbeat_ticks=5)
    sent = [edge.offer(Reading("d1", float(i * 60), 3.5, 55.0, False)) for i in range(12)]
    assert sum(s is not None for s in sent) >= 3  # first + heartbeats


def test_fault_ramp_passes_through_filter():
    sim = SensorSimulator(seed=3)
    edge = EdgeFilter()
    for _ in range(200):
        edge.offer(sim.tick())
    sim.inject_fault(FaultType.COMPRESSOR_FAILURE, duration_ticks=60)
    sent_temps = []
    for _ in range(60):
        r = edge.offer(sim.tick())
        if r is not None:
            sent_temps.append(r.temperature_c)
    # Ramp must not be filtered away: many sends, ending hot.
    assert len(sent_temps) > 20
    assert max(sent_temps) > 8.0
