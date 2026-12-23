from simulator.sensors import FaultType, SensorSimulator


def test_simulator_deterministic_per_seed():
    a = SensorSimulator(seed=42)
    b = SensorSimulator(seed=42)
    assert [a.tick().temperature_c for _ in range(50)] == [
        b.tick().temperature_c for _ in range(50)
    ]


def test_normal_temperature_band():
    sim = SensorSimulator(seed=1)
    temps = [sim.tick().temperature_c for _ in range(1440)]
    assert min(temps) > 1.5
    assert max(temps) < 6.0  # never crosses warning limit when healthy


def test_compressor_failure_ramps_up():
    sim = SensorSimulator(seed=2)
    for _ in range(100):
        sim.tick()
    sim.inject_fault(FaultType.COMPRESSOR_FAILURE, duration_ticks=90)
    temps = [sim.tick().temperature_c for _ in range(90)]
    assert temps[-1] > temps[0] + 5.0
    assert max(temps) > 8.0
