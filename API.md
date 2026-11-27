# Lieferando-Kunden-API (inoffiziell, reverse-engineered)

Stand: 27.11.2026, ermittelt durch Mitlesen des Webfrontends `www.lieferando.de`
(Seite `/foodtracker/{orderId}`, Next.js-App „consumer-web“). Es gibt keine
offizielle Dokumentation; alles hier kann sich ohne Vorwarnung ändern.

## Überblick

| Zweck | Host |
|---|---|
| Login / Tokens (OIDC) | `https://auth.lieferando.de` (Issuer `https://auth.jet-external.com`) |
| Kundendaten, Bestellungen | `https://rest.api.eu-central-1.production.jet-external.com` |
| BFF der Website (Cloudflare-geschützt, **nicht nutzen**) | `https://cw-api.takeaway.com` |
| Courier-Tracker der Website (Konfig-Wert `foodTrackerAPIUrl`) | `https://tracker-api.scoober.com/v1/trackings` (für Bestell-IDs → 404) |

Konfiguration der Website steht in `window.__NEXT_DATA__.props.appProps.clientConfig`
(u. a. `jeBackendUrls.eu`, `oneAppServiceUrls.authServiceUrl`).

## Authentifizierung

- OpenID Connect, öffentlicher Client **`consumer_web_je`** (ohne Secret), PKCE S256.
- Discovery: `https://auth.lieferando.de/.well-known/openid-configuration`
- `authorization_endpoint`: `https://auth.lieferando.de/connect/authorize`
- `token_endpoint`: `https://auth.lieferando.de/connect/token`
- Scopes der Website: `openid profile mobile_scope offline_access` (Token enthält zusätzlich `jet:internal`).
- Grant-Typen laut Discovery u. a.: `authorization_code`, `refresh_token`, `otp_email`, `passwordless_email`, `device_code`.
- Access-Token ca. **1 Stunde** gültig, Refresh-Token über `offline_access`.
- Die Website legt die Tokens in `localStorage["oidc.user:https://auth.lieferando.de:consumer_web_je"]`
  (`access_token`, `refresh_token`, `expires_at`, …) und zusätzlich in den Cookies `je-at` / `je-rt` ab.

### Token erneuern

```http
POST https://auth.lieferando.de/connect/token
Content-Type: application/x-www-form-urlencoded

grant_type=refresh_token&client_id=consumer_web_je&refresh_token=<RT>
```

Antwort: `access_token`, `expires_in`, ggf. neuer `refresh_token`. Ob Refresh-Tokens
rotieren (einmalig gültig sind), ist nicht verifiziert. Die Integration speichert
deshalb jeden neuen Token sofort. Damit sich Browser und Home Assistant keinen
Token teilen, sollte er aus einer eigenen (privaten) Browsersitzung stammen.

### Warum kein eigener Login-Flow in Home Assistant?

Ein Authorization-Code-Flow mit eigenem PKCE und dem Redirect
`https://www.lieferando.de/signin-oidc?returnUrl=…` funktioniert grundsätzlich.
Die Callback-Seite der Website verarbeitet den Code aber sofort und leitet weiter,
sodass er sich nicht in Home Assistant übernehmen lässt. Andere Redirect-URIs für
`consumer_web_je` sind nicht bekannt. Ein möglicher nächster Schritt wäre der Grant
`otp_email` (Code per Mail), dessen Request-Format noch zu ermitteln ist.

## Endpunkte

Alle mit `Authorization: Bearer <access_token>` und `Accept: application/json`.
Tenant für Deutschland: `de`. Ohne Token → `401`.

### Bestellliste
`GET /consumer/me/orders/de?limit=20`

```jsonc
{
  "consumerId": "…",
  "tenant": "de",
  "orders": [ /* wie Bestelldetails, neueste zuerst */ ],
  "_pagination": { "count": 20, "token": "…", "links": { "next": { "href": "…" } } }
}
```

### Bestelldetails
`GET /consumer/me/orders/de/{orderId}`

`orderId` = das Token aus dem Foodtracker-Link (`/foodtracker/{orderId}`, 22 Zeichen).
Wichtige Felder:

| Feld | Bedeutung |
|---|---|
| `id`, `friendlyId` | Tracking-ID, Bestellnummer (z. B. `4F68XX`) |
| `information.createdAt`, `.serviceType`, `.isAsap` | Bestellzeit, `Delivery`/`Collection` |
| `restaurant.displayName`, `.contactNumber`, `.seoName`, `.postalAddress`, `.images.thumbnail.uri`, `.capabilities.driverTracking.isCapable` | Restaurant |
| `basket.summary.items[] {name, quantity, price}`, `basket.total` | Warenkorb |
| `payment.totals {subtotal, fees, vouchers, discounts, tips, totalPaid, totalToPay}`, `payment.payments[].displayName` | Beträge, Zahlart |
| `status.value` | z. B. `Completed` (weitere Werte während einer Bestellung, noch nicht vollständig erfasst) |
| `status.isActive`, `.isDelayed`, `.currentDueDate`, `.initialDueDate`, `.estimatedCompletion`, `.estimatedCompletionInMinutes`, `.finishedAt`, `.history[]`, `.upcoming[]` | Status, Zeiten |
| `consumer.deliveryAddress.location {latitude, longitude}` | Lieferadresse |

### Live-Tracking
`GET /consumer/me/orders/de/{orderId}/tracking`, **Header `Accept-Version: 2019-05`** (ohne → `400 UnsupportedVersion`).

