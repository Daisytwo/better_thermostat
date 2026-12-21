"""Run the learned heating time of a room inside its control cycle.

The learner in :mod:`.calibration.heat_dose` is pure. This is the part around
it: what the room looks like right now, the timer that closes the valve on the
minute instead of on the next sensor report, and the save that carries a
running cycle over a restart.
"""

from __future__ import annotations

from datetime import datetime
import logging
from math import isfinite
from typing import TYPE_CHECKING

from homeassistant.components.climate.const import PRESET_BOOST, HVACAction, HVACMode
from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later

from custom_components.better_thermostat.core.fsm.control_mode import ControlMode

from .calibration.heat_dose import DoseInput, DosePhase
from .const import CalibrationMode
from .helpers import configured_calibration_mode
from .scheduler import request_control_cycle

if TYPE_CHECKING:
    from ..climate import BetterThermostat

_LOGGER = logging.getLogger(__name__)


def uses_heat_dose(self: BetterThermostat) -> bool:
    """Return whether a TRV of this room heats by learned heating time."""
    return any(
        configured_calibration_mode(trv.advanced)
        == CalibrationMode.HEAT_DOSE_CALIBRATION
        for trv in self.real_trvs.values()
    )


def _minute_of_day(now: datetime) -> int:
    return now.hour * 60 + now.minute


def advance_heat_dose(self: BetterThermostat) -> None:
    """Decide once per control cycle whether the room heats.

    The decision lands in ``heat_decision``. It is None for a room without the
    mode and whenever something else regulates: under boost, which is meant to
    heat without a break, and without a live room temperature. A cycle that
    fails here leaves None as well, so the room falls back to the tolerance
    band instead of keeping an open valve open.
    """
    self.heat_decision = None
    cancel_heat_dose_timer(self)
    if not uses_heat_dose(self):
        return
    dose = self.state_mgr.state.heat_dose
    wall = self.clock.now()
    now = wall.timestamp()
    phase_before, learned_before = dose.phase, list(dose.observations)

    temperature: float | None = self.room_temperature
    if (
        self.kernel_state.control_mode.mode != ControlMode.OPTIMAL
        or temperature is None
        or not isfinite(temperature)
    ):
        temperature = None
    target = self.heat_target_temperature
    decision: bool | None = None
    if temperature is None or self.preset_mode == PRESET_BOOST:
        dose.bypass(
            now,
            _minute_of_day(wall),
            temperature,
            self.attr_hvac_action == HVACAction.HEATING,
        )
    else:
        decision = dose.step(
            DoseInput(
                now=now,
                minute_of_day=_minute_of_day(wall),
                room_temperature=temperature,
                target_temperature=target,
                tolerance=self.tolerance,
                window_open=self.contact_open,
                heating_allowed=(
                    self.call_for_heat
                    and not self.devices_released
                    and self.bt_hvac_mode in (HVACMode.HEAT, HVACMode.HEAT_COOL)
                ),
                learning_paused=self.learning_held,
            )
        )
        _arm_timer(self, dose.seconds_until_close(now, target))

    if dose.phase != phase_before or list(dose.observations) != learned_before:
        _LOGGER.debug(
            "better_thermostat %s: heating cycle %s -> %s: %s",
            self.device_name,
            phase_before,
            dose.phase,
            dose.diagnostics(_minute_of_day(wall), target),
        )
        self.schedule_save_state()
    self.heat_decision = decision


def _arm_timer(self: BetterThermostat, seconds: float | None) -> None:
    """Ask for a control cycle at the moment the valve is due to close."""
    if seconds is None:
        return

    @callback
    def _due(_now: datetime) -> None:
        self.heat_dose_timer = None
        request_control_cycle(self)

    self.heat_dose_timer = async_call_later(self.hass, seconds, _due)


def cancel_heat_dose_timer(self: BetterThermostat) -> None:
    """Drop the pending close, if there is one."""
    if self.heat_dose_timer is not None:
        self.heat_dose_timer()
        self.heat_dose_timer = None


def heat_dose_attributes(self: BetterThermostat) -> dict[str, object] | None:
    """Return the running cycle and the learned rate, None without the mode."""
    if not uses_heat_dose(self):
        return None
    dose = self.state_mgr.state.heat_dose
    attributes = dose.diagnostics(
        _minute_of_day(self.clock.now()), self.heat_target_temperature
    )
    if self.heat_decision is None and dose.phase is DosePhase.IDLE:
        attributes["phase"] = "bypassed"
    return attributes
