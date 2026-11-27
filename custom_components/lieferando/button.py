"""Buttons: geliefert markieren, Postfach jetzt prüfen."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LieferandoConfigEntry
from .entity import LieferandoEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LieferandoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Buttons anlegen."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            MarkDeliveredButton(coordinator, "mark_delivered"),
            CheckNowButton(coordinator, "check_now"),
        ]
    )


class MarkDeliveredButton(LieferandoEntity, ButtonEntity):
    """Aktuelle Bestellung als geliefert markieren."""

    async def async_press(self) -> None:
        """Drücken."""
        await self.coordinator.async_mark_delivered()


class CheckNowButton(LieferandoEntity, ButtonEntity):
    """Postfach sofort abfragen."""

    async def async_press(self) -> None:
        """Drücken."""
        await self.coordinator.async_request_refresh()
