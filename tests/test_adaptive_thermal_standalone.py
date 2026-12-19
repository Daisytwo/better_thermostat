import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

path = (
    Path(__file__).resolve().parents[1]
    / "custom_components/better_thermostat/utils/calibration/adaptive_thermal.py"
)
spec = importlib.util.spec_from_file_location("atl_standalone", path)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
ATL = module.ATL


def inp(t=20, v=50, window=False, **kw):
    d = {
        "room_temperature": t,
        "adaptive_indirect": False,
        "indirect_source": "setpoint",
        "indirect_heat_requested": None,
        "outdoor_temperature": None,
        "applied_valve_percent": v,
        "window_open": window,
        "target_temperature": 21,
        "max_opening_percent": 100,
        "heating_allowed": True,
        "learning_paused": False,
        "room_temperature_from_trvs": False,
    }
    d.update(kw)
    return SimpleNamespace(**d)


class Tests(unittest.TestCase):
    def test_learn(self):
        a = ATL()
        for start in (0, 1800, 3600):
            for dt, t, v in [
                (0, 20, 50),
                (300, 20.2, 50),
                (600, 20.3, 0),
                (900, 20.8, 0),
                (1200, 20.9, 0),
                (1500, 20.9, 0),
                (1800, 20.9, 0),
            ]:
                a.step(inp(t, v), start + dt + start // 1800, 50)
        self.assertEqual(a.normal.samples, 3)
        self.assertAlmostEqual(a.normal.rise, 0.6)
        self.assertEqual(a.step(inp(20.7), 5703, 50), 0)

    def test_window_aborts(self):
        a = ATL()
        a.step(inp(), 0, 50)
        a.step(inp(), 300, 50)
        a.step(inp(v=0), 600, 50)
        a.step(inp(window=True, v=0), 900, None)
        self.assertIsNone(a.cycle)
        a.step(inp(v=0), 1200, 50)
        self.assertEqual(a.closed_window, 1200)
        self.assertEqual(a.normal.samples, 0)

    def test_invalid_and_paused(self):
        a = ATL()
        self.assertEqual(a.step(inp(float("nan")), 0, 35), 35)
        self.assertIsNone(a.step(inp(learning_paused=True), 300, None))

    def test_cold_room(self):
        a = ATL()
        a.normal.samples = 10
        a.normal.rise = 2
        self.assertEqual(a.step(inp(18), 0, 100), 100)

    def test_ventilated_profile(self):
        a = ATL()
        a.step(inp(window=True, v=0), 0, None)
        for dt, t, v in [
            (300, 19, 50),
            (600, 19.5, 50),
            (900, 20, 0),
            (1200, 20.3, 0),
            (1500, 20.3, 0),
            (1800, 20.3, 0),
        ]:
            a.step(inp(t, v), dt, 50)
        self.assertEqual(a.ventilated.samples, 1)
        self.assertEqual(a.normal.samples, 0)


class IndirectTests(unittest.TestCase):
    def test_learns_without_valve_feedback(self):
        a = ATL()
        for start in range(0, 5 * 2400, 2400):
            for dt, t, demand in [
                (0, 20, True),
                (300, 20.2, True),
                (600, 20.3, False),
                (900, 20.8, False),
                (1200, 20.9, False),
                (1500, 20.9, False),
                (1800, 20.9, False),
                # Gradual cooling between cycles avoids simulating a window opening.
                (2100, 20.45, False),
            ]:
                a.step(
                    inp(
                        t, None, adaptive_indirect=True, indirect_heat_requested=demand
                    ),
                    start + dt,
                    50,
                )
        self.assertEqual(a.indirect_normal.samples, 5)
        self.assertEqual(a.normal.samples, 0)
        self.assertAlmostEqual(a.indirect_normal.rise, 0.6)
        self.assertEqual(ATL.restore(a.export()).indirect_normal.samples, 5)
        self.assertEqual(
            a.step(
                inp(20.85, None, adaptive_indirect=True, indirect_heat_requested=True),
                12000,
                50,
            ),
            0,
        )

    def test_missing_demand_falls_back(self):
        a = ATL()
        a.indirect_normal.samples = 10
        a.indirect_normal.rise = 1
        self.assertEqual(
            a.step(
                inp(20.9, None, adaptive_indirect=True, indirect_heat_requested=None),
                0,
                40,
            ),
            40,
        )


if __name__ == "__main__":
    unittest.main()
