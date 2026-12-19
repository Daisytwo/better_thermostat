"""Replay heating histories through MPC v2 and Home Assistant storage."""

from dataclasses import replace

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
from custom_components.better_thermostat.utils.state_manager import StateManager

ROOM = MpcV2Input(
    "room", 21, 20, outdoor_temperature=10, applied_valve_percent=50, adaptive=True
)
PARAMS = MpcV2Params()


def replay(state, start, rise):
    # A five-minute rise, ten minutes at peak, then gradual cooling.
    for index, (temperature, valve) in enumerate(
        [
            (20, 50),
            (20.1, 50),
            (20.2, 0),
            (20.2 + rise, 0),
            (20.2 + rise, 0),
            (20.2 + rise, 0),
            (20.4, 0),
            (20.2, 0),
        ]
    ):
        inp = replace(ROOM, room_temperature=temperature, applied_valve_percent=valve)
        out, _ = compute_mpc_v2(inp, PARAMS, state, now=start + index * 300)
        assert out and 0 <= out.valve_percent <= 100


async def test_heating_histories_persist_only_completed_samples(hass):
    store = StateManager(hass, "adaptive-test")
    state = store.get_mpc_v2_live("room", PARAMS)
    for start in (100, 2500, 4900):
        replay(state, start, 0.6)
    assert state.adaptive is not None
    assert state.adaptive.normal.samples == 3
    assert state.adaptive.normal.minutes == 5
    assert state.adaptive.normal.rise == pytest.approx(0.6)
    compute_mpc_v2(replace(ROOM, window_open=True), PARAMS, state, now=7200)
    replay(state, 7300, 0.3)
    assert state.adaptive.ventilated.samples == 1
    store.set_mpc_v2_live("room", state)
    await store.save()
    restored = StateManager(hass, "adaptive-test")
    await restored.load()
    learner = restored.get_mpc_v2_live("room", PARAMS).adaptive
    assert learner is not None
    assert learner.export() == state.adaptive.export()
    assert learner.last is None and learner.closed_window is None


@pytest.mark.parametrize("outdoor,expected", [(10, 0), (-15, 50), (None, 0)])
def test_outdoor_loss_and_time_to_peak(outdoor, expected):
    learner = ATL(normal=Profile(0.6, 10, 3))
    inp = replace(ROOM, room_temperature=20.7, outdoor_temperature=outdoor)
    assert learner.step(inp, 0, 50) == expected
    learner.step(inp, 300, 50)
    closed = replace(inp, applied_valve_percent=0)
    assert learner.step(closed, 360, 50) == expected
    assert learner.step(closed, 660, 50) == 50


def test_controller_remembers_reduced_command():
    inp = replace(ROOM, room_temperature=20.7)
    baseline, _ = compute_mpc_v2(replace(inp, adaptive=False), PARAMS, now=100)
    state = MpcV2State(adaptive=ATL(normal=Profile(0.6, 10, 3)))
    output, _ = compute_mpc_v2(inp, PARAMS, state, now=100)
    assert baseline and output
    assert baseline.valve_percent > 0
    assert output.valve_percent == state.last_percent == 0


def test_fast_drop_and_contact_during_dispatch_pause():
    learner = ATL()
    learner.step(ROOM, 100, 50)
    learner.step(replace(ROOM, room_temperature=19), 220, 50)
    assert learner.status == "rapid_drop"
    learner.step(ROOM, 300, 50)
    assert learner.recent
    state = MpcV2State()
    compute_mpc_v2(replace(ROOM, contact_closed_ts=100), PARAMS, state, now=200)
    assert state.adaptive is not None
    assert state.adaptive.recent
    compute_mpc_v2(ROOM, PARAMS, state, now=4000)
    compute_mpc_v2(ROOM, PARAMS, state, now=4100)
    assert not state.adaptive.recent


