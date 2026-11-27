"""Client für die (inoffizielle) Lieferando-Kunden-API.

Ermittelt durch Mitlesen des Lieferando-Webfrontends (Stand 11/2026), siehe API.md.
- Auth: OIDC bei auth.lieferando.de, öffentlicher Client "consumer_web_je",
  Refresh-Token (Scope offline_access), Access-Token ~1 h gültig.
- Daten: rest.api.eu-central-1.production.jet-external.com
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp

from .parser import LieferandoOrder, OrderItem

_LOGGER = logging.getLogger(__name__)

TOKEN_URL = "https://auth.lieferando.de/connect/token"
CLIENT_ID = "consumer_web_je"
API_BASE = "https://rest.api.eu-central-1.production.jet-external.com"
TENANT = "de"
TRACKING_API_VERSION = "2019-05"

BASE_HEADERS = {
    "Accept": "application/json",
    "Accept-Language": "de-DE",
    "Origin": "https://www.lieferando.de",
    "Referer": "https://www.lieferando.de/",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
}
TIMEOUT = aiohttp.ClientTimeout(total=20)


class LieferandoAuthError(Exception):
    """Refresh-Token ungültig/abgelaufen – neu anmelden."""


class LieferandoApiError(Exception):
    """Netzwerk-/Serverfehler."""


@dataclass
class TokenSet:
    """Aktuelle Tokens."""

    refresh_token: str
    access_token: str | None = None
    expires_at: datetime | None = None

    @property
    def valid(self) -> bool:
        return bool(
            self.access_token
            and self.expires_at
            and datetime.now(timezone.utc) < self.expires_at - timedelta(minutes=2)
        )


class LieferandoApi:
    """Dünner async-Client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        refresh_token: str,
        on_refresh_token: Callable[[str], Awaitable[None] | None] | None = None,
    ) -> None:
        self._session = session
        self.tokens = TokenSet(refresh_token=refresh_token.strip())
        self._on_refresh_token = on_refresh_token
        self.consumer_id: str | None = None

    # ------------------------------------------------------------------ Auth
    async def async_refresh(self) -> None:
        """Access-Token per Refresh-Token holen (rotiert ggf. den Refresh-Token)."""
        data = {
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": self.tokens.refresh_token,
        }
        try:
            async with self._session.post(
                TOKEN_URL, data=data, headers=BASE_HEADERS, timeout=TIMEOUT
            ) as resp:
                body = await _json(resp)
                if resp.status in (400, 401):
                    raise LieferandoAuthError(
                        (body or {}).get("error", f"HTTP {resp.status}")
                    )
                if resp.status != 200 or not body:
                    raise LieferandoApiError(f"Token-Endpunkt: HTTP {resp.status}")
        except aiohttp.ClientError as err:
            raise LieferandoApiError(str(err)) from err

        self.tokens.access_token = body["access_token"]
        self.tokens.expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=int(body.get("expires_in", 3600))
        )
        new_rt = body.get("refresh_token")
        if new_rt and new_rt != self.tokens.refresh_token:
            self.tokens.refresh_token = new_rt
            if self._on_refresh_token:
                result = self._on_refresh_token(new_rt)
                if result is not None:
                    await result

    async def _get(
        self, path: str, *, extra_headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None, allow_404: bool = False,
        method: str = "GET", json_body: Any = None,
    ) -> Any:
        if not self.tokens.valid:
            await self.async_refresh()
        for attempt in (1, 2):
            headers = {
                **BASE_HEADERS,
                "Authorization": f"Bearer {self.tokens.access_token}",
                **(extra_headers or {}),
            }
            try:
                async with self._session.request(
                    method, f"{API_BASE}{path}", headers=headers, params=params,
                    json=json_body, timeout=TIMEOUT,
                ) as resp:
                    if resp.status == 401 and attempt == 1:
                        await self.async_refresh()
                        continue
                    if resp.status == 401:
                        raise LieferandoAuthError("Zugriff verweigert (401)")
                    if resp.status == 404 and allow_404:
                        return None
                    if resp.status == 403:
                        raise LieferandoApiError(
                            "HTTP 403 – evtl. Cloudflare-Sperre für diese IP"
                        )
                    if resp.status not in (200, 201):
                        body = await _json(resp)
                        detail = (body or {}).get("Message") or (body or {}).get("message") or ""
                        raise LieferandoApiError(f"{path}: HTTP {resp.status} {detail}".strip())
                    return await _json(resp)
            except aiohttp.ClientError as err:
                raise LieferandoApiError(str(err)) from err
        return None

    # ------------------------------------------------------------------ Daten
    async def async_list_orders(self, limit: int = 20) -> list[dict[str, Any]]:
        """Letzte Bestellungen (neueste zuerst)."""
        data = await self._get(f"/consumer/me/orders/{TENANT}", params={"limit": limit})
        if isinstance(data, dict) and data.get("consumerId"):
            self.consumer_id = str(data["consumerId"])
        return list((data or {}).get("orders") or [])

    async def async_get_order(self, order_id: str) -> dict[str, Any] | None:
        """Details einer Bestellung."""
        return await self._get(f"/consumer/me/orders/{TENANT}/{order_id}", allow_404=True)

    async def async_get_tracking(self, order_id: str) -> dict[str, Any] | None:
        """Live-Status mit ETA und Anzeigetexten."""
        return await self._get(
            f"/consumer/me/orders/{TENANT}/{order_id}/tracking",
            extra_headers={"Accept-Version": TRACKING_API_VERSION},
            allow_404=True,
        )

    async def async_new_basket(self, order_id: str) -> dict[str, Any]:
        """Warenkorb aus einer alten Bestellung anlegen ("Nochmal bestellen").

        Legt nur einen Warenkorb an – es wird nichts bestellt oder bezahlt.
        Antwort: basketId, menuId, restaurantId, restaurantSeoName, serviceType,
        tenant, basketState ("full"/…), unavailableProductIds.
        """
        return await self._get(
            f"/consumer/me/orders/{TENANT}/{order_id}/newbasket",
            method="POST",
            json_body={},
            extra_headers={"Accept-Tenant": TENANT, "Content-Type": "application/json"},
        )

    async def async_get_route(self, order_id: str) -> dict[str, Any] | None:
        """Route/Kurierposition (nur bei Lieferando-Fahrern, sonst 404)."""
        try:
            return await self._get(f"/consumer/me/orders/{order_id}/route", allow_404=True)
        except LieferandoApiError as err:
            _LOGGER.debug("Route nicht verfügbar: %s", err)
            return None


