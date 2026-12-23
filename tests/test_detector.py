from detector.anomaly import AnomalyDetector
from simulator.edge_filter import EdgeFilter
from simulator.sensors import FaultType, SensorSimulator


def run(sim, detector, ticks, edge=None):
    """Return list of (tick_index, alert) for alerts raised."""
    raised = []
    for i in range(ticks):
        reading = sim.tick()
        if edge is not None:
            reading = edge.offer(reading)
            if reading is None:
                continue
        for alert in detector.observe(reading):
            raised.append((i, alert))
    return raised


def test_no_alert_on_normal_noise_seeded():
    sim = SensorSimulator(seed=123)
    detector = AnomalyDetector()
    raised = run(sim, detector, ticks=1440, edge=EdgeFilter())  # 1 simulated day
    assert raised == []


def test_compressor_ramp_detected_within_30_samples():
    sim = SensorSimulator(seed=5)
    detector = AnomalyDetector()
    edge = EdgeFilter()
    run(sim, detector, ticks=300, edge=edge)  # healthy baseline
    sim.inject_fault(FaultType.COMPRESSOR_FAILURE, duration_ticks=120)
    raised = run(sim, detector, ticks=120, edge=edge)
    assert raised, "ramp fault was not detected"
    first_tick, first_alert = raised[0]
    assert first_tick < 30, f"detected too late at sample {first_tick}"
    assert first_alert.alert_type in {"temperature_high", "temperature_critical"}


def test_door_left_open_detected():
    sim = SensorSimulator(seed=9)
    detector = AnomalyDetector()
    run(sim, detector, ticks=300)
    sim.inject_fault(FaultType.DOOR_LEFT_OPEN, duration_ticks=60)
    raised = run(sim, detector, ticks=60)
    types = {a.alert_type for _, a in raised}
    assert "door_left_open" in types


def test_stuck_sensor_detected():
    sim = SensorSimulator(seed=11)
    detector = AnomalyDetector()
    run(sim, detector, ticks=300)
    sim.inject_fault(FaultType.SENSOR_STUCK, duration_ticks=60)
    raised = run(sim, detector, ticks=60)
    types = {a.alert_type for _, a in raised}
    assert "sensor_stuck" in types


def test_alert_cooldown_dedupes():
    sim = SensorSimulator(seed=5)
    detector = AnomalyDetector()
    run(sim, detector, ticks=300)
    sim.inject_fault(FaultType.COMPRESSOR_FAILURE, duration_ticks=90)
    raised = run(sim, detector, ticks=90)
    critical = [a for _, a in raised if a.alert_type == "temperature_critical"]
    # Cooldown = 30 samples, so a 90-sample fault yields at most 3.
    assert 1 <= len(critical) <= 3
