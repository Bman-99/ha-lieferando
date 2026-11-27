"""Live-Modus: Bestellungen, Status, ETA und Kurier direkt über die Lieferando-API."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    LieferandoApi,
    LieferandoApiError,
    LieferandoAuthError,
    courier_location,
    order_from_api,
)
from .const import (
    BUS_EVENT_PREFIX,
    CONF_IDLE_INTERVAL,
    CONF_LIVE_INTERVAL,
    CONF_REFRESH_TOKEN,
    DEFAULT_IDLE_INTERVAL,
    DEFAULT_LIVE_INTERVAL,
    DELIVERED_DISPLAY_HOURS,
    EVENT_ORDER_CANCELLED,
    EVENT_ORDER_DELIVERED,
    EVENT_ORDER_PLACED,
    EVENT_REORDER_PREPARED,
    EVENT_STATUS_CHANGED,
    LIST_REFRESH_MINUTES,
    MAX_STORED_ORDERS,
    MENU_URL,
    STATUS_CANCELLED,
    STATUS_DELIVERED,
    STATUS_IDLE,
    STATUS_ORDERED,
)
from .coordinator import (
    BaseLieferandoCoordinator,
    LieferandoConfigEntry,
    LieferandoData,
)
from .parser import LieferandoOrder

_LOGGER = logging.getLogger(__name__)

_CANCEL_WORDS = ("cancel", "reject", "fail", "refund")


def is_cancelled(order: LieferandoOrder) -> bool:
    """Storniert/abgelehnt?"""
    raw = (order.status_raw or "").lower()
    return any(w in raw for w in _CANCEL_WORDS)


class LieferandoApiCoordinator(BaseLieferandoCoordinator):
    """Fragt die Lieferando-API ab – schnell bei laufender Bestellung, sonst selten."""

    live = True

    def __init__(self, hass: HomeAssistant, entry: LieferandoConfigEntry) -> None:
        self._live_interval = timedelta(
            seconds=entry.options.get(CONF_LIVE_INTERVAL, DEFAULT_LIVE_INTERVAL)
        )
        self._idle_interval = timedelta(
            seconds=entry.options.get(CONF_IDLE_INTERVAL, DEFAULT_IDLE_INTERVAL)
        )
        super().__init__(hass, entry, self._idle_interval)
        self.api = LieferandoApi(
            async_get_clientsession(hass),
            entry.data[CONF_REFRESH_TOKEN],
            self._async_store_refresh_token,
        )
        self._last_list: datetime | None = None
        self._courier: tuple[float, float] | None = None
        self._logged_route = False

    async def _async_store_refresh_token(self, token: str) -> None:
        """Rotierten Refresh-Token sofort sichern (sonst ist nach Neustart Schluss)."""
        entry = self.config_entry
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REFRESH_TOKEN: token}
        )

    # ------------------------------------------------------------------ Abfrage
    async def _async_update_data(self) -> LieferandoData:
        first_run = "known_ids" not in self._state
        now = dt_util.utcnow()
        prev_active: str | None = self._state.get("active_id")
        changed = first_run

        try:
            need_list = (
                first_run
                or prev_active is None
                or self._last_list is None
                or now - self._last_list > timedelta(minutes=LIST_REFRESH_MINUTES)
            )
            if need_list:
                listed = [order_from_api(o) for o in await self.api.async_list_orders(20)]
                self._last_list = now
                self._merge(listed)
                changed = True

            active_ids = [o.uid for o in self._orders if o.is_active]
            watch = list(dict.fromkeys([*active_ids[:1], *([prev_active] if prev_active else [])]))
            self._courier = None
            for order_id in watch:
                detail = await self.api.async_get_order(order_id)
                if detail is None:
                    continue
                tracking = await self.api.async_get_tracking(order_id)
                order = order_from_api(detail, tracking)
                if order.is_active:
                    route = await self.api.async_get_route(order_id)
                    if route and not self._logged_route:
                        _LOGGER.debug("Route-Antwort (zur Analyse): %s", route)
                        self._logged_route = True
                    self._courier = courier_location(route, tracking)
                self._merge([order])
                changed = True
        except LieferandoAuthError as err:
            raise ConfigEntryAuthFailed(f"Lieferando-Login abgelaufen: {err}") from err
        except LieferandoApiError as err:
            raise UpdateFailed(str(err)) from err

        self._handle_events(first_run, prev_active)

        newest_active = next((o for o in self._orders if o.is_active), None)
        self._state["active_id"] = newest_active.uid if newest_active else None
        self.update_interval = self._live_interval if newest_active else self._idle_interval

        if changed:
            await self._async_save()
        return self._build()

    def _merge(self, orders: list[LieferandoOrder]) -> None:
        by_id = {o.uid: o for o in self._orders}
        for order in orders:
            old = by_id.get(order.uid)
            if old and order.status_text is None:
                # Listenantwort hat keine Tracking-Texte – vorhandene behalten
                order.status_text = old.status_text
                order.sub_status_text = old.sub_status_text
                order.eta_text = old.eta_text
                order.courier_trackable = old.courier_trackable
            by_id[order.uid] = order
        self._orders = sorted(by_id.values(), key=lambda o: o.received, reverse=True)[
            :MAX_STORED_ORDERS
        ]

    def _handle_events(self, first_run: bool, prev_active: str | None) -> None:
        known: set[str] = set(self._state.get("known_ids", []))
        last_status: dict[str, Any] = self._state.setdefault("last_status", {})
        for order in sorted(self._orders, key=lambda o: o.received):
            if order.uid not in known:
                known.add(order.uid)
                if not first_run and order.is_active:
                    self._fire(EVENT_ORDER_PLACED, order)
            if order.is_active:
                current = [order.status_raw, order.status_text]
                previous = last_status.get(order.uid)
                if previous and previous != current and not first_run:
                    self._fire(EVENT_STATUS_CHANGED, order)
                last_status[order.uid] = current

        if prev_active:
            done = next((o for o in self._orders if o.uid == prev_active), None)
            if done and not done.is_active:
                already = done.uid in self._state.get("delivered_event_sent", [])
                if is_cancelled(done):
                    self._fire(EVENT_ORDER_CANCELLED, done)
                elif not already:
                    self._fire(EVENT_ORDER_DELIVERED, done)
                last_status.pop(done.uid, None)

        self._state["known_ids"] = sorted(known)[-MAX_STORED_ORDERS * 2 :]

    async def async_mark_delivered(self) -> None:
        """Manuell geliefert (z. B. Klingel): Event sofort, später kein zweites."""
        latest = self._orders[0] if self._orders else None
        if latest and latest.is_active and not self._manual_delivered(latest):
            sent = self._state.setdefault("delivered_event_sent", [])
            if latest.uid not in sent:
                sent.append(latest.uid)
                del sent[:-MAX_STORED_ORDERS]
                self._fire(EVENT_ORDER_DELIVERED, latest)
        await super().async_mark_delivered()

    # ------------------------------------------------------------------ Reorder
    async def async_prepare_reorder(self, order_number: str | None = None) -> dict[str, Any]:
        """Warenkorb aus der letzten (oder angegebenen) Bestellung anlegen."""
        candidates = [o for o in self._orders if not o.is_active]
        if order_number:
            wanted = order_number.strip().upper()
            candidates = [o for o in self._orders if (o.order_number or "").upper() == wanted]
        if not candidates:
            raise LieferandoApiError(
                f"Keine passende Bestellung gefunden ({order_number or 'letzte'})"
            )
        source = candidates[0]
        try:
            basket = await self.api.async_new_basket(source.uid)
        except LieferandoAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        seo = (basket or {}).get("restaurantSeoName")
        unavailable = set((basket or {}).get("unavailableProductIds") or [])
        result = {
            "source_order_number": source.order_number,
            "restaurant": source.restaurant,
            "items": source.items_summary(),
            "previous_total": source.total,
            "basket_state": (basket or {}).get("basketState"),
            "unavailable_items": len(unavailable),
            "service_type": (basket or {}).get("serviceType"),
            "menu_url": MENU_URL.format(seo=seo) if seo else source.restaurant_url,
            # Fallback: Foodtracker-Seite der alten Bestellung ("Noch einmal bestellen").
            "reorder_url": source.tracking_url,
            # Universal Link laut apple-app-site-association von lieferando.de:
            # /speisekarte/{seo}?basket={basketId}#cart öffnet den Warenkorb in der App
            "basket_url": (
                f"{MENU_URL.format(seo=seo)}?basket={basket['basketId']}#cart"
                if seo and (basket or {}).get("basketId")
                else None
            ),
        }
        self.hass.bus.async_fire(f"{BUS_EVENT_PREFIX}{EVENT_REORDER_PREPARED}", result)
        return result

    # ------------------------------------------------------------------ Status
    def _build(self) -> LieferandoData:
        now = dt_util.utcnow()
        latest = self._orders[0] if self._orders else None
        status = STATUS_IDLE
        delivered_at: datetime | None = None
        if latest:
            manual = self._manual_delivered(latest)
            if latest.is_active and not manual:
                status = STATUS_ORDERED
            else:
                delivered_at = manual or latest.finished_at or (
                    latest.eta if not latest.is_active else None
                )
                reference = delivered_at or latest.received
                if now - reference < timedelta(hours=DELIVERED_DISPLAY_HOURS):
                    status = STATUS_CANCELLED if is_cancelled(latest) else STATUS_DELIVERED
        count, spend = self._month_stats()
        return LieferandoData(
            status=status,
            latest=latest,
            active=status == STATUS_ORDERED,
            delivered_at=delivered_at,
            orders_this_month=count,
            spend_this_month=spend,
            orders=list(self._orders),
            live=True,
            courier=self._courier if status == STATUS_ORDERED else None,
        )
