"""Lieferando für Home Assistant.

Zwei Modi:
- Live (empfohlen): Lieferando-Konto über die Kunden-API – Status, ETA, Kurier.
- E-Mail: liest die Bestellbestätigungen per IMAP.
"""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import CONF_MODE, DOMAIN, MODE_LIVE, SERVICE_MARK_DELIVERED
from .coordinator import (
    BaseLieferandoCoordinator,
    LieferandoConfigEntry,
    LieferandoCoordinator,
)
from .coordinator_api import LieferandoApiCoordinator

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Dienste registrieren."""

    async def _mark_delivered(call: ServiceCall) -> None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise ServiceValidationError("Keine Lieferando-Integration geladen")
        for entry in entries:
            await entry.runtime_data.async_mark_delivered()

    hass.services.async_register(DOMAIN, SERVICE_MARK_DELIVERED, _mark_delivered)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LieferandoConfigEntry) -> bool:
    """Eintrag einrichten."""
    coordinator: BaseLieferandoCoordinator
    if entry.data.get(CONF_MODE) == MODE_LIVE:
        coordinator = LieferandoApiCoordinator(hass, entry)
    else:
        coordinator = LieferandoCoordinator(hass, entry)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    options_snapshot = dict(entry.options)

    async def _async_entry_updated(hass: HomeAssistant, updated: LieferandoConfigEntry) -> None:
        # Nur bei geänderten Optionen neu laden – nicht beim Speichern eines
        # rotierten Refresh-Tokens in entry.data.
        if dict(updated.options) != options_snapshot:
            await hass.config_entries.async_reload(updated.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LieferandoConfigEntry) -> bool:
    """Eintrag entladen."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
