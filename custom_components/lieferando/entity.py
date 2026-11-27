"""Basisklasse für Lieferando-Entities."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import LieferandoCoordinator


class LieferandoEntity(CoordinatorEntity[LieferandoCoordinator]):
    """Gemeinsames Gerät 'Lieferando'."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: LieferandoCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Lieferando",
            manufacturer="Just Eat Takeaway.com",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://www.lieferando.de/bestellungen",
        )
