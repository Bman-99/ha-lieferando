"""Event-Entity: Bestellung aufgegeben / geliefert."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    EVENT_ORDER_CANCELLED,
    EVENT_ORDER_DELIVERED,
    EVENT_ORDER_PLACED,
    EVENT_STATUS_CHANGED,
)
from .coordinator import LieferandoConfigEntry
from .entity import LieferandoEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LieferandoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Event-Entity anlegen."""
    async_add_entities([LieferandoOrderEvent(entry.runtime_data, "order_event")])


class LieferandoOrderEvent(LieferandoEntity, EventEntity):
    """Feuert bei neuer Bestellung und bei Lieferung."""

    _attr_event_types = [
        EVENT_ORDER_PLACED,
        EVENT_STATUS_CHANGED,
        EVENT_ORDER_DELIVERED,
        EVENT_ORDER_CANCELLED,
    ]

    async def async_added_to_hass(self) -> None:
        """Am Coordinator anmelden."""
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_event_listener(self._handle))

    @callback
    def _handle(self, event_type: str, payload: dict[str, Any]) -> None:
        self._trigger_event(event_type, payload)
        self.async_write_ha_state()
