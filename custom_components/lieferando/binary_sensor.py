"""Binärsensor: Bestellung unterwegs."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LieferandoConfigEntry
from .entity import LieferandoEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LieferandoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Binärsensor anlegen."""
    async_add_entities([LieferandoActiveSensor(entry.runtime_data, "active_order")])


class LieferandoActiveSensor(LieferandoEntity, BinarySensorEntity):
    """An, solange eine Bestellung unterwegs ist."""

    @property
    def is_on(self) -> bool:
        """Bestellung aktiv?"""
        return self.coordinator.data.active

    @property
    def extra_state_attributes(self) -> dict | None:
        """Tracking-Link für Dashboards."""
        latest = self.coordinator.data.latest
        if not latest or not self.is_on:
            return None
        return {"tracking_url": latest.tracking_url, "restaurant": latest.restaurant}
