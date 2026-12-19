# Adaptive thermal learning — development log

- Inspected feature head 03248a85 against ac48278f. Found a standalone
  learner and five tests, with no dispatcher, store or Home Assistant wiring.
- Selected an opt-in advanced switch under MPC v2. Only a single,
  directly controlled valve provides an unambiguous applied input.
  Keep group dispatch, setpoint adapters and existing entries unchanged.
- Plan to exercise the real controller, store round trips, sensor failures,
  ventilation and synthetic heating histories before opening the PR.
- Connected the switch, controller command history, live diagnostics, and
  optional profile data in the existing MPC v2 store. Added English and German
  setup and options labels. Installed locked dependencies with Python 3.14.10.
- The standalone history initially misclassified a one-second jump as airing.
  Required at least 30 seconds of evidence. All five original examples passed.
- Home Assistant fixtures needed local asyncio sockets. Re-ran outside the
  restricted sandbox. The first 26 targeted tests passed. Repository checks
  exposed missing locale keys, frozen options, a naming violation and the new
  module's coverage floor. Updated catalogs and schema expectations.
- In the initial two-hour RC2 simulation the cold room ended at 20.72 °C
  against a 21 °C target. Suppressed extra closure at −5 °C and below and
  spaced new early closures 45 minutes apart. Replayed −5, 5 and 12 °C.
  All 258 focused tests then passed, including options, translations and
  the new closed-loop scenarios.
- Verified branch bases on GitHub. The fork lacked the required PR base,
  so develop was created at ac48278f. Master still pointed to ac48278f.
- Built the documentation with Astro. All internal links across 46 pages
  validated. Ruff, Pyrefly, YAML lint and the naming and budget checks passed.

## Two-hour closed-loop simulation

The standard RC2 plant starts at 20.6 °C with a 55 °C radiator, 60% applied
opening and a 21 °C target. Both controllers receive the simulated valve
position each minute. The adaptive controller starts with five observations,
0.45 K rise and ten minutes to peak. Separate history tests train from zero.

| Outdoor °C | MPC peak °C | Adaptive peak °C | Adaptive final °C |
| ---: | ---: | ---: | ---: |
| −5 | 21.021 | 21.021 | 21.021 |
| 5 | 21.083 | 21.004 | 20.948 |
| 12 | 21.246 | 21.198 | 21.012 |

Reproduce with `uv run pytest tests/benchmark/tests/test_adaptive_heating.py tests/unit/mpc_v2/test_adaptive.py`.
The simulated results describe this plant only. No physical TRV was connected.

## Full suite verification

The first complete run had 18,870 passes, two skips and 19 failures.
Seventeen involved contact event handling. Read the committed contact
region directly so a worker can process its own closure independently.
The other two exercised the stored-key contract and telemetry inventory.
Kept the legacy golden payload byte-identical, explicitly tested the optional
field, copied nested profile data and included the new diagnostic in the
recorder exclusion check. All 127 tests in the five affected suites passed.

Final verification of code revision 39d96ab0 on Home Assistant 2026.12.0
and Python 3.14.10 covered the entire suite in eight pytest groups.
18,890 passed, zero failed, two skipped (retired naming backlog and
no user-specified replay sequence). Combined line and branch coverage
reached 98.74% overall and 100% for adaptive_thermal.py, including all
48 branches. All 127 module floors passed. The run reported dependency
warnings and numerical warnings from deliberate non-finite QP inputs.

## Thermostats without writable valves

- Extended the single-device learner to target-temperature and offset control.
  Read-only position, heating action and confirmed setpoint evidence stay
  separate from the optimiser's applied valve input. Unconfirmed targets and
  ambiguous readings cannot start a coast. Setpoint estimates get a 0.4 K cap.
- Replayed three heating cycles for each feedback source and checked the
  resulting setpoint and offset commands. The first 59 focused tests passed.
  Updated the configuration help and installation instructions for all three
  control methods.
- Synced the feature branch with 20dd48d7 after PR #1 was merged on GitHub.
  Retained the separate indirect profiles, the five-cycle threshold and
  the half-degree demand band. The thermostat's own grid now preserves
  that separation on a zero request. A change in feedback source cancels
  incomplete evidence while retaining the early-cutoff cooldown.
- The additional standalone trace dropped 0.9 K in five minutes between
  heating cycles, which triggered ventilation detection. Added gradual
  cooling to exercise normal operation and verified ventilation separately.
- Final verification of c052bc7c included five-cycle histories for each
  indirect feedback source and Home Assistant setup with a setpoint-only
  helper, an offset thermostat and a directly controlled valve. All eight
  pytest groups passed with 18,903 successes and two conditional skips.
  Combined coverage was 98.74% overall and 100% in the learner (56 branches).
  All 127 coverage floors, Ruff, Pyrefly and documentation link checks passed.
  Physical thermostats were not available for testing.
