"""Coordinatoren: gemeinsame Basis + E-Mail-Modus (IMAP)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    BUS_EVENT_PREFIX,
    CONF_ACTIVE_MINUTES,
    CONF_FOLDER,
    CONF_LOOKBACK_DAYS,
    CONF_SCAN_INTERVAL,
    CONF_SENDER,
    DEFAULT_ACTIVE_MINUTES,
    DEFAULT_FOLDER,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SENDER,
    DELIVERED_DISPLAY_HOURS,
    DOMAIN,
    EVENT_ORDER_DELIVERED,
    EVENT_ORDER_PLACED,
    MAX_SEEN_UIDS,
    MAX_STORED_ORDERS,
    POLL_LOOKBACK_DAYS,
    STATUS_DELIVERED,
    STATUS_IDLE,
    STATUS_ORDERED,
    STORAGE_VERSION,
)
from .imap_client import (
    ImapAuthError,
    ImapConnectError,
    ImapFolderError,
    fetch_messages,
)
from .parser import LieferandoOrder, parse_order_email

_LOGGER = logging.getLogger(__name__)

type LieferandoConfigEntry = ConfigEntry[BaseLieferandoCoordinator]


@dataclass
class LieferandoData:
    """Was die Entities anzeigen."""

    status: str
    latest: LieferandoOrder | None
    active: bool
    delivered_at: datetime | None
    orders_this_month: int
    spend_this_month: float
    orders: list[LieferandoOrder] = field(default_factory=list)
    live: bool = False
    courier: tuple[float, float] | None = None


class BaseLieferandoCoordinator(DataUpdateCoordinator[LieferandoData]):
    """Gemeinsame Basis für E-Mail- und Live-Modus."""

    config_entry: LieferandoConfigEntry
    live = False

    def __init__(
        self, hass: HomeAssistant, entry: LieferandoConfigEntry, interval: timedelta
    ) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=interval
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._state: dict[str, Any] = {}
        self._orders: list[LieferandoOrder] = []
        self._event_listeners: list[Callable[[str, dict[str, Any]], None]] = []

    async def async_load(self) -> None:
        """Gespeicherten Zustand laden."""
        self._state = await self._store.async_load() or {}
        self._orders = [
            LieferandoOrder.from_dict(o) for o in self._state.get("orders", [])
        ]

    async def _async_save(self) -> None:
        self._state["orders"] = [o.to_dict() for o in self._orders[:MAX_STORED_ORDERS]]
        await self._store.async_save(self._state)

    @callback
    def _fire(self, event_type: str, order: LieferandoOrder) -> None:
        payload = event_payload(order)
        self.hass.bus.async_fire(f"{BUS_EVENT_PREFIX}{event_type}", payload)
        for listener in list(self._event_listeners):
            listener(event_type, payload)

    @callback
    def async_add_event_listener(
        self, listener: Callable[[str, dict[str, Any]], None]
    ) -> Callable[[], None]:
        """Listener für Bestell-Ereignisse registrieren (Event-Entity)."""
        self._event_listeners.append(listener)

        @callback
        def _remove() -> None:
            self._event_listeners.remove(listener)

        return _remove

    def _month_stats(self) -> tuple[int, float]:
        local_now = dt_util.now()
        month = [
            o
            for o in self._orders
            if (r := dt_util.as_local(o.received)).year == local_now.year
            and r.month == local_now.month
        ]
        return len(month), round(sum(o.total or 0 for o in month), 2)

    def _manual_delivered(self, order: LieferandoOrder) -> datetime | None:
        value = self._state.get("delivered", {}).get(order.uid)
        return datetime.fromisoformat(value) if value else None

    async def async_mark_delivered(self) -> None:
        """Aktuelle Bestellung manuell als geliefert markieren."""
        if not self._orders:
            return
        latest = self._orders[0]
        self._state.setdefault("delivered", {})[latest.uid] = dt_util.utcnow().isoformat()
        keep = {o.uid for o in self._orders[:MAX_STORED_ORDERS]}
        self._state["delivered"] = {
            k: v for k, v in self._state["delivered"].items() if k in keep
        }
        await self._async_save()
        self.async_set_updated_data(self._build())

    def _build(self) -> LieferandoData:
        raise NotImplementedError


class LieferandoCoordinator(BaseLieferandoCoordinator):
    """E-Mail-Modus: fragt das Postfach regelmäßig ab."""

    def __init__(self, hass: HomeAssistant, entry: LieferandoConfigEntry) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(hass, entry, timedelta(seconds=interval))
        self._last_status: str | None = None
        self._last_event_uid: str | None = None

    @property
    def active_minutes(self) -> int:
        """Wie lange eine Bestellung als unterwegs gilt."""
        return self.config_entry.options.get(CONF_ACTIVE_MINUTES, DEFAULT_ACTIVE_MINUTES)

    async def _async_update_data(self) -> LieferandoData:
        entry = self.config_entry
        first_run = "uidvalidity" not in self._state
        lookback = (
            entry.options.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS)
            if first_run
            else POLL_LOOKBACK_DAYS
        )
        since = (dt_util.now() - timedelta(days=lookback)).date()
        seen = set(self._state.get("seen_uids", []))

        try:
            result = await self.hass.async_add_executor_job(
                fetch_messages,
                entry.data[CONF_HOST],
                entry.data[CONF_PORT],
                entry.data[CONF_USERNAME],
                entry.data[CONF_PASSWORD],
                entry.data.get(CONF_FOLDER, DEFAULT_FOLDER),
                entry.data.get(CONF_SENDER, DEFAULT_SENDER),
                since,
                seen,
                self._state.get("uidvalidity"),
            )
        except ImapAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ImapFolderError as err:
            raise UpdateFailed(f"Ordner nicht gefunden: {err}") from err
        except ImapConnectError as err:
            raise UpdateFailed(f"IMAP-Fehler: {err}") from err

        if self._state.get("uidvalidity") not in (None, result.uidvalidity):
            seen = set()
        known = {o.uid for o in self._orders}
        new_orders: list[LieferandoOrder] = []
        for uid, raw in result.messages:
            seen.add(uid)
            try:
                order = await self.hass.async_add_executor_job(parse_order_email, raw)
            except Exception:  # noqa: BLE001 - eine kaputte Mail darf nichts blockieren
                _LOGGER.exception("Mail %s konnte nicht gelesen werden", uid)
                continue
            if order is None or order.uid in known:
                continue
            known.add(order.uid)
            new_orders.append(order)

        changed = bool(result.messages) or first_run
        self._state["uidvalidity"] = result.uidvalidity
        self._state["seen_uids"] = sorted(seen, key=int)[-MAX_SEEN_UIDS:]
        if new_orders:
            self._orders.extend(new_orders)
            self._orders.sort(key=lambda o: o.received, reverse=True)

        now = dt_util.utcnow()
        for order in sorted(new_orders, key=lambda o: o.received):
            fresh = now - order.received < timedelta(minutes=self.active_minutes)
            if fresh and not first_run:
                self._fire(EVENT_ORDER_PLACED, order)

        if changed:
            await self._async_save()
        return self._build()

    def _delivered_at(self, order: LieferandoOrder) -> datetime | None:
        if manual := self._manual_delivered(order):
            return manual
        auto = order.received + timedelta(minutes=self.active_minutes)
        return auto if dt_util.utcnow() >= auto else None

    def _build(self) -> LieferandoData:
        now = dt_util.utcnow()
        latest = self._orders[0] if self._orders else None
        status = STATUS_IDLE
        delivered_at: datetime | None = None
        if latest:
            delivered_at = self._delivered_at(latest)
            if delivered_at is None:
                status = STATUS_ORDERED
            elif now - delivered_at < timedelta(hours=DELIVERED_DISPLAY_HOURS):
                status = STATUS_DELIVERED

        if (
            latest
            and self._last_status == STATUS_ORDERED
            and status != STATUS_ORDERED
            and self._last_event_uid != latest.uid
        ):
            self._fire(EVENT_ORDER_DELIVERED, latest)
            self._last_event_uid = latest.uid
        self._last_status = status

        count, spend = self._month_stats()
        return LieferandoData(
            status=status,
            latest=latest,
            active=status == STATUS_ORDERED,
            delivered_at=delivered_at,
            orders_this_month=count,
            spend_this_month=spend,
            orders=list(self._orders),
        )


def event_payload(order: LieferandoOrder) -> dict[str, Any]:
    """Daten, die mit Events mitgeschickt werden."""
    return {
        "order_number": order.order_number,
        "restaurant": order.restaurant,
        "restaurant_phone": order.restaurant_phone,
        "items": order.items_summary(),
        "total": order.total,
        "tracking_url": order.tracking_url,
        "ordered_at": order.received.isoformat(),
        "status": order.status_raw,
        "status_text": order.status_text,
        "sub_status_text": order.sub_status_text,
        "eta": order.eta.isoformat() if order.eta else None,
        "eta_text": order.eta_text,
    }
