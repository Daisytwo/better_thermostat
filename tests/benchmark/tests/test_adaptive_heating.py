"""Closed-loop simulations with a hot radiator approaching the target."""

import pytest

from custom_components.better_thermostat.utils.calibration.adaptive_thermal import (
    ATL,
    Profile,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Input,
    MpcV2Params,
    MpcV2State,
    compute_mpc_v2,
)
from tests.benchmark.plant import PROFILE_STANDARD, PlantState, TwoStatePlant


def simulate(outdoor: float, enabled: bool) -> list[float]:
    state = MpcV2State(adaptive=ATL(normal=Profile(0.45, 10, 5)))
    params = MpcV2Params()
    plant = TwoStatePlant(PROFILE_STANDARD, PlantState(T_room=20.6, T_rad=55))
    valve = 60
    history = []
    for minute in range(120):
        inp = MpcV2Input(
            "room",
            21,
            plant.state.T_room,
            outdoor_temperature=outdoor,
            applied_valve_percent=valve,
            adaptive=enabled,
        )
        out, _ = compute_mpc_v2(inp, params, state, now=100 + minute * 60)
        assert out is not None
        valve = out.valve_percent
        plant.step(60, valve / 100, outdoor)
        history.append(plant.state.T_room)
    return history


@pytest.mark.parametrize("outdoor", [-5, 5, 12])
def test_hot_radiator_approaching_target(outdoor):
    baseline = simulate(outdoor, False)
    adaptive = simulate(outdoor, True)
    if outdoor == -5:
        assert adaptive == baseline
    else:
        assert max(adaptive) < max(baseline)
    assert abs(adaptive[-1] - 21) < 0.1