async def _json(resp: aiohttp.ClientResponse) -> Any:
    try:
        return await resp.json(content_type=None)
    except (aiohttp.ContentTypeError, ValueError):
        return None


# ---------------------------------------------------------------------- Mapping
def _dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _get(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def order_from_api(
    order: dict[str, Any], tracking: dict[str, Any] | None = None
) -> LieferandoOrder:
    """API-Antwort(en) auf das gemeinsame Bestellmodell abbilden."""
    rest = order.get("restaurant") or {}
    address = rest.get("postalAddress") or {}
    addr = ", ".join(
        p for p in [
            " ".join(address.get("addressLines") or []),
            " ".join(x for x in [address.get("postalCode"), address.get("city")] if x),
        ] if p
    ) or None
    items: list[OrderItem] = []
    for item in _get(order, "basket", "summary", "items") or []:
        items.append(
            OrderItem(
                quantity=int(item.get("quantity") or 1),
                name=str(item.get("name") or "?"),
                price=item.get("price") if isinstance(item.get("price"), (int, float)) else None,
            )
        )
    if not items:
        for item in _get(order, "basket", "items") or []:
            items.append(
                OrderItem(
                    quantity=int(_get(item, "netQuantity") or 1)
                    if isinstance(_get(item, "netQuantity"), (int, float)) else 1,
                    name=str(item.get("name") or "?"),
                    price=item.get("combinedPrice"),
                )
            )

    totals = _get(order, "payment", "totals") or {}
    total = totals.get("totalPaid") or totals.get("totalToPay") or _get(order, "basket", "total")
    charges: dict[str, float] = {}
    for label, key in (("Zwischensumme", "subtotal"), ("Gebühren", "fees"),
                       ("Gutscheine", "vouchers"), ("Rabatte", "discounts"), ("Trinkgeld", "tips")):
        value = totals.get(key)
        if isinstance(value, (int, float)) and value:
            charges[label] = -abs(value) if key in ("vouchers", "discounts") else value

    status = order.get("status") or {}
    payments = _get(order, "payment", "payments") or []
    seo = rest.get("seoName")
    order_id = str(order.get("id") or "")

    result = LieferandoOrder(
        message_id=f"api:{order_id}",
        received=_dt(_get(order, "information", "createdAt"))
        or _dt(order.get("timestamp")) or datetime.now(timezone.utc),
        subject="",
        order_number=order.get("friendlyId"),
        tracking_token=order_id or None,
        restaurant=rest.get("displayName"),
        restaurant_address=addr,
        restaurant_phone=rest.get("contactNumber"),
        restaurant_logo=_get(rest, "images", "thumbnail", "uri"),
        restaurant_url=f"https://www.lieferando.de/de/menu/{seo}" if seo else None,
        items=items,
        charges=charges,
        total=float(total) if isinstance(total, (int, float)) else None,
        is_active=bool(status.get("isActive")),
        status_raw=status.get("value"),
        eta=_dt(status.get("currentDueDate")),
        eta_start=_dt(_get(status, "estimatedCompletion", "start")),
        eta_end=_dt(_get(status, "estimatedCompletion", "end")),
        status_history=[
            {"status": h.get("value"), "at": h.get("timestamp")}
            for h in status.get("history") or []
            if isinstance(h, dict) and h.get("value")
        ],
        driver_tracking=_get(rest, "capabilities", "driverTracking", "isCapable"),
        finished_at=_dt(status.get("finishedAt")),
        is_delayed=status.get("isDelayed"),
        service_type=_get(order, "information", "serviceType"),
        payment_method=(payments[0].get("displayName") if payments else None),
    )
    if tracking:
        result.status_text = _get(tracking, "annotations", "primaryStatus", "displayText")
        result.sub_status_text = _get(tracking, "annotations", "subStatus", "displayText")
        result.eta_text = _get(tracking, "annotations", "eta", "displayText")
        if (eta := _dt(_get(tracking, "tracking", "etaUtc"))) is not None:
            result.eta = eta
        if (raw := _get(tracking, "tracking", "status")) is not None:
            result.status_raw = raw
        if (active := _get(tracking, "tracking", "isActive")) is not None:
            result.is_active = bool(active)
        result.courier_trackable = _get(tracking, "fulfillment", "courier", "isTrackable")
        progress = _get(tracking, "annotations", "progressStep") or {}
        if isinstance(progress, dict):
            result.progress_step = progress.get("currentStep")
            result.progress_steps = progress.get("numberOfSteps")
    return result


_COURIER_HINTS = ("courier", "driver", "rider", "current", "vehicle")


def courier_location(*payloads: Any) -> tuple[float, float] | None:
    """Kurierposition aus Route-/Tracking-Antworten herausfischen.

    Das Format ist nur für aktive Lieferungen mit Lieferando-Fahrern sichtbar und
    noch nicht verifiziert; daher tolerant: erster {latitude, longitude}-Knoten
    unter einem Schlüssel, der nach Kurier aussieht.
    """

    def walk(obj: Any, courierish: bool) -> tuple[float, float] | None:
        if isinstance(obj, dict):
            lat = obj.get("latitude", obj.get("lat"))
            lon = obj.get("longitude", obj.get("lng", obj.get("lon")))
            if courierish and isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                return float(lat), float(lon)
            for key, value in obj.items():
                hint = courierish or any(h in str(key).lower() for h in _COURIER_HINTS)
                if (found := walk(value, hint)) is not None:
                    return found
        elif isinstance(obj, list):
            for value in obj:
                if (found := walk(value, courierish)) is not None:
                    return found
        return None

    for payload in payloads:
        if payload and (found := walk(payload, False)) is not None:
            return found
    return None