```jsonc
{
  "id": "…",
  "annotations": {
    "primaryStatus": { "displayText": "Bestellung geliefert" },
    "subStatus":     { "displayText": "Danke für deine Bestellung bei Lieferando 🧡" },
    "eta":           { "displayText": "So 22 Nov., 16:39" },
    "progressStep": null, "tagline": null
  },
  "fulfillment": { "type": "delivery", "courier": { "isTrackable": false }, "carrier": null, "isPooled": false },
  "tracking": { "status": "Completed", "isActive": false, "etaUtc": "2026-11-22T15:39:…Z", "lastDeliveryUpdateAt": null }
}
```

Die `displayText`-Werte sind genau die Texte, die App und Website anzeigen (deutsch über `Accept-Language: de-DE`).

### Route / Kurier
`GET /consumer/me/orders/{orderId}/route` (ohne Tenant!) → bei abgeschlossenen
Bestellungen und Restaurants mit eigenem Fahrer `404`. Das Format bei aktiver
Lieferando-Fahrer-Lieferung ist **noch nicht verifiziert**. Die Integration sucht
tolerant nach `{latitude, longitude}` unter Schlüsseln wie `courier`/`driver`
und loggt die erste Antwort auf Debug-Level.

Die Website bekommt Live-Positionen zusätzlich per AWS-IoT-WebSocket
(Redux-State `afterOrder.iotCoreTracker`, `courier.courierLocation`). Das ist
noch nicht nachgebaut.

### Nochmal bestellen (Warenkorb aus alter Bestellung)
`POST /consumer/me/orders/de/{orderId}/newbasket`, Body `{}`, **Header `Accept-Tenant: de`**
(ohne → `400 InvalidCountryCode`; `X-Country-Code` ist per CORS gesperrt, serverseitig ungetestet).

Antwort `201`:
```jsonc
{ "basketId": "…25…", "menuId": "…", "restaurantId": "…", "restaurantSeoName": "cherry-restaurant-pizzeria",
  "serviceType": "Delivery", "tenant": "de", "basketState": "full", "unavailableProductIds": [] }
```
Legt nur einen Warenkorb an – nichts wird bestellt. Der Warenkorb hängt **nicht am Konto**:
die Website merkt sich die `basketId` in `localStorage["savedOrders"]` und zeigt ihn dann auf
`https://www.lieferando.de/speisekarte/{restaurantSeoName}`. Die App sieht ihn nicht.
Universal Links laut `https://www.lieferando.de/.well-known/apple-app-site-association`
(App-ID `4K4648G6X9.com.yourdelivery.lieferando`): u. a. `/speisekarte/{seo}?basket={basketId}#cart`
(Warenkorb in der App), `/foodtracker/{id}`, `/reorder?orderId=…`, `/reorder/{id}` (Just-Eat-Apps).
Links mit `?openOnWeb=true` sind ausgenommen. Achtung: Die HA-Companion-App öffnet Push-Links in
ihrem eigenen Browser – dann greift der Universal Link nicht. Die Integration nutzt `newbasket` deshalb vor allem
als Verfügbarkeitsprüfung (`basketState`, `unavailableProductIds`).

Basket-Client der Website (Chunk `99968-…`): `createBasket`, `getBasket`, `updateBasket`,
`patchBasket`, `joinBasket`, `leaveBasket`, `deleteParticipant`, `patchParticipantMe`.

### Statusverlauf (aus echter Bestellung, 27.11.2026)
`status.history[].value`: `AwaitingPayment` → `Processing` → `Accepted` → `OnItsWay` → `Completed`
Anzeigetexte dazu: „Zubereitung und Lieferung“ (Accepted, Schritt 2/3), „Bestellung wird geliefert – Dein:e Fahrer:in ist unterwegs zu dir“ (OnItsWay, weiterhin Schritt 2/3). Bei Restaurant-eigenen Fahrern kam `Completed` auch nach der tatsächlichen Lieferung nicht zeitnah – Lieferung dann manuell bzw. per Klingel-Automation bestätigen.
(`status.upcoming` zeigt den nächsten Schritt). `status.estimatedCompletion` ist ein Objekt
`{start, end}` (Zeitfenster), `annotations.progressStep` = `{currentStep, numberOfSteps}`.
Neue Bestellungen erscheinen in der Liste mit ca. 1–2 Minuten Verzögerung.
Bei Restaurants mit eigenem Fahrer: `restaurant.capabilities.driverTracking.isCapable = false`,
`fulfillment.courier.isTrackable = false`, `/route` → 404.

### Sonstiges (gesehen, nicht genutzt)
`/applications/international/consumer/me`, `/applications/international/consumer/me/address`,
`/consumers/de/memberships`, `/applications/loyalty/de/state`,
`/consumer/me/orders/de/marketing`, `/retail-media/display-ads/de/post-order/{orderId}`.

## Offene Punkte

- [ ] Alle `status.value`/`tracking.status`-Werte während einer laufenden Bestellung mitschreiben
- [ ] Format von `/route` bei Lieferando-Fahrern prüfen (Debug-Log)
- [ ] Prüfen, ob Refresh-Tokens rotieren und wie lange sie halten
- [ ] Prüfen, ob die API Server-Anfragen (ohne Browser) dauerhaft akzeptiert (Cloudflare)
- [ ] `otp_email`-Login für einen Login direkt in Home Assistant
