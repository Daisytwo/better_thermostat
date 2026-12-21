"""The learned heating time: how long a cycle heats and what it learns."""

from dataclasses import replace
import json

import pytest

from custom_components.better_thermostat.utils.calibration.heat_dose import (
    AIRING_LOSS_K,
    DEFAULT_RATE_K_PER_MIN,
    MAX_OPEN_S,
    DoseCycle,
    DoseInput,
    DosePhase,
    HeatDose,
    Observation,
)

MORNING = 6 * 60
EVENING = 18 * 60 + 30


def _cycle(room: Room) -> DoseCycle:
    cycle = room.dose.cycle
    assert cycle is not None
    return cycle


class Room:
    """Drive one room minute by minute and note when the valve moves."""

    def __init__(self, temperature: float = 19.0, minute: int = MORNING) -> None:
        self.dose = HeatDose()
        self.inp = DoseInput(
            now=1_000_000.0,
            minute_of_day=minute,
            room_temperature=temperature,
            target_temperature=21.0,
            tolerance=0.5,
        )

    def step(self, **changes) -> bool:
        """Advance one minute with what changed in the room."""
        self.inp = replace(self.inp, now=self.inp.now + 60, **changes)
        return self.dose.step(self.inp)

    def minutes_open(self, limit: int = 60) -> int:
        """Heat until the cycle closes the valve and return the minutes."""
        for minute in range(limit):
            if not self.step():
                return minute
        raise AssertionError("the valve never closed")

    def coast(self, peak: float, minutes: int = 61) -> None:
        """Rise to ``peak`` after the valve has closed and stay there."""
        for minute in range(minutes):
            self.step(room_temperature=peak if minute >= 15 else 20.0)


def test_heats_for_the_minutes_the_missing_degrees_need():
    """Two missing degrees at the default rate take 13.3 minutes."""
    room = Room()
    assert room.step() is True
    assert room.dose.seconds_until_close(room.inp.now, 21.0) == pytest.approx(
        2 / DEFAULT_RATE_K_PER_MIN * 60
    )
    assert room.minutes_open() == 13
    assert room.dose.phase is DosePhase.COASTING
    assert room.dose.seconds_until_close(room.inp.now, 21.0) is None


def test_stays_shut_below_the_target_while_the_heat_is_on_its_way():
    """The room is a degree short for an hour and the valve stays closed."""
    room = Room()
    room.step()
    room.minutes_open()
    assert not any(room.step(room_temperature=20.0) for _ in range(19))


def test_learns_the_whole_rise_per_open_minute():
    """The next cycle of the same hour is sized by what this one was worth."""
    room = Room()
    room.step()
    opened = room.minutes_open() + 1
    room.coast(20.6)
    (seen,) = room.dose.observations
    assert seen == Observation(MORNING, round(1.6 / opened, 4), 1.0)
    assert seen.rate < room.dose.rate_at(MORNING) < DEFAULT_RATE_K_PER_MIN


def test_a_cycle_that_falls_short_hands_over_to_the_next():
    """The next cycle tops up; the short one is not taken as a whole rise."""
    room = Room()
    room.step()
    room.minutes_open()
    opened = False
    for minute in range(60):
        opened = room.step(room_temperature=20.2 if minute >= 15 else 19.8)
        if opened:
            break
    assert opened
    assert not room.dose.observations
    assert _cycle(room).evidence == pytest.approx(0.3)
    assert 20.2 < _cycle(room).initial < 20.5


def test_a_lower_target_does_not_spoil_the_measurement():
    """A schedule that ends the comfort time during the coast changes nothing."""
    room = Room()
    room.step()
    room.minutes_open()
    room.step(target_temperature=19.0)
    room.coast(20.6)
    assert len(room.dose.observations) == 1


def test_mornings_and_evenings_are_learned_apart():
    """An evening says nothing about the morning and does not age it."""
    dose = HeatDose()
    dose.observations.extend([Observation(MORNING, 0.1)] * 4)
    before = dose.rate_at(MORNING)
    dose.observations.extend([Observation(EVENING, 0.2)] * 4)
    assert dose.rate_at(MORNING) == pytest.approx(before, abs=1e-3)
    assert dose.rate_at(EVENING) > 0.18
    # Midnight is no border.
    dose.observations.append(Observation(23 * 60 + 50, 0.3))
    assert dose.rate_at(10) > dose.rate_at(3 * 60)


def test_closes_when_the_room_reaches_the_target_early():
    """Sun or another heater can be faster than the plan."""
    room = Room()
    room.step()
    assert room.step(room_temperature=21.0) is False


