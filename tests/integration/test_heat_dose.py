"""A room on learned heating time against a running Home Assistant.

The thermostat opens the valve for the minutes the missing degrees need,
closes it on the minute while the room is still below the target, keeps it
shut while the residual heat arrives, and carries the running cycle and what
it learned over a restart.
"""

import asyncio
from dataclasses import replace
import time

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
)
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.utils.const import ATTR_HEAT_DOSE

from .conftest import (
    BT_ENTITY,
    DOMAIN,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV

DOSE_TRV = replace(
    GENERIC_HEAT_TRV, calibration_mode="heat_dose_calibration", current_temperature=19.0
)
"""A plain setpoint head on learned heating time, reading what the room reads."""


async def _settle(hass, rounds: int = 30) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)
        await hass.async_block_till_done()


async def _let_minutes_pass(hass, bt, minutes: int) -> None:
    """Move the thermostat's clock on minute by minute and run what fell due."""
    for _ in range(minutes):
        bt.clock.advance(60)
        async_fire_time_changed(hass, bt.clock.utcnow())
        await _settle(hass, 10)


def _dose(hass) -> dict[str, object]:
    state = hass.states.get(BT_ENTITY)
    assert state is not None
    shown = state.attributes[ATTR_HEAT_DOSE]
    assert isinstance(shown, dict)
    return shown


def _number(value: object) -> float:
    assert isinstance(value, (int, float))
    return float(value)


def _stored(hass_storage, entry) -> dict[str, object]:
    stored = hass_storage[f"{DOMAIN}_{entry.entry_id}_state"]["data"]["heat_dose"]
    assert isinstance(stored, dict)
    return stored


def _setpoint_below_reading(trv) -> bool:
    return _number(trv.target_temperature) < _number(trv.current_temperature)


async def _heating_to(hass, target: float):
    set_room_sensor(hass, 19.0)
    (trv,) = await build_devices(hass, DOSE_TRV)
    entry = make_entry(DOSE_TRV)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    # The thermostat reads time only from its clock; from here on the test
    # moves it, and Home Assistant's timers follow.
    bt.clock = FakeClock(monotonic_value=time.monotonic(), now_value=dt_util.now())
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: BT_ENTITY, ATTR_TEMPERATURE: target},
        blocking=True,
    )
    await _settle(hass)
    return entry, bt, trv


async def test_the_valve_closes_on_time_below_the_target(hass, hass_storage):
    """Two missing degrees open the valve for 13.3 minutes and no longer."""
    entry, bt, trv = await _heating_to(hass, 21.0)
    assert _dose(hass)["phase"] == "heating"
    assert _dose(hass)["planned_minutes"] == 13.3
    assert bt.hvac_action == HVACAction.HEATING
    assert _number(trv.target_temperature) >= 21.0

    await _let_minutes_pass(hass, bt, 12)
    set_room_sensor(hass, 19.6)
    await _settle(hass)
    assert bt.hvac_action == HVACAction.HEATING

    await _let_minutes_pass(hass, bt, 2)
    assert _dose(hass)["phase"] == "coasting"
    assert bt.hvac_action == HVACAction.IDLE
    assert _setpoint_below_reading(trv)

    # A degree short and the valve stays shut: the radiator is still hot.
    set_room_sensor(hass, 20.0)
    await _let_minutes_pass(hass, bt, 10)
    assert bt.hvac_action == HVACAction.IDLE
    assert _setpoint_below_reading(trv)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await _settle(hass)
    cycle = _stored(hass_storage, entry)["cycle"]
    assert isinstance(cycle, dict)
    assert cycle["opened_at"] is None
    assert _number(cycle["open_seconds"]) >= 13 * 60


async def test_a_finished_cycle_is_learned_and_kept(hass, hass_storage):
    """The whole rise per open minute sizes the next cycle and is stored."""
    entry, bt, _trv = await _heating_to(hass, 21.0)
    await _let_minutes_pass(hass, bt, 15)
    # Within the tolerance of 0.3: nothing to top up.
    set_room_sensor(hass, 20.8)
    await _let_minutes_pass(hass, bt, 65)

    assert _dose(hass)["phase"] == "idle"
    assert _dose(hass)["learned_cycles"] == 1
    assert _number(_dose(hass)["rise_kelvin_per_minute"]) < 0.15
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await _settle(hass)
    observations = _stored(hass_storage, entry)["observations"]
    assert isinstance(observations, list)
    ((minute, rate, weight),) = observations
    assert (rate, weight) == (round(1.8 / 14, 4), 1.0)
    assert 0 <= minute < 1440


async def test_a_room_short_of_the_target_is_topped_up(hass):
    """Once nothing more is on its way, the missing tenths get a short cycle."""
    _entry, bt, _trv = await _heating_to(hass, 21.0)
    await _let_minutes_pass(hass, bt, 15)
    set_room_sensor(hass, 20.6)
    phases = []
    for _ in range(40):
        await _let_minutes_pass(hass, bt, 1)
        phases.append(_dose(hass)["phase"])
    assert phases[:10] == ["coasting"] * 10
    assert "heating" in phases[10:]


async def test_boost_heats_without_a_break(hass):
    """Boost is meant to run on; the cycle only follows it."""
    _entry, bt, trv = await _heating_to(hass, 21.0)
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        "set_preset_mode",
        {ATTR_ENTITY_ID: BT_ENTITY, "preset_mode": "boost"},
        blocking=True,
    )
    await _settle(hass)
    await _let_minutes_pass(hass, bt, 20)
    assert bt.hvac_action == HVACAction.HEATING
    assert _dose(hass)["phase"] == "heating"
    assert not _setpoint_below_reading(trv)
