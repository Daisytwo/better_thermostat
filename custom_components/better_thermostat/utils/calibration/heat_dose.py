"""Learned heating time: open the valve for a computed time, then wait.

A radiator goes on warming the room long after its valve has closed, and on a
TRV without a writable valve position the valve only knows open and closed.
Regulating on the room temperature therefore closes too late: what is still in
the radiator lands on top of the target.

This module decides by time instead. A heating cycle opens the valve for the
minutes the missing degrees need, closes it, and waits until the room has
stopped rising. The whole rise, residual heat included, divided by the minutes
the valve was open is what one minute is worth in this room. That rate is
learned per time of day, because it differs between morning and evening.

Pure state and arithmetic. The caller passes the time in; nothing here reads a
clock or Home Assistant.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from enum import StrEnum
from math import exp, isfinite
from typing import Final

# Rise per open minute assumed before anything is learned. It sits at the upper
# end of what radiators deliver, so a first cycle rather ends short of the
# target than past it.
DEFAULT_RATE_K_PER_MIN: Final = 0.15
MIN_RATE_K_PER_MIN: Final = 0.03
MAX_RATE_K_PER_MIN: Final = 0.5

# Weight of the default against one fresh observation at the same time of day.
_DEFAULT_WEIGHT: Final = 0.3
# What an observation keeps of its weight for each newer one of the same time
# of day. Mornings do not age what was learned in the evening.
_AGE_DECAY: Final = 0.75
# What a cycle counts whose starting point had to be estimated: after airing,
# or with the heat of the cycle before still on its way. Ignoring these would
# leave a room that is aired every evening without anything learned for it.
_ESTIMATED_START: Final = 0.3
# Distance in hours at which an observation counts for about a third.
_TIME_OF_DAY_WIDTH_H: Final = 3.0
# One observation moves the learned rate by no more than this factor.
_MAX_STEP: Final = 1.6
_MAX_OBSERVATIONS: Final = 24

# A cycle never starts for less than this, whatever the tolerance says: a
# shorter opening barely fills the radiator.
MIN_DEFICIT_K: Final = 0.3
MIN_OPEN_S: Final = 120.0
# The longest opening before the room has to show what it was worth.
MAX_OPEN_S: Final = 1800.0

# The rise is not judged before this, and not waited for beyond the second.
_MIN_COAST_S: Final = 1200.0
_MAX_COAST_S: Final = 3600.0
# A battery sensor may stay silent for half an hour while nothing moves.
_PEAK_HOLD_S: Final = 1800.0
_PEAK_DROP_K: Final = 0.15
_PEAK_STEP_K: Final = 0.02

# Share of a cycle's rise still to come when the valve closes, and the time in
# which it falls to a third: the radiator empties into the room.
_RESIDUAL_SHARE: Final = 0.6
_RESIDUAL_TAU_S: Final = 900.0

# Shorter openings and smaller rises drown in the resolution of the sensor.
_MIN_LEARN_OPEN_S: Final = 180.0
# From here on an opening counts in full. A shorter one counts in proportion:
# a room that is rarely more than a degree short has nothing else to learn from.
_FULL_LEARN_OPEN_S: Final = 360.0
_MIN_LEARN_RISE_K: Final = 0.2

# Airing cools the air and leaves the walls warm: the room climbs back to
# about this far below where it was within the hour, without any heating.
AIRING_LOSS_K: Final = 1.0
_AIRING_RECOVERY_S: Final = 3600.0
# A fall like this without a window contact is airing as well.
_RAPID_DROP_K: Final = 0.7
_RAPID_DROP_WINDOW_S: Final = 600.0

# Between two control cycles further apart than this nobody watched the room.
_MAX_GAP_S: Final = 900.0
_STALE_AFTER_S: Final = 7200.0


class DosePhase(StrEnum):
    """What a heating cycle is doing."""

    IDLE = "idle"
    HEATING = "heating"
    COASTING = "coasting"


@dataclass(frozen=True)
class DoseInput:
    """One observation of the room. Times are seconds since the epoch."""

    now: float
    minute_of_day: int
    room_temperature: float
    target_temperature: float
    tolerance: float
    window_open: bool = False
    heating_allowed: bool = True
    learning_paused: bool = False


@dataclass(frozen=True)
class Observation:
    """What one finished cycle was worth, and when in the day it began."""

    minute_of_day: int
    rate: float
    weight: float = 1.0


@dataclass
class DoseCycle:
    """One opening of the valve and the rise that follows it.

    ``initial`` is the temperature the rise counts from and ``rate`` the
    estimate the cycle was sized with; both stay fixed while it runs, so a
    changed target only changes how long it heats. ``evidence`` is the weight
    its result will have, zero for one that teaches nothing.
    """

    minute_of_day: int
    initial: float
    rate: float
    peak: float
    peak_at: float
    opened_at: float | None = None
    closed_at: float | None = None
    open_seconds: float = 0.0
    evidence: float = 1.0

    def open_for(self, now: float) -> float:
        """Return how many seconds the valve has been open in this cycle."""
        if self.opened_at is None:
            return self.open_seconds
        return self.open_seconds + max(0.0, now - self.opened_at)

    def planned(self, target: float) -> float:
        """Return how many seconds the valve has to be open for *target*."""
        missing = target - self.initial
        if missing <= 0:
            return 0.0
        return min(MAX_OPEN_S, max(MIN_OPEN_S, missing / self.rate * 60))

    def delivered(self) -> float:
        """Return the whole rise the openings of this cycle are good for."""
        return self.rate * self.open_seconds / 60

    def on_its_way(self, now: float) -> float:
        """Return the part of the rise the room has not seen yet."""
        if self.closed_at is None:
            return 0.0
        since = max(0.0, now - self.closed_at)
        return self.delivered() * _RESIDUAL_SHARE * exp(-since / _RESIDUAL_TAU_S)

    def open_valve(self, now: float) -> None:
        """Start or resume heating."""
        self.opened_at = now
        self.closed_at = None

    def close_valve(self, now: float) -> None:
        """Stop heating; the room goes on rising."""
        self.open_seconds = self.open_for(now)
        self.opened_at = None
        self.closed_at = now


def _hours_apart(minute: int, other: int) -> float:
    distance = abs(minute - other) % 1440
    return min(distance, 1440 - distance) / 60


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if isfinite(value) else None


@dataclass
class HeatDose:
    """The heating cycle of one room and what the finished ones taught."""

    observations: deque[Observation] = field(
        default_factory=lambda: deque(maxlen=_MAX_OBSERVATIONS)
    )
    cycle: DoseCycle | None = None
    last_step: float | None = None
    # The room before it was aired, and when the airing ended.
    airing_from: float | None = None
    airing_ended: float | None = None
    _readings: deque[tuple[float, float]] = field(default_factory=deque)

    @property
    def in_use(self) -> bool:
        """Return whether a heating cycle was ever asked for in this room."""
        return self.last_step is not None

    @property
    def phase(self) -> DosePhase:
        """Return what the room is doing."""
        if self.cycle is None:
            return DosePhase.IDLE
        if self.cycle.opened_at is not None:
            return DosePhase.HEATING
        return DosePhase.COASTING

    def rate_at(self, minute_of_day: int) -> float:
        """Return the learned rise per open minute around a time of day."""
        weight = _DEFAULT_WEIGHT
        total = _DEFAULT_WEIGHT * DEFAULT_RATE_K_PER_MIN
        age = 0.0
        for seen in reversed(self.observations):
            distance = _hours_apart(minute_of_day, seen.minute_of_day)
            nearness = exp(-((distance / _TIME_OF_DAY_WIDTH_H) ** 2))
            share = seen.weight * nearness * _AGE_DECAY**age
            weight += share
            total += share * seen.rate
            age += nearness
        return total / weight

    def seconds_until_close(self, now: float, target: float) -> float | None:
        """Return when the open valve is due to close, None when it is shut."""
        if self.cycle is None or self.cycle.opened_at is None:
            return None
        return max(0.0, self.cycle.planned(target) - self.cycle.open_for(now))

    def bypass(
        self, now: float, minute_of_day: int, temperature: float | None, heating: bool
    ) -> None:
        """Follow a room something else regulates, such as boost.

        Nothing is learned from it. The radiator gets hot all the same, so the
        opening is counted, and the cycle that takes over knows what is still
        on its way.
        """
        self.last_step = now
        self._readings.clear()
        cycle = self.cycle
        if cycle is not None:
            cycle.evidence = 0.0
        if not heating:
            if cycle is not None and cycle.opened_at is not None:
                cycle.close_valve(now)
        elif temperature is not None and (cycle is None or cycle.opened_at is None):
            self.cycle = DoseCycle(
                minute_of_day=minute_of_day,
                initial=temperature,
                rate=self.rate_at(minute_of_day),
                peak=temperature,
                peak_at=now,
                opened_at=now,
                evidence=0.0,
            )

    def step(self, inp: DoseInput) -> bool:
        """Advance to this observation and return whether the valve is open."""
        now, temperature = inp.now, inp.room_temperature
        self._check_gap(now)
        self._track_airing(inp)
        cycle = self.cycle
        if inp.learning_paused and cycle is not None:
            cycle.evidence = 0.0
        if inp.window_open or not inp.heating_allowed:
            if cycle is not None:
                cycle.evidence = 0.0
                if cycle.opened_at is not None:
                    cycle.close_valve(now)
            return False
        if cycle is None:
            return self._start(inp, self._settled(inp))
        if temperature > cycle.peak + _PEAK_STEP_K:
            cycle.peak, cycle.peak_at = temperature, now
        if cycle.opened_at is not None:
            if temperature < inp.target_temperature and cycle.open_for(
                now
            ) < cycle.planned(inp.target_temperature):
                return True
            cycle.close_valve(now)
            return False
        return self._coast(inp, cycle)

    def _coast(self, inp: DoseInput, cycle: DoseCycle) -> bool:
        """Wait for the rise to end, unless the target now asks for more."""
        if not self._turned(inp.now, cycle, inp):
            since = inp.now - (cycle.closed_at or inp.now)
            band = max(inp.tolerance, MIN_DEFICIT_K)
            if since < _MIN_COAST_S:
                # The same cycle, with more to do: the rise is still one rise.
                if (
                    inp.target_temperature - cycle.initial - cycle.delivered() > band
                    and inp.room_temperature < inp.target_temperature
                    and cycle.open_seconds < cycle.planned(inp.target_temperature)
                ):
                    cycle.open_valve(inp.now)
                    return True
                return False
            # Later the next cycle takes over. It counts in what is still on
            # its way, and its own rise cannot be told apart from that.
            initial = self._settled(inp) + cycle.on_its_way(inp.now)
            if not self._short(inp, initial):
                return False
            # What it reached so far is not its whole rise, and taking it as
            # one would make the next cycles too long.
            return self._start(inp, initial, evidence=_ESTIMATED_START)
        self._learn(cycle)
        self.cycle = None
        return self._start(inp, self._settled(inp))

    @staticmethod
    def _turned(now: float, cycle: DoseCycle, inp: DoseInput) -> bool:
        """Return whether the room has stopped rising."""
        since = now - (cycle.closed_at or now)
        if since < _MIN_COAST_S:
            return False
        return (
            since >= _MAX_COAST_S
            or inp.room_temperature <= cycle.peak - _PEAK_DROP_K
            or now - max(cycle.peak_at, cycle.closed_at or now) >= _PEAK_HOLD_S
        )

    def _start(self, inp: DoseInput, initial: float, *, evidence: float = 1.0) -> bool:
        """Open the valve when the room is far enough below the target."""
        if self._recovering(inp.now):
            evidence = _ESTIMATED_START
        if not self._short(inp, initial):
            return False
        self.cycle = DoseCycle(
            minute_of_day=inp.minute_of_day,
            initial=initial,
            rate=self.rate_at(inp.minute_of_day),
            peak=inp.room_temperature,
            peak_at=inp.now,
            opened_at=inp.now,
            evidence=0.0 if inp.learning_paused else evidence,
        )
        return True

    @staticmethod
    def _short(inp: DoseInput, initial: float) -> bool:
        """Return whether a room at *initial* is worth a heating cycle."""
        return inp.target_temperature - initial > max(inp.tolerance, MIN_DEFICIT_K)

    def _learn(self, cycle: DoseCycle) -> None:
        """Take what the finished cycle was worth per open minute."""
        rise = cycle.peak - cycle.initial
        if (
            not cycle.evidence
            or cycle.open_seconds < _MIN_LEARN_OPEN_S
            # Without a rise there was no hot water, which says nothing about
            # the next time there is.
            or rise < _MIN_LEARN_RISE_K
        ):
            return
        rate = rise / (cycle.open_seconds / 60)
        rate = min(cycle.rate * _MAX_STEP, max(cycle.rate / _MAX_STEP, rate))
        rate = min(MAX_RATE_K_PER_MIN, max(MIN_RATE_K_PER_MIN, rate))
        weight = cycle.evidence * min(1.0, cycle.open_seconds / _FULL_LEARN_OPEN_S)
        self.observations.append(
            Observation(cycle.minute_of_day, round(rate, 4), round(weight, 3))
        )

    def _recovering(self, now: float) -> bool:
        return (
            self.airing_ended is not None
            and now - self.airing_ended < _AIRING_RECOVERY_S
        )

    def _settled(self, inp: DoseInput) -> float:
        """Return the temperature the room has once the air has recovered."""
        if self.airing_from is None or not self._recovering(inp.now):
            return inp.room_temperature
        return max(inp.room_temperature, self.airing_from - AIRING_LOSS_K)

    def _track_airing(self, inp: DoseInput) -> None:
        now, temperature = inp.now, inp.room_temperature
        readings = self._readings
        # The sensor reports changes only, so the reading in force when the
        # window begins belongs to it.
        while len(readings) > 1 and readings[1][0] <= now - _RAPID_DROP_WINDOW_S:
            readings.popleft()
        before = max((value for _, value in readings), default=temperature)
        if not readings or readings[-1][1] != temperature:
            readings.append((now, temperature))
        dropped = before - temperature >= _RAPID_DROP_K
        if not inp.window_open and not dropped:
            return
        if self.airing_from is None or not self._recovering(now):
            self.airing_from = before
        self.airing_ended = now
        # A drop counts once: the next one is measured from here.
        readings.clear()
        readings.append((now, temperature))
        if self.cycle is not None:
            self.cycle.evidence = 0.0

    def _check_gap(self, now: float) -> None:
        """Give up on evidence nobody was there to watch."""
        gap = 0.0 if self.last_step is None else now - self.last_step
        self.last_step = now
        if 0 <= gap <= _MAX_GAP_S:
            return
        self._readings.clear()
        if gap < 0 or gap > _STALE_AFTER_S:
            self.cycle = None
        elif self.cycle is not None:
            self.cycle.evidence = 0.0

    def diagnostics(self, minute_of_day: int, target: float) -> dict[str, object]:
        """Describe the running cycle and the learned rate."""
        cycle = self.cycle
        rate = self.rate_at(minute_of_day) if cycle is None else cycle.rate
        result: dict[str, object] = {
            "phase": str(self.phase),
            "learned_cycles": len(self.observations),
            "rise_kelvin_per_minute": round(rate, 3),
        }
        if cycle is not None:
            result["start_temperature"] = round(cycle.initial, 2)
            result["planned_minutes"] = round(
                (
                    cycle.open_seconds
                    if cycle.opened_at is None
                    else cycle.planned(target)
                )
                / 60,
                1,
            )
        return result

    def export(self) -> dict[str, object]:
        """Return the learned rates and the running cycle for the store."""
        return {
            "observations": [
                [seen.minute_of_day, seen.rate, seen.weight]
                for seen in self.observations
            ],
            "cycle": None if self.cycle is None else asdict(self.cycle),
            "last_step": self.last_step,
            "airing_from": self.airing_from,
            "airing_ended": self.airing_ended,
        }

    @classmethod
    def restore(cls, raw: object) -> HeatDose:
        """Rebuild from the store, dropping whatever cannot be used."""
        dose = cls()
        if not isinstance(raw, Mapping):
            return dose
        stored = raw.get("observations")
        for entry in stored if isinstance(stored, list) else []:
            if not isinstance(entry, list) or len(entry) != 3:
                continue
            minute, rate, weight = (_number(value) for value in entry)
            if (
                minute is not None
                and rate is not None
                and weight is not None
                and 0 < weight <= 1
                and 0 <= minute < 1440
                and MIN_RATE_K_PER_MIN <= rate <= MAX_RATE_K_PER_MIN
            ):
                dose.observations.append(Observation(int(minute), rate, weight))
        dose.last_step = _number(raw.get("last_step"))
        dose.airing_from = _number(raw.get("airing_from"))
        dose.airing_ended = _number(raw.get("airing_ended"))
        if dose.last_step is not None:
            # Without the time it was last seen a cycle cannot be continued.
            dose.cycle = _restore_cycle(raw.get("cycle"))
        return dose


def _restore_cycle(raw: object) -> DoseCycle | None:
    """Rebuild a running cycle, or None when any part of it is unusable."""
    if not isinstance(raw, Mapping):
        return None
    values = {item.name: _number(raw.get(item.name)) for item in fields(DoseCycle)}
    minute, initial, rate = values["minute_of_day"], values["initial"], values["rate"]
    peak, peak_at = values["peak"], values["peak_at"]
    opened_at, closed_at = values["opened_at"], values["closed_at"]
    open_seconds, evidence = values["open_seconds"], values["evidence"]
    if (
        minute is None
        or initial is None
        or rate is None
        or peak is None
        or peak_at is None
        or open_seconds is None
        or evidence is None
        or not 0 <= evidence <= 1
        or not 0 <= minute < 1440
        or not MIN_RATE_K_PER_MIN <= rate <= MAX_RATE_K_PER_MIN
        or open_seconds < 0
        # Exactly one of the two says which half of the cycle it is in.
        or (opened_at is None) == (closed_at is None)
    ):
        return None
    return DoseCycle(
        minute_of_day=int(minute),
        initial=initial,
        rate=rate,
        peak=peak,
        peak_at=peak_at,
        opened_at=opened_at,
        closed_at=closed_at,
        open_seconds=open_seconds,
        evidence=evidence,
    )