def test_a_target_lowered_while_heating_closes_the_valve():
    """What is already in the radiator covers the lower target."""
    room = Room()
    room.step()
    assert room.step(target_temperature=19.0) is False


def test_a_target_raised_shortly_after_closing_resumes_the_same_cycle():
    """The rise stays one rise, counted from where it began."""
    room = Room(18.4)
    room.step(target_temperature=19.0)
    first = room.minutes_open()
    assert room.step(target_temperature=21.0) is True
    second = room.minutes_open()
    assert first + second + 1 == pytest.approx(2.6 / DEFAULT_RATE_K_PER_MIN, abs=2)
    assert _cycle(room).initial == 18.4


def test_a_target_raised_late_counts_in_the_heat_still_coming():
    """The new cycle starts above the reading and weighs less."""
    room = Room(18.4)
    room.step(target_temperature=19.0)
    room.minutes_open()
    for _ in range(21):
        room.step(room_temperature=18.8)
    assert room.step(target_temperature=21.0) is True
    assert 18.8 < _cycle(room).initial < 19.0
    assert _cycle(room).evidence == pytest.approx(0.3)


def test_a_small_raise_during_the_coast_waits():
    """Less than the tolerance is not worth another opening."""
    room = Room()
    room.step()
    room.minutes_open()
    assert room.step(target_temperature=21.4) is False


def test_the_longest_opening_is_followed_by_a_look_at_the_room():
    """A room far below the target heats in stages."""
    room = Room(14.0)
    room.step()
    assert room.minutes_open() + 1 == MAX_OPEN_S / 60
    assert not any(room.step(room_temperature=15.0) for _ in range(19))
    assert any(room.step(room_temperature=16.0) for _ in range(3))


def test_the_tolerance_decides_when_a_cycle_starts():
    """Inside the band nothing happens; a zero tolerance still has one."""
    assert Room(20.6).step() is False
    assert Room(20.4).step() is True
    assert Room(20.8).step(tolerance=0.0) is False
    assert Room(20.6).step(tolerance=0.0) is True


def test_airing_waits_for_the_walls_to_warm_the_air():
    """The cold air after airing is not the temperature of the room."""
    room = Room(19.6)
    room.step(target_temperature=19.0)
    for _ in range(6):
        assert room.step(window_open=True, room_temperature=16.0) is False
    assert room.step(window_open=False, room_temperature=16.5) is False
    # A comfort time right after counts from the recovered room.
    assert room.step(target_temperature=21.0) is True
    assert _cycle(room).initial == pytest.approx(19.6 - AIRING_LOSS_K)
    assert _cycle(room).evidence == pytest.approx(0.3)


def test_a_window_open_for_long_leaves_a_cold_room():
    """An hour after airing the reading counts as it is."""
    room = Room(19.6)
    room.step(target_temperature=19.0)
    room.step(window_open=True, room_temperature=16.0)
    room.step(window_open=False)
    assert not any(room.step() for _ in range(58))
    assert any(room.step() for _ in range(3))
    assert _cycle(room).initial == 16.0


def test_a_rapid_drop_counts_as_airing_without_a_contact():
    """A bathroom window has no sensor, and the room still recovers."""
    room = Room(19.6)
    room.step(target_temperature=19.0)
    assert room.step(room_temperature=18.2) is False
    assert room.step(room_temperature=17.0) is False
    assert room.dose.airing_from == 19.6
    room = Room(19.6)
    room.step(target_temperature=19.0)
    opened = [
        room.step(room_temperature=round(19.6 - tenth / 10, 1))
        for tenth in range(1, 14)
        for _ in range(8)
    ]
    assert any(opened), "a slow fall is a room that needs heat"
    assert room.dose.airing_from is None


def test_opening_the_window_ends_heating_and_spoils_the_measurement():
    """The cycle closes, teaches nothing, and finishes its dose later."""
    room = Room()
    room.step()
    room.step()
    assert room.step(window_open=True) is False
    assert room.dose.phase is DosePhase.COASTING
    assert room.step(window_open=True) is False
    assert room.step(window_open=False) is True
    room.minutes_open()
    room.coast(21.0)
    assert not room.dose.observations


def test_no_heat_demand_closes_the_valve():
    """Switched off or summer: whatever the room temperature says."""
    room = Room()
    assert room.step(heating_allowed=False) is False
    room.step(heating_allowed=True)
    assert room.step(heating_allowed=False) is False
    assert _cycle(room).evidence == 0


