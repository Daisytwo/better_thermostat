"""The learned heating time: how long a cycle heats and what it learns."""

from dataclasses import replace
import json

import pytest

from custom_components.better_thermostat.utils.calibration.heat_dose import (
    AIRING_LOSS_K,
    DEFAULT_RATE_K_PER_MIN,
    MAX_OPEN_S,
    AiringLoss,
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
    assert room.dose.airing is not None
    assert room.dose.airing.before == 19.6
    room = Room(19.6)
    room.step(target_temperature=19.0)
    opened = [
        room.step(room_temperature=round(19.6 - tenth / 10, 1))
        for tenth in range(1, 14)
        for _ in range(8)
    ]
    assert any(opened), "a slow fall is a room that needs heat"
    assert room.dose.airing is None


def _air(room: Room, *, minutes: int = 6, low: float = 16.0) -> None:
    """Open the window for a while and close it again."""
    for _ in range(minutes):
        room.step(window_open=True, room_temperature=low)
    room.step(window_open=False)


def _recover(room: Room, temperature: float, minutes: int = 60) -> None:
    """Let the walls warm the air for the hour a room gets."""
    for minute in range(minutes):
        room.step(
            room_temperature=temperature if minute >= 30 else min(18.0, temperature)
        )


def test_a_room_learns_how_much_airing_costs():
    """The next airing counts from what the last one really cost."""
    room = Room(20.0)
    room.step(target_temperature=17.0)
    _air(room)
    _recover(room, 19.7)
    assert list(room.dose.airings) == [AiringLoss(MORNING, 0.3)]
    learned = room.dose.airing_loss_at(MORNING)
    assert 0.3 < learned < AIRING_LOSS_K
    room.step(room_temperature=20.0)
    _air(room)
    room.step(target_temperature=21.0)
    assert _cycle(room).initial == pytest.approx(20.0 - learned)


def test_airings_are_learned_by_time_of_day():
    """After the morning heating the air cools further than in the evening."""
    dose = HeatDose()
    dose.airings.extend([AiringLoss(MORNING, 1.4), AiringLoss(EVENING, 0.2)] * 3)
    assert dose.airing_loss_at(MORNING) > 1.2
    assert dose.airing_loss_at(EVENING) < 0.4


def test_a_room_warmer_than_before_lost_nothing():
    """Sun on the window is no negative loss, and a storm has a limit."""
    for after, loss in ((20.8, 0.0), (17.0, 2.0)):
        room = Room(20.0)
        room.step(target_temperature=15.0)
        _air(room)
        _recover(room, after)
        assert [seen.loss for seen in room.dose.airings] == [loss]


def test_an_airing_that_was_not_left_alone_teaches_nothing():
    """A pause, a gap or another controller in the hour after it hide its cost."""
    paused = Room(20.0)
    paused.step(target_temperature=17.0)
    _air(paused)
    paused.step(learning_paused=True)
    paused.step(learning_paused=False)
    unwatched = Room(20.0)
    unwatched.step(target_temperature=17.0)
    _air(unwatched)
    unwatched.inp = replace(unwatched.inp, now=unwatched.inp.now + 1200)
    boosted = Room(20.0)
    boosted.step(target_temperature=17.0)
    _air(boosted)
    boosted.dose.bypass(boosted.inp.now + 60, MORNING, 18.0, heating=False)
    for room in (paused, unwatched, boosted):
        _recover(room, 19.7, minutes=90)
        assert room.dose.airing is None
        assert not room.dose.airings


def test_a_room_that_heats_after_airing_learns_from_that_as_well():
    """What the radiator did not bring came from the walls."""
    room = Room(20.0)
    room.step(target_temperature=17.0)
    _air(room)
    room.step(target_temperature=21.0)
    room.minutes_open()
    delivered = _cycle(room).delivered()
    for minute in range(90):
        room.step(room_temperature=21.0 if minute >= 15 else 20.0)
    (seen,) = room.dose.airings
    assert seen.loss == pytest.approx(20.0 - (21.0 - delivered), abs=0.01)
    assert seen.weight == 0.5
    assert room.dose.airing is None


def test_two_cycles_after_one_airing_teach_nothing_about_it():
    """Heat of the first is still on its way when the second begins."""
    room = Room(20.0)
    room.step(target_temperature=17.0)
    _air(room)
    room.step(target_temperature=20.0)
    room.minutes_open()
    for _ in range(25):
        room.step(room_temperature=19.0)
    room.step(target_temperature=23.0)
    room.minutes_open()
    _recover(room, 22.0, minutes=90)
    assert not room.dose.airings


def test_an_airing_during_a_cycle_teaches_nothing():
    """The radiator was hot already, and nobody knows how much of it stayed."""
    room = Room()
    room.step()
    room.step()
    _air(room)
    room.minutes_open()
    _recover(room, 21.0, minutes=90)
    assert not room.dose.airings


def test_a_cycle_cut_short_after_an_airing_teaches_nothing():
    """Switched off half way, neither the heating nor the airing can be told."""
    room = Room(20.0)
    room.step(target_temperature=17.0)
    _air(room)
    room.step(target_temperature=21.0)
    room.step(heating_allowed=False)
    _recover(room, 19.7, minutes=90)
    assert room.dose.airing is None
    assert not room.dose.airings


def test_a_fall_without_a_contact_is_not_learned_from():
    """The end of a shower looks the same and says nothing about airing."""
    room = Room(24.0)
    room.step(target_temperature=17.0)
    room.step(room_temperature=22.0)
    _recover(room, 21.5, minutes=65)
    assert room.dose.airing is None
    assert not room.dose.airings


def test_a_long_airing_costs_at_least_what_is_assumed():
    """The walls have cooled as well, whatever short airings have taught."""
    room = Room(20.0)
    room.dose.airings.extend([AiringLoss(MORNING, 0.0)] * 6)
    room.step(target_temperature=17.0)
    _air(room, minutes=40)
    room.step(target_temperature=21.0)
    assert _cycle(room).initial == pytest.approx(20.0 - AIRING_LOSS_K)
    room.step(target_temperature=17.0)
    _recover(room, 19.0, minutes=90)
    assert len(room.dose.airings) == 6


def test_forgetting_drops_what_was_learned_and_goes_on():
    """A reset in the middle of a cycle does not leave the valve open."""
    room = Room()
    room.dose.observations.append(Observation(MORNING, 0.12))
    room.dose.airings.append(AiringLoss(MORNING, 0.2))
    room.step()
    room.dose.forget()
    assert room.dose.learned == ((), ())
    assert room.dose.phase is DosePhase.HEATING


def test_an_airing_survives_a_restart():
    """The hour goes on, and so does what was learned."""
    room = Room(20.0)
    room.dose.airings.append(AiringLoss(EVENING, 0.4))
    room.step(target_temperature=17.0)
    _air(room)
    stored = json.loads(json.dumps(room.dose.export()))
    assert HeatDose.restore(stored).export() == stored
    room.dose = HeatDose.restore(stored)
    _recover(room, 19.7)
    assert list(room.dose.airings) == [
        AiringLoss(EVENING, 0.4),
        AiringLoss(MORNING, 0.3),
    ]


@pytest.mark.parametrize(
    "airing",
    [
        None,
        {"before": 20.0},
        {"minute_of_day": 360, "before": 20.0, "began": 9.0, "ended": 2.0},
        {"minute_of_day": 1500, "before": 20.0, "began": 1.0, "ended": 2.0},
    ],
)
def test_a_damaged_airing_is_dropped(airing):
    """Unusable parts go, the rest of the store stays."""
    dose = HeatDose.restore(
        {
            "last_step": 5.0,
            "airing": airing,
            "airings": [
                [360, 0.4, 0.5],
                [360, 0.4],
                "x",
                [360, 5.0, 1.0],
                [1500, 0.4, 1.0],
                [360, None, 1.0],
                [360, 0.4, 0],
            ],
        }
    )
    assert dose.airing is None
    assert list(dose.airings) == [AiringLoss(360, 0.4, 0.5)]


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
        "learned_airings": 0,
        "airing_loss_kelvin": AIRING_LOSS_K,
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


def test_a_store_without_airings_keeps_the_learned_rates():
    """The first version stored the airing flat and had nothing learned of it."""
    dose = HeatDose.restore(
        {
            "observations": [[330, 0.14, 1.0], [1110, 0.12, 1.0]],
            "cycle": {
                "minute_of_day": 1110,
                "initial": 19.0,
                "rate": 0.14,
                "peak": 19.0,
                "peak_at": 50.0,
                "opened_at": 50.0,
                "closed_at": None,
                "open_seconds": 0.0,
                "evidence": 1.0,
            },
            "last_step": 100.0,
            "airing_from": 20.0,
            "airing_ended": 40.0,
        }
    )
    assert [seen.rate for seen in dose.observations] == [0.14, 0.12]
    assert dose.phase is DosePhase.HEATING
    assert dose.airing is None
    assert dose.airing_loss_at(MORNING) == AIRING_LOSS_K
