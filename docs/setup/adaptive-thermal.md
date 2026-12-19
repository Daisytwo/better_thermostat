---
title: Adaptive residual heat control (MPC v2)
description: Install the experimental branch, enable learning and inspect the two residual heat profiles.
---

## Installation auf Deutsch

1. Sichere die Home-Assistant-Konfiguration einschließlich der bisherigen Integration. Verwende Home Assistant ab 2026.11.0. Lade den [Feature-Branch als ZIP](https://github.com/Daisytwo/better_thermostat/archive/refs/heads/feature/adaptive-thermal-learning.zip) und entpacke ihn.
2. Ersetze den Ordner `/config/custom_components/better_thermostat` durch den gleichnamigen Ordner aus `custom_components` im Archiv. Die Datei `manifest.json` muss direkt darin liegen. Starte Home Assistant neu. Ein HACS-Update kann die Testversion überschreiben.
3. Öffne **Einstellungen → Geräte & Dienste → Better Thermostat**. Füge bei Bedarf die Integration hinzu oder öffne **Konfigurieren**. Wähle einen separaten Raumtemperatursensor und ein einzelnes Thermostat mit einstellbarer Zieltemperatur. Ein Außensensor oder eine Wetterentität und Fensterkontakte sind empfehlenswert.
4. Wähle für ein normales Thermostat **Zieltemperaturbasiert**. Bei Geräten mit beschreibbarem Kalibrierungsversatz ist auch **Versatzbasiert** möglich. Für ein direkt steuerbares Ventil bleibt **Direkte Ventilsteuerung** verfügbar. Wähle anschließend **(KI) MPC v2 (QP + Kalman, experimentell)**. Aktiviere **Adaptive Restwärmeregelung (MPC v2)** und speichere. Ohne diese Auswahl bleibt das bisherige Verhalten erhalten. Bei Gruppen bleibt der Zusatz inaktiv.
5. Prüfe unter **Entwicklerwerkzeuge → Zustände** an der Klimaentität das Attribut `mpc_v2_adaptive`. Nach fünf vollständigen Messungen je Profil kann der Regler die Heizanforderung früher reduzieren. Bei direkter Ventilsteuerung reichen drei. Das Profil `ventilated` gilt eine Stunde nach dem Lüften. Das Attribut erscheint nur bei aktiver MPC-v2-Ausgabe. Unter `evidence` siehst du die verwendete Rückmeldung. Ohne Ventildaten nutzt die Regelung den Heizstatus oder schätzt die Heizanforderung aus bestätigter Zieltemperatur und Gerätetemperatur. Bei unklarer Rückmeldung pausiert das Lernen.
6. Zum Abschalten entferne den Haken. Für einen vollständigen Rückbau stelle die gesicherte Version wieder her und starte Home Assistant neu.

## Installation in English

1. Back up your Home Assistant configuration and existing integration. Use Home Assistant 2026.11.0 or later. Extract the [feature branch ZIP](https://github.com/Daisytwo/better_thermostat/archive/refs/heads/feature/adaptive-thermal-learning.zip).
2. Replace `/config/custom_components/better_thermostat` with the matching folder from the archive's `custom_components` directory. Check that it directly contains `manifest.json`. Restart Home Assistant. A HACS update may overwrite the test build.
3. In **Settings → Devices & services**, add Better Thermostat or select **Configure**. Use one thermostat with a writable target temperature and a separate room sensor. An outdoor sensor or weather entity and window contacts are recommended.
4. In advanced settings select **Target Temperature Based** for a standard thermostat, **Offset Based** for a device with a writable calibration offset or **Direct Valve Based** for a writable valve. Choose **(AI) MPC v2 (QP + Kalman, experimental)** and **Adaptive residual heat control (MPC v2)**. Save. The switch defaults to off. Groups continue using standard MPC v2.
5. Inspect the climate entity in **Developer tools → States**. Turn the option off to return to standard control. Restore your backup and restart Home Assistant to roll back the build.

## How to read the result

The live climate attribute `mpc_v2_adaptive` appears when the eligible controller produces a command. It is excluded from recorder history. The integration saves all four profiles with the existing MPC v2 state. A restart discards incomplete observations and ventilation timers.

| Field | Meaning / Bedeutung |
| --- | --- |
| `evidence` | `valve` position / Ventilstellung, `hvac_action` heating status / Heizstatus, `inactive` outside heating mode / kein Heizbetrieb, `setpoint` estimated demand / geschätzte Heizanforderung |
| `profile` | `normal` or `ventilated` / Normalbetrieb oder nach dem Lüften |
| `samples` | Completed observations in this profile / Abgeschlossene Messungen |
| `rise_kelvin` | Mean rise after closure / Mittlerer Temperaturanstieg nach Ventilschluss |
| `minutes` | Mean time to peak / Mittlere Nachheizzeit bis zum Maximum |
| `predicted_rise_kelvin` | Remaining rise credited this cycle / Aktuell angerechnete Restwärme |
| `status` | `learning` lernt, `ready` bereit, `coasting` nutzt Restwärme, `rapid_drop` Temperatursturz, `paused` pausiert |

## Learning and safeguards

- Heating must be observed for at least five minutes before it stops. Valve feedback qualifies at 20% or more followed by zero. A successful direct write can supply feedback. With indirect control the learner first checks a reported position, then a heating or idle action. If neither is reported, it compares the confirmed setpoint with the thermostat reading. Pending writes and differences under 0.5 K make that estimate ambiguous. A change of feedback source discards incomplete evidence. The peak must remain unbeaten for ten minutes. Reopening ends observation. Rises above 2 K and cycles longer than an hour are discarded. Rooms with continuous low flow may collect few samples.
- The first eight observations use an arithmetic mean. Thereafter each new observation carries one eighth of the weight. Direct control needs three samples per profile. Indirect control has separate normal and ventilation profiles and needs five samples per profile.
- A closed window or door after a detected opening selects the ventilation profile for one hour. A fall of at least 0.8 K over 30 seconds to five minutes also suggests ventilation. This heuristic can mistake sensor changes for airing. Only configured contacts enforce the existing window pause.
- The controller credits 70% of the learned rise, at most 0.8 K (35% and at most 0.4 K for indirect control). After closure this credit declines linearly over the learned time to peak. Outdoor temperatures from −5 to 10 °C scale it from zero to full credit. Missing outdoor data leaves the credit unchanged and MPC uses its 10 °C fallback.
- The extension can only reduce the MPC command to zero. On ordinary thermostats this lowers the device target or adjusts its offset while keeping the room target unchanged. The thermostat operates its own valve. A new early closure has a 45-minute cooldown. A room more than 1 K below target, paused learning, sensor fallback, missing feedback or a gap over ten minutes leaves the decision to MPC. The existing heat and window gates take priority.
- This is experimental. Keep the TRV's frost protection enabled and monitor comfort during initial operation. The simulations use synthetic data and do not establish energy savings.
