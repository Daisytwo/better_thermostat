"""Estimate the remaining room temperature rise after heating stops."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from math import isfinite
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from .mpc_v2.io import MpcV2Input


class HeatingFeedback(NamedTuple):
    """Evidence for the learner only. Unknown or weak evidence breaks a cycle."""

    source: str
    heating: bool | None

    @classmethod
    def from_position(cls, position: float | None) -> HeatingFeedback:
        """Require a substantial opening before learning a subsequent closure."""
        if position is None or not 0 <= position <= 100 or 0 < position < 20:
            return cls("valve", None)
        return cls("valve", position > 0)


@dataclass
class Profile:
    """Running means with a minimum weight of one eighth per observation."""

    rise: float = 0.0
    minutes: float = 0.0
    samples: int = 0

    def learn(self, rise: float, minutes: float) -> None:
        """Blend a completed coast into this profile."""
        if not (0 <= rise <= 2 and 0 <= minutes <= 60):
            return
        weight = 1.0 / min(self.samples + 1, 8)
        self.rise += weight * (rise - self.rise)
        self.minutes += weight * (minutes - self.minutes)
        self.samples = min(self.samples + 1, 1_000_000)

    @classmethod
    def restore(cls, raw: object) -> Profile:
        """Reject a damaged profile independently of the other profile."""
        if isinstance(raw, dict):
            rise, minutes, samples = (
                raw.get(k) for k in ("rise", "minutes", "samples")
            )
            if (
                type(samples) is int
                and 0 <= samples <= 1_000_000
                and isinstance(rise, (float, int))
                and not isinstance(rise, bool)
                and 0 <= rise <= 2
                and isinstance(minutes, (float, int))
                and not isinstance(minutes, bool)
                and 0 <= minutes <= 60
            ):
                return cls(rise, minutes, samples)
        return cls()


@dataclass
class Coast:
    """One uninterrupted period of confirmed zero opening."""

    start: float
    initial: float
    peak: float
    peak_at: float


@dataclass
class ATL:
    """Per-controller learner. Only completed observations survive restarts."""

    normal: Profile = field(default_factory=Profile)
    ventilated: Profile = field(default_factory=Profile)
    indirect_normal: Profile = field(default_factory=Profile)
    indirect_ventilated: Profile = field(default_factory=Profile)
    indirect: bool = False
    source: str = "valve"
    last: float | None = None
    target: float | None = None
    window: bool = False
    closed_window: float | None = None
    cycle: Coast | None = None
    heated_since: float | None = None
    last_cutoff: float | None = None
    history: deque[tuple[float, float]] = field(default_factory=deque)
    recent: bool = False
    prediction: float = 0
    status: str = "idle"

    def export(self) -> dict[str, object]:
        """Return the direct and indirect profiles in JSON-compatible form."""
        return {
            "normal": asdict(self.normal),
            "ventilated": asdict(self.ventilated),
            "indirect_normal": asdict(self.indirect_normal),
            "indirect_ventilated": asdict(self.indirect_ventilated),
        }

    @classmethod
    def restore(cls, raw: object) -> ATL:
        """Rehydrate profiles with fresh runtime state."""
        if not isinstance(raw, dict):
            return cls()
        return cls(
            Profile.restore(raw.get("normal")),
            Profile.restore(raw.get("ventilated")),
            Profile.restore(raw.get("indirect_normal")),
            Profile.restore(raw.get("indirect_ventilated")),
        )

    def diagnostics(self) -> dict[str, object]:
        """Describe the active profile and latest control decision."""
        profile = self._profile(self.recent)
        return {
            "profile": "ventilated" if self.recent else "normal",
            "evidence": self.source,
            "samples": profile.samples,
            "rise_kelvin": round(profile.rise, 3),
            "minutes": round(profile.minutes, 2),
            "predicted_rise_kelvin": round(self.prediction, 3),
            "status": self.status,
        }

    def _profile(self, recent: bool) -> Profile:
        if self.indirect:
            return self.indirect_ventilated if recent else self.indirect_normal
        return self.ventilated if recent else self.normal

    def interrupt(self) -> None:
        """Discard incomplete evidence while retaining learned values."""
        self.cycle = None
        self.heated_since = None
        self.history.clear()
        self.status = "paused"
        self.prediction = 0

    def _rapid_drop(self, now: float, temperature: float) -> bool:
        # Keep a rolling five-minute reference even at high dispatch rates.
        while self.history and now - self.history[0][0] > 300:
            self.history.popleft()
        if not self.history or now - self.history[-1][0] >= 15:
            self.history.append((now, temperature))
        return (
            now - self.history[0][0] >= 30 and self.history[0][1] - temperature >= 0.8
        )

    def _observe(
        self, now: float, temperature: float, heating: bool, profile: Profile
    ) -> None:
        if heating:
            self.cycle = None
            if self.heated_since is None:
                self.heated_since = now
            return
        if self.heated_since is not None and now - self.heated_since >= 300:
            self.cycle = Coast(now, temperature, temperature, now)
        self.heated_since = None
        cycle = self.cycle
        if cycle is None:
            return
        if temperature > cycle.peak + 0.02:
            cycle.peak, cycle.peak_at = temperature, now
        rise = cycle.peak - cycle.initial
        if now - cycle.start > 3600 or rise > 2 or cycle.peak - temperature > 1:
            self.cycle = None
        elif now - cycle.peak_at >= 600:
            profile.learn(rise, (cycle.peak_at - cycle.start) / 60)
            self.cycle = None

    def step(self, inp: MpcV2Input, now: float, baseline: int | None) -> int | None:
        """Observe applied feedback and only ever reduce the bounded MPC command."""
        t = inp.room_temperature
        feedback = (
            HeatingFeedback(inp.indirect_source, inp.indirect_heat_requested)
            if inp.adaptive_indirect
            else HeatingFeedback.from_position(inp.applied_valve_percent)
        )
        if inp.adaptive_indirect != self.indirect or feedback.source != self.source:
            self.interrupt()
        self.indirect = inp.adaptive_indirect
        self.source = feedback.source
        heating = feedback.heating
        self.prediction = 0
        if inp.window_open:
            self.window = True
            self.closed_window = None
        elif self.window:
            self.window = False
            self.closed_window = now if isfinite(now) else None
        gap = self.last is not None and not 0 < now - self.last <= 600
        self.last = now if isfinite(now) else None
        if (
            gap
            or not isfinite(now)
            or not isfinite(t)
            or not isfinite(inp.target_temperature)
            or not 0 < inp.max_opening_percent <= 100
            or heating is None
            or baseline is None
            or inp.window_open
            or not inp.heating_allowed
            or inp.learning_paused
            or inp.room_temperature_from_trvs
        ):
            self.interrupt()
            return baseline

        if self._rapid_drop(now, t):
            self.closed_window = now
            self.interrupt()
            self.status = "rapid_drop"
            return baseline
        recent = (
            self.closed_window is not None and 0 <= now - self.closed_window <= 3600
        )
        if self.recent != recent or (
            self.target is not None and abs(self.target - inp.target_temperature) > 0.05
        ):
            self.interrupt()
        self.recent, self.target = recent, inp.target_temperature
        profile = self._profile(recent)
        self._observe(now, t, heating, profile)
        required = 5 if self.indirect else 3
        self.status = "learning" if profile.samples < required else "ready"
        if profile.samples < required or inp.target_temperature - t > 1:
            return baseline
        remaining = 1.0
        if self.cycle is not None:
            remaining = max(
                0.0, 1 - (now - self.cycle.start) / max(60, profile.minutes * 60)
            )
        elif not heating or (
            self.last_cutoff is not None and 0 <= now - self.last_cutoff < 2700
        ):
            return baseline
        # The MPC already accounts for outdoor losses. Discount residual heat
        # further in cold weather, never extrapolate above the learned rise.
        outdoor = inp.outdoor_temperature
        factor = 1.0
        if outdoor is not None and isfinite(outdoor):
            factor = min(1.0, max(0.0, (outdoor + 5) / 15))
        self.prediction = min(0.8, profile.rise * 0.7 * remaining * factor)
        if self.indirect:
            self.prediction = min(0.4, self.prediction * 0.5)
        if self.prediction > 0 and t + self.prediction >= inp.target_temperature:
            if heating and baseline > 0:
                self.last_cutoff = now
            self.status = "coasting"
            return 0
        return baseline
