# Schnellstart mit dem ESPHome Device Builder

*English version: [quickstart_en.md](quickstart_en.md)*

Vom ESP-Board mit Optolink-Kopf zur Firmware mit den Datenpunkten deiner
Anlage, im ESPHome Device Builder. Die Anleitung behandelt, was bei vitohome
anders ist, und setzt voraus, dass du dich in ESPHome und Home Assistant
auskennst: Secrets anlegen, eine YAML importieren, flashen, das Gerät
aufnehmen und Dateien kopieren gehen wie bei jedem Gerät.

1. [Die Setup-Firmware erstellen](#1-die-setup-firmware-erstellen)
2. [Dem Link zum Katalog folgen](#2-dem-link-zum-katalog-folgen)
3. [Die Datenpunkte auswählen](#3-die-datenpunkte-auswählen)
4. [Die Auswahl neben die Geräte-YAML legen](#4-die-auswahl-neben-die-geräte-yaml-legen)
5. [Die endgültige Firmware bauen](#5-die-endgültige-firmware-bauen)

Der Builder braucht ESPHome 2026.12.0 oder neuer; ältere Versionen brechen
mit einer Meldung ab, die das sagt. Bevor du ein vorhandenes Gerät von einer
älteren ESPHome-Version aktualisierst, bring Home Assistant auf 2026.9.0 oder
neuer: Ältere Versionen entfernen alle Entitäten des Geräts und legen sie neu
an.

## 1. Die Setup-Firmware erstellen

Öffne den Katalog-Finder, <https://soulsolistice.github.io/esphome_vitohome/>
(die Seite ist englisch). Ohne Identifikation beginnst du bei **No
identification yet? Write the setup firmware**.

![Das Formular für die Setup-Firmware im Finder](img/quickstart/finder-setup-wizard.png)

- **Your unit** (deine Anlage): aus der Liste wählen, oder nach dem
  Produktnamen vom Kessel („Vitodens 300“) oder dem Regelungstyp vom
  Typenschild (HO1, KW2, ...) suchen. Mehrere Treffer sind kein Problem: Die
  Firmware bringt die Setup-Abfragen für jeden mit und nimmt nach der
  Identifikation die passende. Nur ein älteres Gas-Wandgerät mit Bedienteil
  BEM, BES oder BT2 braucht einen Klick auf **Mine is one of these**: Es
  spricht ein eigenes Protokoll. **I don't know** geht auch.
- **Protocol** ergibt sich aus der Anlage. Die meisten Vitotronic-Regelungen
  ab der Generation HC1/HC2/HO1 sprechen P300, ältere KW, die Gas-Wandgeräte
  mit VR20-Regelung GWG.
- **ESP board** und die beiden **Optolink-Pins**, an denen der Kopf hängt. Der
  Builder warnt beim Prüfen der Datei vor Strapping-Pins.

**Write the setup firmware**, dann die Datei herunterladen und die Checkliste
darunter lesen:

![Download und Checkliste](img/quickstart/finder-setup-download.png)

Die Datei nutzt vier Secrets: `wifi_ssid`, `wifi_password`,
`wifi_ap_password` (der Notfall-Hotspot) und `esphome-api` (der Schlüssel der
API-Verschlüsselung; die [ESPHome-Seite zur API](https://esphome.io/components/api/)
erzeugt einen). Leg die fehlenden an, importiere die Datei, installiere sie
und nimm das Gerät auf.

Der Builder meldet eventuell *Kein Board im Katalog stimmt mit
„${esp32_board}“ überein*. Seine Board-Liste liest keine Substitutionen; der
Build schon, und er funktioniert.

Damit die Firmware dir den Link aus Schritt 2 schicken kann: In der
ESPHome-Integration am Eintrag des Geräts **Konfigurieren** (das Zahnrad)
und in **Optionen** **Dem Gerät erlauben, Home-Assistant-Aktionen
auszuführen** anhaken. Das ist anfangs aus.

![Dem Gerät Home-Assistant-Aktionen erlauben](img/quickstart/ha-allow-actions-de.png)

## 2. Dem Link zum Katalog folgen

Etwa eine Minute nach dem Start hat die Firmware die Identifikation gelesen
und die Werte, die Vitosofts Anzeigeregeln prüfen: Anlagenschema, Heizkreise,
Solar, Erweiterungen. Den Finder-Link schickt sie als Benachrichtigung,
**Viessmann setup**, an die Benachrichtigungen von Home Assistant.

Verpasst, oder war die Option oben aus? Drück am Gerät die Taste **Send
finder link**, oder kopiere den Link aus seinem Sensor **Finder link**. Das
Geräte-Log hat ihn auch. Der Link einer Wärmepumpe kann die 255 Zeichen des
Sensors überschreiten; dann steht er nur im Log, in einer Zeile `Find the
matching datapoint catalog:` und nummerierten Zeilen `Setup values n/m:`.
Füge alle zusammen in das Feld **Log line from the hub** des Finders ein.

**Nach 90 Sekunden kein Link?** Das Log sagt es: Die Anlage spricht ein
anderes Protokoll. Setz `viessmann_protocol:` auf das nächste, das der Finder
nennt (meist `KW` nach `P300`), und installiere neu.

Nennt der Link genau einen Katalog, öffnet er gleich den Katalog-Editor.
Sonst bleibt der Finder offen und sagt, warum, etwa bei einem
Software-Index, den Vitosoft nicht kennt:

![Der Finder mit dem Link einer Anlage](img/quickstart/finder-match-de.png)

**Pick datapoints** führt zu Schritt 3.

## 3. Die Datenpunkte auswählen

Der Editor zeigt jeden Datenpunkt, den Vitosoft für deine Regelung kennt,
Hunderte. Die Bedienung ist englisch, die Namen der Datenpunkte kommen in der
Sprache des Katalogs.

![Der Katalog-Editor mit dem Setup-Bereich](img/quickstart/editor-setup-de.png)

- **Setup** zeigt, was die Firmware gelesen hat. Mit **Hide what this setup
  excludes** blendet der Editor aus, was deine Anlage nicht hat, etwa einen
  zweiten Heizkreis. **Settings of your heating** zeigt die Werte und lässt
  sie korrigieren.
- **Lang** wählt deutsche oder englische Namen. Home Assistant leitet die
  Entitäts-IDs daraus ab: Ein späterer Wechsel erzeugt neue Entitäten. Beim
  Umschalten im Editor bleiben Haken und Änderungen erhalten.
- **Tick a starter set** hakt an, was Vitosoft für die eigene Übersicht der
  Anlage liest, oder die gemessenen Temperaturen, wo es keine hat, und nichts,
  was schreibt. Von da aus weiter: suchen, Haken
  setzen und entfernen. Die Tags sind Vitosofts eigene Gruppen; anklicken, dann
  **Tick these**, nimmt eine ganze Gruppe. **Undo** nimmt die letzte Änderung
  an vielen Haken zurück. Auf einem kleinen Bildschirm stehen Tags, Setup und
  Sprache hinter **Filters and tools**.
- **Burner-control chip** ist gesetzt, wenn du über den Link kommst. Er
  bestimmt die Begleitdatei mit den Störungstexten deiner Anlage, siehe
  Schritt 4.
- Namen, Grenzen und Intervalle lassen sich in der Tabelle ändern, Grenzen nur
  enger stellen.

![Der Anfangssatz, angehakt](img/quickstart/editor-select-de.png)

Halte die Auswahl klein. Die Firmware fragt jede Entität darin ab, ob in Home
Assistant aktiviert oder nicht, über eine Verbindung mit 4800 Baud; ein
ganzer Katalog dehnt einen Abfragezyklus auf Minuten und kann einem kleinen
ESP den Speicher nehmen.

Zeilen mit **writes** (`number`, `select`, `switch`, `text`, `climate`,
`water_heater`, `button`) ändern Einstellungen in der Regelung. Lies zuerst
die Warnung oben in der [README](../README.md).

Mit einer `climate` in der Auswahl warnt ESPHome, dass mehrere Presets auf einem
Modus liegen, etwa `heat`. Das ist normal: die Warnung nennt das Preset, das ein
einfaches „Heizen“ aus Home Assistant setzt.

**Export Selected YAML** speichert die Auswahl als `vscotho1_72_selected.yaml`
(benannt nach deinem Katalog); **Preview / Copy YAML** zeigt denselben Text. Um
sie später zu ändern, öffne die Datei mit **Load local YAML** (auf einem kleinen
Bildschirm hinter **Filters and tools**): Der Editor hakt sie in ihrem Katalog an.
Eine von Hand geänderte Datei öffnet er so, wie sie ist, mit allem Ergänzten.

![Die exportierte Auswahl](img/quickstart/editor-export-de.png)

## 4. Die Auswahl neben die Geräte-YAML legen

Die Auswahl kommt als Datei neben die YAML des Geräts. Der Builder kann keine
Dateien hochladen; kopiere sie mit einer App, die in die Konfiguration von
Home Assistant schreibt: File editor, Studio Code Server, Samba share. Nimm
einen Unterordner im Ordner des Builders (`esphome`): Der Builder zeigt jede
YAML-Datei direkt in seinem Ordner als Gerät an, und eine Auswahl dort
erscheint als kaputtes Gerät.

```text
esphome/
├── viessmann-optolink.yaml           dein Gerät
└── catalogs/
    └── vscotho1_72_selected.yaml     die Auswahl
```

**Ohne weitere App** die Auswahl als Inline-Paket in die Geräte-YAML einfügen:
unter `packages:` → `catalog:`, um vier Leerzeichen eingerückt (markieren,
zweimal Tab). Ihre Listen `sensor:`, `select:` usw. werden mit denen des
Geräts zusammengeführt. Das validiert wie das Include, aber die Geräte-YAML
wächst um Hunderte Zeilen, und eine neue Auswahl heißt, den Block von Hand zu
ersetzen.

```yaml
packages:
  catalog:
    sensor:
      - platform: vitohome
        name: "Aussentemperatur"
        ...
```

**Störungstexte des Feuerungsautomaten.** Enthält die Auswahl Störungen des
Feuerungsautomaten (**GFA Fehler 01** bis **20**), öffnet **Fault texts for
chip ...** im Editor eine Begleitdatei mit den Texten deines Chips, dieselben
Störungen angehakt. Exportiere sie auch und speichere sie als
`catalogs/gfa/chip_24.yaml`. Sie erweitert diese Entitäten: Ohne sie lass sie
weg, und exportiere sie neu, wenn du andere anhakst.

## 5. Die endgültige Firmware bauen

Die Setup-Firmware endet mit einem auskommentierten `packages:`-Beispiel.
Ersetze es durch:

```yaml
packages:
  catalog: !include catalogs/vscotho1_72_selected.yaml
  # gfa: !include catalogs/gfa/chip_24.yaml   # nur mit der Fehlerhistorie
```

Validieren und über das Netzwerk installieren. Die Setup-Teile dürfen
bleiben; die Benachrichtigung kommt dann nach jedem Neustart wieder. Um das
abzustellen, lösch den Block `on_finder_link:` unter `vitohome:`; der Sensor
**Finder link** und die Taste **Send finder link** funktionieren ohne ihn.

## Wenn etwas nicht passt

| Was du siehst | Ursache |
|---|---|
| Nach 90 s kein Link | Anderes Protokoll: Schritt 2 |
| Keine Benachrichtigung | **Dem Gerät erlauben, Home-Assistant-Aktionen auszuführen** ist aus: Schritt 1, dann **Send finder link** |
| *Finder link* zeigt „Too long for this field“ | Der Link einer Wärmepumpe: aus dem Log kopieren, Schritt 2 |
| `Error including file ... No such file or directory` | Ordner- oder Dateiname weicht von der `!include`-Zeile ab |
| `Source for extension of ID 'gfa_fehler_01' was not found` | Die GFA-Begleitdatei erweitert eine Störung, die in der Auswahl fehlt: beide neu exportieren, Schritt 4 |
| Ein Wert ist falsch oder kommt nicht | Nicht jeder Datenpunkt antwortet auf jeder Firmware: entfernen, oder [melden](https://github.com/SoulSolistice/esphome_vitohome/issues) |
