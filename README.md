# Lieferando für Home Assistant

Eigene Integration, die Lieferando-Bestellungen in Home Assistant bringt.
Es gibt keine offizielle Kunden-API. Die Integration nutzt die Schnittstelle,
mit der auch die Lieferando-Website den Foodtracker füllt (Details in [API.md](API.md)).
Ersatzweise liest sie die Bestellbestätigungen aus dem Postfach.

## Zwei Modi

| | **Live (Lieferando-Konto)** – empfohlen | **E-Mail (IMAP)** |
|---|---|---|
| Neue Bestellung erkannt | ✅ (alle 5 min, während einer Bestellung alle 30 s) | ✅ (jede Minute) |
| Live-Status („Wird zubereitet“, „Unterwegs“ …) | ✅ Originaltexte der App | ❌ |
| Ankunftszeit (ETA) | ✅ | ❌ (nur fester Zeitraum) |
| Geliefert / storniert | ✅ automatisch | über Zeitablauf, Button oder Dienst |
| Kurier auf der Karte | ⚠️ vorbereitet, Format noch ungeprüft | ❌ |
| Einrichtung | Refresh-Token einmal kopieren | App-Passwort |

## Entities

Gerät **Lieferando** mit (deutsche IDs bei deutscher Systemsprache):

| Entity | Inhalt |
|---|---|
| `sensor.lieferando_status` | `Keine Bestellung` / `Unterwegs` / `Geliefert` / `Storniert`. Attribute: Restaurant, Artikel, Beträge, Tracking-Link, Live-Felder |
| `sensor.lieferando_live_status` | *Live:* Text wie in der App, z. B. „Dein Essen ist unterwegs“. Attribute: Detailtext, ETA-Text, Rohstatus, Verspätung |
| `sensor.lieferando_ankunft` | *Live:* erwartete Ankunft (Zeitstempel) |
| `device_tracker.lieferando_kurier` | *Live:* Kurierposition, sobald Lieferando sie liefert |
| `binary_sensor.lieferando_bestellung_unterwegs` | an, solange die Bestellung läuft |
| `sensor.lieferando_restaurant` | mit Logo |
| `sensor.lieferando_bestellnummer`, `…_artikel`, `…_betrag`, `…_bestellt_um`, `…_geliefert_um` | Details |
| `sensor.lieferando_bestellungen_diesen_monat`, `…_ausgaben_diesen_monat` | Statistik |
| `event.lieferando_bestellung` | `order_placed`, `status_changed`, `order_delivered`, `order_cancelled` |
| Buttons | „Als geliefert markieren“, „Postfach jetzt prüfen“ |
| Dienst `lieferando.mark_delivered` | Lieferung manuell bestätigen |

Bus-Events: `lieferando_order_placed`, `lieferando_status_changed`,
`lieferando_order_delivered`, `lieferando_order_cancelled`. Sie enthalten
`restaurant`, `items`, `total`, `order_number`, `tracking_url`, `status`,
`status_text`, `sub_status_text`, `eta`, `eta_text`.

## Installation

1. `custom_components/lieferando` nach `/config/custom_components/` kopieren
   (oder dieses Repo in HACS als Custom Repository hinzufügen) und HA neu starten.
2. **Einstellungen → Geräte & Dienste → Integration hinzufügen → Lieferando**.

### Live-Modus einrichten
1. lieferando.de in einem **privaten Fenster** öffnen und anmelden.
2. Entwicklerkonsole öffnen (Chrome/Mac: ⌥⌘J) und ausführen:
   ```js
   copy(JSON.parse(localStorage.getItem('oidc.user:https://auth.lieferando.de:consumer_web_je')).refresh_token)
   ```
3. Den kopierten Wert in Home Assistant einfügen.
4. Das private Fenster **schließen, ohne dich abzumelden**. Abmelden würde den Token ungültig machen.

Die Integration erneuert den Token danach selbst. Läuft er ab, meldet
Home Assistant „Neu verbinden“; dann die Schritte wiederholen.

### E-Mail-Modus einrichten
Gmail: App-Passwort erstellen (<https://myaccount.google.com/apppasswords>),
Server `imap.gmail.com`, Port `993`, Ordner `INBOX`, Absender `no-reply@lieferando.de`.

## Beispiel-Automationen

```yaml
# Push bei jedem Statuswechsel, mit Tracking-Link
triggers:
  - trigger: event
    event_type: lieferando_status_changed
actions:
  - action: notify.mobile_app_iphone
    data:
      title: "🛵 {{ trigger.event.data.status_text }}"
      message: >-
        {{ trigger.event.data.sub_status_text }}
        {% if trigger.event.data.eta_text %}– {{ trigger.event.data.eta_text }}{% endif %}
      data:
        url: "{{ trigger.event.data.tracking_url }}"
```

```yaml
# Flurlicht an, wenn das Essen in 3 Minuten da ist
triggers:
  - trigger: template
    value_template: >-
      {{ states('sensor.lieferando_ankunft') not in ['unknown','unavailable']
         and (as_datetime(states('sensor.lieferando_ankunft')) - now()).total_seconds() < 180 }}
actions:
  - action: light.turn_on
    target:
      entity_id: light.flur
```

```yaml
# Klingel während einer Bestellung = geliefert
# (Restaurant-eigene Fahrer melden die Lieferung oft nicht)
triggers:
  - trigger: state
    entity_id: binary_sensor.stuttgart_klingelaktion
    to: "on"
conditions:
  - condition: state
    entity_id: binary_sensor.lieferando_bestellung_unterwegs
    state: "on"
actions:
  - action: lieferando.mark_delivered
```

```yaml
# Freitag 19 Uhr: "Pizza wie immer?" mit Link zum Nochmal-Bestellen
triggers:
  - trigger: time
    at: "19:00:00"
conditions:
  - condition: time
    weekday: [fri]
actions:
  - action: lieferando.prepare_reorder
    response_variable: reorder
  - action: notify.mobile_app_iphone
    data:
      title: "🍕 Wieder {{ reorder.restaurant }}?"
      message: >-
        {{ reorder.items }}{% if reorder.unavailable_items %} – {{ reorder.unavailable_items }} Artikel nicht verfügbar{% endif %}
      data:
        url: "{{ reorder.basket_url or reorder.reorder_url }}"
```

## Bekannte Grenzen

- Inoffizielle API: Lieferando kann sie jederzeit ändern oder Server-Anfragen sperren.
- Die Kurierposition ist vorbereitet, aber noch nicht mit einer echten Fahrt geprüft.
  Bitte bei der nächsten Lieferando-Fahrer-Bestellung Debug-Logging aktivieren:
  ```yaml
  logger:
    logs:
      custom_components.lieferando: debug
  ```
- Statuswerte während einer laufenden Bestellung sind noch nicht vollständig
  bekannt. Die Anzeigetexte kommen aber direkt von Lieferando.

## Entwicklung

```bash
pip install pytest-homeassistant-custom-component
pytest
```

> Inoffizielles Projekt, nicht mit Lieferando / Just Eat Takeaway.com verbunden.

Das Icon im Ordner `brand/` ist das Haus-Symbol von Just Eat Takeaway.com (Quelle: Simple Icons) und wird nur zur Kennzeichnung des Dienstes verwendet; die Marke gehört Just Eat Takeaway.com.