def test_a_pause_holds_what_was_learned():
    """Cycles that touch a learning pause heat as usual and teach nothing."""
    room = Room()
    room.step(learning_paused=True)
    room.minutes_open()
    room.step(learning_paused=False)
    room.coast(20.6)
    room_paused_later = Room()
    room_paused_later.step()
    room_paused_later.minutes_open()
    room_paused_later.step(learning_paused=True)
    room_paused_later.coast(20.6)
    assert not room.dose.observations
    assert not room_paused_later.dose.observations


def test_no_hot_water_teaches_nothing():
    """A boiler that is off would otherwise double the next opening."""
    room = Room()
    room.step()
    room.minutes_open()
    for _ in range(61):
        room.step(room_temperature=19.1)
    assert not room.dose.observations


@pytest.mark.parametrize(
    ("missing", "minutes", "weight"), [(0.8, 6, 1.0), (0.6, 5, 0.833), (0.31, 3, 0.5)]
)
def test_a_short_cycle_counts_for_less(missing, minutes, weight):
    """A room rarely more than a degree short still learns something."""
    room = Room(21.0 - missing)
    room.step(tolerance=0.3)
    # The room is watched once a minute here, so an opening ends on a full one.
    assert room.minutes_open() + 1 == minutes
    room.coast(21.0)
    assert [seen.weight for seen in room.dose.observations] == [weight]


def test_an_opening_of_two_minutes_teaches_nothing():
    """The radiator has barely filled when the target is reached that early."""
    room = Room()
    room.step()
    room.step()
    assert room.step(room_temperature=21.0) is False
    room.coast(21.0)
    assert not room.dose.observations


def test_one_strange_cycle_moves_the_rate_by_a_bounded_step():
    """A rise far beyond the estimate is taken as 1.6 times the estimate."""
    room = Room()
    room.step()
    room.minutes_open()
    room.coast(26.0)
    assert room.dose.observations[0].rate == pytest.approx(DEFAULT_RATE_K_PER_MIN * 1.6)


def test_the_coast_ends_once_the_room_turns():
    """A fall from the peak ends the wait, but not in the first minutes."""
    room = Room()
    room.step()
    room.minutes_open()
    for _ in range(10):
        room.step(room_temperature=20.8)
    room.step(room_temperature=20.6)
    assert room.dose.phase is DosePhase.COASTING
    for _ in range(10):
        room.step()
    assert room.dose.phase is DosePhase.IDLE


def test_a_flat_room_ends_the_coast_after_half_an_hour():
    """A silent battery sensor gets half an hour before it counts as flat."""
    room = Room()
    room.step()
    room.minutes_open()
    for _ in range(30):
        room.step(room_temperature=20.9)
    assert room.dose.phase is DosePhase.COASTING
    room.step(room_temperature=20.9)
    assert room.dose.phase is DosePhase.IDLE
    assert len(room.dose.observations) == 1


def test_a_room_that_does_not_rise_heats_again():
    """Without any rise after twenty minutes the room gets another cycle."""
    room = Room()
    room.step()
    room.minutes_open()
    assert not any(room.step() for _ in range(19))
    assert room.step() is True
    assert not room.dose.observations


def test_boost_is_counted_and_not_learned():
    """After boost the next cycle knows the radiator is hot."""
    room = Room()
    dose, now = room.dose, room.inp.now
    for minute in range(1, 15):
        dose.bypass(now + minute * 60, MORNING, 19.0, heating=True)
    assert dose.phase is DosePhase.HEATING
    dose.bypass(now + 15 * 60, MORNING, 20.0, heating=False)
    assert dose.phase is DosePhase.COASTING
    room.inp = replace(room.inp, now=now + 15 * 60)
    assert room.step(room_temperature=20.0) is False
    room.coast(21.2)
    assert not dose.observations


def test_a_lost_room_sensor_closes_the_running_cycle():
    """Without a temperature there is no start to count a rise from."""
    room = Room()
    room.step()
    room.dose.bypass(room.inp.now + 60, MORNING, None, heating=False)
    assert room.dose.phase is DosePhase.COASTING
    fresh = HeatDose()
    fresh.bypass(1.0, MORNING, None, heating=True)
    assert fresh.phase is DosePhase.IDLE


