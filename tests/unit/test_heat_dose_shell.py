"""Learned heating time in the control cycle and on the valve.

The cycle decides once per control cycle whether the room heats, the heating
action follows that decision instead of the tolerance band, and the
calibration channels turn it into a valve that is open or shut.
"""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACAction, HVACMode
import pytest

from custom_components.better_thermostat.calibration import (
    calculate_calibration_local,
    calculate_calibration_setpoint,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import running_kernel_state
from custom_components.better_thermostat.core.fsm.control_mode import (
    ControlMode,
    ControlModeState,
)
from custom_components.better_thermostat.utils import heat_dosing
from custom_components.better_thermostat.utils.calibration.heat_dose import HeatDose
from custom_components.better_thermostat.utils.const import CalibrationMode
from custom_components.better_thermostat.utils.hvac_action import (
    ToleranceHysteresis,
    compute_hvac_action,
)
from tests.factories import ThermostatStandIn, make_state, trv_record

TRV = "climate.trv"


def _room(mode=CalibrationMode.HEAT_DOSE_CALIBRATION, **changes) -> ThermostatStandIn:
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.real_trvs = {TRV: trv_record(entity_id=TRV, advanced={"calibration_mode": mode})}
    bt.state_mgr = SimpleNamespace(state=SimpleNamespace(heat_dose=HeatDose()))
    bt.clock = FakeClock()
    bt.kernel_state = running_kernel_state()
    bt.room_temperature = 19.0
    bt.heat_target_temperature = 21.0
    bt.tolerance = 0.3
    bt.preset_mode = "comfort"
    bt.attr_hvac_action = HVACAction.IDLE
    bt.contact_open = False
    bt.call_for_heat = True
    bt.bt_hvac_mode = HVACMode.HEAT
    for name, value in changes.items():
        setattr(bt, name, value)
    return bt


def _shown(bt: ThermostatStandIn) -> dict[str, object]:
    attributes = heat_dosing.heat_dose_attributes(bt)
    assert attributes is not None
    return attributes


@pytest.fixture
def timers():
    """Capture the close timers instead of arming them on Home Assistant."""
    with (
        patch.object(heat_dosing, "async_call_later") as call_later,
        patch.object(heat_dosing, "request_control_cycle") as request,
    ):
        yield call_later, request


def test_a_room_without_the_mode_is_left_to_the_tolerance_band(timers):
    bt = _room(CalibrationMode.DEFAULT)
    heat_dosing.advance_heat_dose(bt)
    assert bt.heat_decision is None
    assert not bt.state_mgr.state.heat_dose.in_use
    assert heat_dosing.heat_dose_attributes(bt) is None
    timers[0].assert_not_called()


def test_a_cycle_opens_the_valve_and_arms_the_close(timers):
    call_later, request = timers
    bt = _room()
    heat_dosing.advance_heat_dose(bt)
    assert bt.heat_decision is True
    ((_hass, seconds, due),) = (call.args for call in call_later.call_args_list)
    assert seconds == pytest.approx(2 / 0.15 * 60)
    bt.schedule_save_state.assert_called_once()
    assert _shown(bt)["phase"] == "heating"

    # The next cycle replaces the timer, and a due timer asks for a cycle.
    cancel = call_later.return_value
    heat_dosing.advance_heat_dose(bt)
    cancel.assert_called_once()
    due(None)
    assert bt.heat_dose_timer is None
    request.assert_called_once_with(bt)
    bt.schedule_save_state.assert_called_once()


@pytest.mark.parametrize(
    "changes",
    [
        {"contact_open": True},
        {"call_for_heat": False},
        {"devices_released": True},
        {"bt_hvac_mode": HVACMode.OFF},
    ],
)
def test_nothing_heats_without_demand(timers, changes):
    bt = _room(**changes)
    heat_dosing.advance_heat_dose(bt)
    assert bt.heat_decision is False


def test_boost_is_followed_and_not_decided(timers):
    bt = _room(preset_mode="boost", attr_hvac_action=HVACAction.HEATING)
    heat_dosing.advance_heat_dose(bt)
    assert bt.heat_decision is None
    assert _shown(bt)["phase"] == "heating"
    bt.attr_hvac_action = HVACAction.IDLE
    heat_dosing.advance_heat_dose(bt)
    assert _shown(bt)["phase"] == "coasting"


def test_without_a_room_sensor_the_tolerance_band_takes_over(timers):
    bt = _room(
        kernel_state=replace(
            running_kernel_state(),
            control_mode=ControlModeState(mode=ControlMode.SENSOR_FALLBACK),
        )
    )
    heat_dosing.advance_heat_dose(bt)
    assert bt.heat_decision is None
    assert _shown(bt)["phase"] == "bypassed"
    bt.kernel_state = running_kernel_state()
    bt.room_temperature = float("nan")
    heat_dosing.advance_heat_dose(bt)
    assert bt.heat_decision is None


def test_cancelling_without_a_timer_does_nothing():
    bt = _room()
    heat_dosing.cancel_heat_dose_timer(bt)
    assert bt.heat_dose_timer is None


@pytest.mark.parametrize(
    ("decision", "room", "action"),
    [
        (True, 21.5, HVACAction.HEATING),
        (False, 19.0, HVACAction.IDLE),
        (None, 19.0, HVACAction.HEATING),
        (None, 21.5, HVACAction.IDLE),
    ],
)
def test_the_heating_action_follows_the_decision(decision, room, action):
    result = compute_hvac_action(
        hysteresis=ToleranceHysteresis(),
        room_temperature=room,
        heat_target_temperature=21.0,
        cool_target_temperature=None,
        hvac_mode=HVACMode.HEAT,
        bt_hvac_mode=HVACMode.HEAT,
        window_open=False,
        tolerance=0.3,
        heat_decision=decision,
    )
    assert result.action == action


@pytest.fixture
def valve():
    """Return a room on learned heating time with one TRV that reads 22 °C."""
    bt = ThermostatStandIn()
    bt.kernel_state = make_state()
    bt.device_name = "Test BT"
    bt.tolerance = 0.3
    bt.attr_hvac_action = None
    bt.room_temperature = 20.0
    bt.heat_target_temperature = 21.0
    quirks = MagicMock()
    quirks.fix_local_calibration.side_effect = lambda _bt, _trv, value: float(value)
    quirks.fix_target_temperature_calibration.side_effect = lambda _bt, _trv, value: (
        float(value)
    )
    bt.real_trvs = {
        TRV: trv_record(
            entity_id=TRV,
            advanced={"calibration_mode": CalibrationMode.HEAT_DOSE_CALIBRATION},
            current_temperature=22.0,
            last_calibration=2.0,
            local_calibration_step=0.1,
            min_local_calibration=-5.0,
            max_local_calibration=5.0,
            target_temp_step=0.5,
            min_temp=5.0,
            max_temp=30.0,
            model_quirks=quirks,
        )
    }
    return bt


@pytest.mark.parametrize(
    ("action", "setpoint", "calibration_offset"),
    [(HVACAction.HEATING, 24.0, -1.0), (HVACAction.IDLE, 5.0, 2.0)],
)
def test_the_valve_is_open_or_shut_and_nothing_between(
    valve, action, setpoint, calibration_offset
):
    """Heating asks two degrees past the TRV's reading, idle the lowest setpoint.

    The offset channel opens the same way: with an offset of -1 the TRV reads
    19 against its setpoint of 21. It closes a degree short, reading 22.
    """
    valve.hvac_action = action
    assert calculate_calibration_setpoint(valve, TRV) == pytest.approx(setpoint)
    assert calculate_calibration_local(valve, TRV) == pytest.approx(calibration_offset)
    # The room above its target changes nothing about a cycle that heats.
    valve.room_temperature = 21.5
    assert calculate_calibration_setpoint(valve, TRV) == pytest.approx(setpoint)


@pytest.mark.parametrize("reading", [16.0, 22.5, 28.5, 34.5])
def test_a_closed_valve_keeps_the_lowest_setpoint_whatever_the_trv_reads(
    valve, reading
):
    """Beside a hot radiator the setpoint does not climb with the reading."""
    valve.hvac_action = HVACAction.IDLE
    trv = valve.real_trvs[TRV]
    trv.commanded_setpoint = calculate_calibration_setpoint(valve, TRV)
    trv.current_temperature = reading
    assert calculate_calibration_setpoint(valve, TRV) == pytest.approx(5.0)
    # Neither a cold room nor a changed target opens it without a cycle.
    valve.room_temperature = 15.0
    valve.heat_target_temperature = 24.0
    assert calculate_calibration_setpoint(valve, TRV) == pytest.approx(5.0)


def test_a_trv_without_a_known_minimum_is_closed_below_its_reading(valve):
    """Without a lowest setpoint the valve still closes, a degree short."""
    valve.hvac_action = HVACAction.IDLE
    valve.real_trvs[TRV].min_temp = None
    assert calculate_calibration_setpoint(valve, TRV) == pytest.approx(21.0)


def test_a_new_cycle_opens_whatever_the_closed_valve_was_sent(valve):
    """The lowest setpoint is for closed valves only."""
    valve.real_trvs[TRV].commanded_setpoint = 5.0
    valve.hvac_action = HVACAction.HEATING
    assert calculate_calibration_setpoint(valve, TRV) == pytest.approx(24.0)


def test_a_closed_valve_keeps_its_offset_too(valve):
    """The offset channel holds within the same degree."""
    valve.hvac_action = HVACAction.IDLE
    trv = valve.real_trvs[TRV]
    trv.last_calibration = calculate_calibration_local(valve, TRV)
    trv.current_temperature = 22.4
    assert calculate_calibration_local(valve, TRV) == pytest.approx(
        trv.last_calibration
    )


def test_a_closed_valve_is_sent_a_new_offset_once_it_could_open(valve):
    """Less than a degree short, the old offset no longer closes."""
    valve.hvac_action = HVACAction.IDLE
    trv = valve.real_trvs[TRV]
    trv.last_calibration = 2.0
    trv.current_temperature = 21.5
    assert calculate_calibration_local(valve, TRV) == pytest.approx(2.5)