@pytest.mark.parametrize(
    "change",
    [
        {"applied_valve_percent": None},
        {"learning_paused": True},
        {"room_temperature_from_trvs": True},
        {"heating_allowed": False},
        {"applied_valve_percent": 101},
        {"room_temperature": float("nan")},
    ],
)
def test_bad_samples_discard_evidence(change):
    learner = ATL(normal=Profile(1, 10, 5))
    learner.step(ROOM, 100, 50)
    assert learner.step(replace(ROOM, **change), 400, 50) == 50
    assert learner.heated_since is None


@pytest.mark.parametrize("bad", [True, -1, 3, float("nan"), "1", None])
def test_invalid_profile_isolated(bad):
    raw = ATL(ventilated=Profile(0.4, 8, 4)).export()
    raw["normal"] = {"rise": bad, "minutes": 10, "samples": 4}
    learner = ATL.restore(raw)
    assert learner.normal.samples == 0
    assert learner.ventilated.samples == 4


def test_safety_and_disable_while_observing():
    state = MpcV2State()
    compute_mpc_v2(ROOM, PARAMS, state, now=60)
    learner = state.adaptive
    assert learner is not None
    compute_mpc_v2(replace(ROOM, room_temperature=float("nan")), PARAMS, state, now=120)
    assert learner.heated_since is None
    compute_mpc_v2(ROOM, PARAMS, state, now=180)
    compute_mpc_v2(replace(ROOM, adaptive=False), PARAMS, state, now=240)
    assert learner.heated_since is None


def test_reject_outlier_and_interrupted_heating():
    learner = ATL.restore(None)
    assert ATL.restore({"normal": None}).normal.samples == 0
    learner.step(ROOM, 100, 50)
    learner.step(replace(ROOM, applied_valve_percent=5), 400, 50)
    closed = replace(ROOM, applied_valve_percent=0)
    learner.step(closed, 500, 50)
    assert learner.cycle is None
    learner.step(ROOM, 600, 50)
    learner.step(closed, 900, 50)
    assert learner.cycle
    learner.step(replace(closed, room_temperature=23), 1000, 50)
    assert learner.cycle is None and learner.normal.samples == 0


def test_one_early_cutoff_per_recovery_period():
    learner = ATL(normal=Profile(0.6, 10, 3))
    warm = replace(ROOM, room_temperature=20.7)
    assert learner.step(warm, 100, 50) == 0
    assert learner.step(warm, 110, 50) == 50
    for now in range(400, 2800, 300):
        assert learner.step(warm, now, 50) == 50
    assert learner.step(warm, 2800, 50) == 0


def test_invalid_observations_and_sample_limit():
    profile = Profile(samples=1_000_000)
    profile.learn(float("nan"), 10)
    profile.learn(1, 61)
    assert profile.rise == profile.minutes == 0
    profile.learn(0.8, 8)
    assert profile.samples == 1_000_000
    assert profile.rise == pytest.approx(0.1)


def test_indirect_ventilation_and_direct_profiles_are_separate():
    learner = ATL(normal=Profile(0.6, 10, 3))
    indirect = replace(
        ROOM,
        adaptive_indirect=True,
        indirect_heat_requested=True,
        applied_valve_percent=None,
    )
    learner.step(replace(indirect, window_open=True), 100, None)
    learner.step(indirect, 200, 50)
    closed = replace(indirect, indirect_heat_requested=False)
    learner.step(closed, 500, 50)
    learner.step(replace(closed, room_temperature=20.5), 800, 50)
    learner.step(replace(closed, room_temperature=20.5), 1400, 50)
    restored = ATL.restore(learner.export())
    assert restored.indirect_ventilated.samples == 1
    assert restored.indirect_normal.samples == restored.ventilated.samples == 0
    assert restored.normal.samples == 3


def test_feedback_switch_does_not_bypass_cutoff_cooldown():
    learner = ATL(indirect_normal=Profile(1, 10, 5))
    warm = replace(
        ROOM,
        adaptive_indirect=True,
        indirect_heat_requested=True,
        applied_valve_percent=None,
        room_temperature=20.8,
    )
    assert learner.step(warm, 100, 50) == 0
    assert learner.step(replace(warm, indirect_source="hvac_action"), 200, 50) == 50
    assert learner.diagnostics()["evidence"] == "hvac_action"