def test_an_unwatched_stretch_teaches_nothing():
    """A gap leaves the cycle running; a long one or a set-back clock ends it."""
    room = Room()
    room.step()
    room.inp = replace(room.inp, now=room.inp.now + 1200)
    room.step()
    assert _cycle(room).evidence == 0
    room.inp = replace(room.inp, now=room.inp.now + 10_000)
    room.step(room_temperature=20.9)
    assert room.dose.phase is DosePhase.IDLE
    room = Room()
    room.step()
    room.inp = replace(room.inp, now=room.inp.now - 3600)
    room.step(room_temperature=20.9)
    assert room.dose.phase is DosePhase.IDLE


def test_a_restart_continues_the_cycle_and_keeps_what_was_learned():
    """The time Home Assistant was away counts towards the opening."""
    room = Room()
    room.dose.observations.append(Observation(MORNING, 0.12))
    room.step()
    room.step()
    before = room.dose.seconds_until_close(room.inp.now, 21.0)
    assert before is not None
    stored = json.loads(json.dumps(room.dose.export()))
    assert HeatDose.restore(stored).export() == stored
    room.dose = HeatDose.restore(stored)
    room.inp = replace(room.inp, now=room.inp.now + 120)
    assert room.step() is True
    assert room.dose.seconds_until_close(room.inp.now, 21.0) == pytest.approx(
        before - 180
    )
    assert list(room.dose.observations) == [Observation(MORNING, 0.12)]


def test_damaged_storage_costs_only_the_damaged_part():
    """An unusable entry is dropped, the rest is kept."""
    dose = HeatDose.restore(
        {
            "observations": [
                [360, 0.12, 1.0],
                [360, 0.12],
                "x",
                [1500, 0.12, 1.0],
                [360, float("nan"), 1.0],
                [360, 0.12, True],
                [360, 9.0, 1.0],
                [360, 0.12, 0],
            ],
            "last_step": 5.0,
            "cycle": {"rate": 0.1},
        }
    )
    assert list(dose.observations) == [Observation(360, 0.12, 1.0)]
    assert dose.cycle is None
    assert HeatDose.restore(None).in_use is False
    assert not HeatDose.restore({"observations": 3}).observations


@pytest.mark.parametrize(
    "damage",
    [
        {"minute_of_day": 2000},
        {"rate": 0},
        {"open_seconds": -1},
        {"evidence": 2},
        {"opened_at": None},
        {"closed_at": 1.0},
        {"peak_at": "soon"},
    ],
)
def test_an_implausible_running_cycle_is_not_continued(damage):
    """A cycle that cannot be true starts over instead of holding the valve."""
    room = Room()
    room.step()
    stored = room.dose.export()
    assert HeatDose.restore(stored).phase is DosePhase.HEATING
    cycle = stored["cycle"]
    assert isinstance(cycle, dict)
    stored["cycle"] = {**cycle, **damage}
    assert HeatDose.restore(stored).phase is DosePhase.IDLE


def test_diagnostics_describe_the_cycle():
    """The plan is shown while heating, what was done afterwards."""
    room = Room()
    assert room.dose.diagnostics(MORNING, 21.0) == {
        "phase": "idle",
        "learned_cycles": 0,
        "rise_kelvin_per_minute": DEFAULT_RATE_K_PER_MIN,
    }
    room.step()
    shown = room.dose.diagnostics(MORNING, 21.0)
    assert (shown["phase"], shown["planned_minutes"]) == ("heating", 13.3)
    assert shown["start_temperature"] == 19.0
    room.minutes_open()
    shown = room.dose.diagnostics(MORNING, 21.0)
    assert (shown["phase"], shown["planned_minutes"]) == ("coasting", 14.0)


def test_a_cycle_at_its_edges():
    """No missing degrees need no time, and a closed valve stays counted."""
    cycle = DoseCycle(
        minute_of_day=MORNING, initial=21.5, rate=0.1, peak=21.5, peak_at=0.0
    )
    assert cycle.planned(21.0) == 0.0
    assert cycle.on_its_way(100.0) == 0.0
    cycle.open_valve(0.0)
    cycle.close_valve(300.0)
    assert cycle.open_for(900.0) == 300.0
    assert cycle.on_its_way(300.0) == pytest.approx(0.1 * 5 * 0.6)


def test_a_gap_without_a_cycle_only_forgets_the_readings():
    """Nothing runs, so nothing is lost but the airing reference."""
    room = Room(21.0)
    room.step()
    room.inp = replace(room.inp, now=room.inp.now + 1800)
    assert room.step() is False
    assert room.dose.cycle is None
    assert HeatDose.restore({"last_step": 1.0, "cycle": [1, 2]}).cycle is None
