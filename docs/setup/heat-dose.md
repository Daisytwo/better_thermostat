---
title: Learned heating time
description: Heat by time instead of by temperature, so the residual heat of the radiator no longer overshoots the target.
---

## Auf Deutsch

### Wofür

Viele Heizkörperthermostate kennen praktisch nur auf und zu. Der Heizkörper heizt nach dem Schließen noch lange nach, bei einem Raumsensor mit wenigen Meldungen oft mehr als ein Grad. Wer nach der Raumtemperatur regelt, schließt deshalb zu spät, und die Restwärme landet über dem Ziel.

**Lernende Heizdauer** regelt nach Zeit. Ein Heizvorgang öffnet das Ventil so viele Minuten, wie die fehlenden Grad brauchen, schließt es und wartet, bis der Raum nicht mehr steigt. Den ganzen Anstieg samt Restwärme geteilt durch die Minuten mit offenem Ventil merkt sich der Modus als Wert dieses Raums, getrennt nach Tageszeit.

### Einrichten

1. **Einstellungen → Geräte & Dienste → Better Thermostat → Konfigurieren**.
2. Kalibrierungsart **Zieltemperaturbasiert** oder **Versatzbasiert**, Kalibrierungsmodus **Lernende Heizdauer**, speichern.
3. Automationen, die in diesem Raum die Heizung selbst früher abschalten, ausschalten. Sie würden gegen den Modus arbeiten.

### Wie er entscheidet

- Ein Heizvorgang beginnt, wenn der Raum mehr als die Toleranz, mindestens 0,3 K, unter dem Ziel liegt. Er dauert so lange, wie die fehlenden Grad bei der gelernten Rate brauchen, mindestens 2 und höchstens 30 Minuten. Erreicht der Raum das Ziel früher, schließt das Ventil sofort.
- Danach bleibt das Ventil zu, auch unter dem Ziel. Der Vorgang endet frühestens nach 20 Minuten: wenn der Raum 0,15 K fällt, eine halbe Stunde nicht weiter steigt oder spätestens nach einer Stunde.
- Hebt der Zeitplan das Ziel in den ersten 20 Minuten, verlängert sich derselbe Vorgang. Später beginnt ein neuer, der die noch kommende Restwärme abzieht. Fehlt nach dem Ende noch mehr als die Toleranz, heizt ein kurzer Vorgang nach.
- Senkt der Zeitplan das Ziel, wird die Messung nicht verworfen. Morgens und abends werden getrennt gelernt.
- Gelernt wird aus Vorgängen ab 3 Minuten. Unter 6 Minuten zählen sie anteilig weniger.
- Bei geschlossenem Ventil bleibt der gesendete Sollwert stehen, solange der neue um weniger als 1 K abweicht. Das spart Funkbefehle und Batterie.
- Bis etwas gelernt ist, gilt 0,15 K pro Minute. Ein einzelner Vorgang verschiebt den Wert höchstens um den Faktor 1,6.

### Lüften und Sonderfälle

- Nach dem Lüften erwärmen die Wände die Luft wieder. Eine Stunde lang zählt der Raum deshalb nur so viel kälter als vor dem Lüften, wie er es nach der Erholung noch ist. Diesen Wert lernt jeder Raum selbst, getrennt nach Tageszeit, aus jeder Lüftung mit Fensterkontakt. Wurde danach geheizt, zieht er ab, was der Heizkörper gebracht hat, und die Lüftung zählt halb. Bis dahin gilt 1 K.
- Ein Fensterkontakt oder ein Sturz um 0,7 K in zehn Minuten gilt als Lüften. Ohne Kontakt wird daraus nichts gelernt, denn das Ende einer Dusche sieht genauso aus. Nach mehr als 30 Minuten Lüften gilt mindestens 1 K.
- Heizvorgänge mit so geschätztem Start zählen beim Lernen zu 30 %.
- Bei offenem Fenster, ohne Heizbedarf oder im Modus „Aus“ bleibt das Ventil zu, und der laufende Vorgang lehrt nichts.
- **Boost** heizt ohne Pause. Der Modus zählt die Zeit mit, damit danach nicht zu früh nachgeheizt wird, lernt aber nichts daraus.
- Ohne Raumsensor regelt das Toleranzband wie in den anderen Modi.
- **Lernen pausieren** und **Geräte freigeben** halten das Gelernte fest. **Heizleistung zurücksetzen** löscht auch die gelernten Heizraten und Lüftungen.
- Ein Neustart setzt den laufenden Vorgang fort. Die Zeit, in der Home Assistant aus war, zählt mit.
- Der Überhitzungsschutz greift in diesem Modus nicht, er wird nicht gebraucht.

### Was das Attribut `heat_dose` zeigt

| Feld | Bedeutung |
| --- | --- |
| `phase` | `idle` wartet, `heating` Ventil offen, `coasting` Restwärme kommt an, `bypassed` ein anderer Regler hat übernommen |
| `learned_cycles` | Anzahl gelernter Vorgänge, höchstens 24 |
| `rise_kelvin_per_minute` | Anstieg pro Minute offenem Ventil, der für diese Tageszeit gilt |
| `learned_airings` | Anzahl gelernter Lüftungen, höchstens 24 |
| `airing_loss_kelvin` | wie viel dem Raum eine Stunde nach dem Lüften zu dieser Tageszeit fehlt |
| `start_temperature` | Temperatur, von der der laufende Vorgang aus zählt |
| `planned_minutes` | geplante Heizdauer, nach dem Schließen die tatsächliche |

## In English

**Learned Heating Time** opens the valve for the minutes the missing degrees need, closes it while the room is still below the target and waits until the rise ends. It learns the whole rise, residual heat included, per minute of open valve and per time of day. It suits TRVs that behave as open or shut. Select **Target Temperature Based** or **Offset Based** and the calibration mode **Learned Heating Time**, and switch off automations that close the heating early in that room.

A cycle starts when the room is more than the tolerance, at least 0.3 K, below the target. It heats for 2 to 30 minutes, then keeps the valve shut for 20 to 60 minutes until the room stops rising. A target raised within 20 minutes extends the same cycle; later a new cycle counts in the heat still on its way. After airing, detected by a contact or by a fall of 0.7 K within ten minutes, the room counts for an hour as only as much below its earlier temperature as it still is once the walls have warmed the air. Each room learns that amount by time of day from every airing a contact saw. Where one heating cycle followed, what the radiator brought is taken off and the airing counts half. Until then it is 1 K. Cycles started in that hour count 30 % when learning. Cycles from 3 minutes on are learned from, those under 6 minutes for proportionally less. While the valve is shut the TRV is set to its lowest setpoint, usually 5 °C, so it cannot open by itself. That is also what its display shows, so set the room temperature in Home Assistant. If Home Assistant fails meanwhile, the room stays unheated down to that temperature. With **Offset Based** the offset keeps the valve shut by 1 K instead and is sent again only once it changes by 1 K. Boost heats without a break and teaches nothing. Without a room sensor the tolerance band takes over. Learning pauses, released devices and the heating power reset behave as in the other modes. The `heat_dose` attribute shows the phase, the learned rate and the running plan.
