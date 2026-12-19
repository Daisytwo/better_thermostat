"""Experimental residual heat learner for Better Thermostat MPC v2."""
from dataclasses import dataclass, field
from math import isfinite

@dataclass
class Profile:
    rise: float = 0.0
    minutes: float = 0.0
    samples: int = 0

    def learn(self, rise, minutes):
        a = 1.0 / min(self.samples + 1, 8)
        self.rise += a * (min(2.0, max(0.0, rise)) - self.rise)
        self.minutes += a * (minutes - self.minutes)
        self.samples += 1

@dataclass
class ATL:
    normal: Profile = field(default_factory=Profile)
    ventilated: Profile = field(default_factory=Profile)
    last: float | None = None
    valve: float | None = None
    window: bool = False
    closed_window: float | None = None
    cycle: tuple | None = None
    heated_since: float | None = None

    def step(self, inp, now: float, baseline: int | None) -> int | None:
        """Observe confirmed valve feedback; never increase baseline."""
        t, v = inp.room_temperature, inp.applied_valve_percent
        valid = all(isfinite(x) for x in (now, t, inp.target_temperature, inp.max_opening_percent))
        valid = valid and v is not None and isfinite(v) and 0 <= v <= 100
        if inp.window_open:
            self.window = True
            self.closed_window = None
        elif self.window:
            self.window = False
            self.closed_window = now if isfinite(now) else None
        gap = self.last is not None and not 0 < now - self.last <= 600
        self.last = now if isfinite(now) else None
        if not valid or gap or inp.window_open or not inp.heating_allowed or inp.learning_paused or inp.room_temperature_from_trvs:
            self.cycle = self.heated_since = self.valve = None
            return baseline
        recent = self.closed_window is not None and 0 <= now - self.closed_window <= 3600
        profile = self.ventilated if recent else self.normal
        if v >= 20:
            if self.heated_since is None:
                self.heated_since = now
        elif v > 0:
            self.heated_since = None
        if v == 0 and self.valve is not None and self.valve >= 20 and self.heated_since is not None and now - self.heated_since >= 300:
            self.cycle = (now, t, t, now, inp.target_temperature, recent)
        if v == 0:
            self.heated_since = None
        if self.cycle is not None:
            start, initial, peak, peak_at, target, was_recent = self.cycle
            if v != 0 or abs(target - inp.target_temperature) > .05 or recent != was_recent or abs(t - peak) > 3:
                self.cycle = None
            else:
                if t > peak + .02:
                    peak, peak_at = t, now
                self.cycle = (start, initial, peak, peak_at, target, was_recent)
                elapsed = now - start
                if elapsed >= 600 and now - peak_at >= 600 and elapsed <= 3600:
                    profile.learn(peak - initial, (peak_at - start) / 60)
                    self.cycle = None
                elif elapsed > 3600:
                    self.cycle = None
        self.valve = v
        if baseline is None or profile.samples < 3 or inp.target_temperature - t > 1:
            return baseline
        if v >= 20 or self.cycle is not None:
            remaining = 1.0 if self.cycle is None else max(0.0, 1 - (now-self.cycle[0])/max(60,profile.minutes*60))
            if t + min(0.8, profile.rise * 0.7 * remaining) >= inp.target_temperature:
                return 0
        return baseline
