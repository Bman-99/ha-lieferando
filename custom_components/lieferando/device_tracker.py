"""Kurierposition (nur Live-Modus, nur bei Lieferando-eigenen Fahrern)."""

from __future__ import annotations

from homeassistant.components.device_tracker import TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LieferandoConfigEntry
from .entity import LieferandoEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LieferandoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Tracker anlegen (nur Live-Modus)."""
    coordinator = entry.runtime_data
    if coordinator.live:
        async_add_entities([LieferandoCourierTracker(coordinator, "courier")])


class LieferandoCourierTracker(LieferandoEntity, TrackerEntity):
    """Kurier auf der Karte."""

    @property
    def latitude(self) -> float | None:
        """Breitengrad."""
        courier = self.coordinator.data.courier
        return courier[0] if courier else None

    @property
    def longitude(self) -> float | None:
        """Längengrad."""
        courier = self.coordinator.data.courier
        return courier[1] if courier else None

    @property
    def location_accuracy(self) -> int:
        """Genauigkeit (unbekannt)."""
        return 0
