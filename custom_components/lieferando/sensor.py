"""Sensoren der Lieferando-Integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import STATUSES
from .coordinator import LieferandoConfigEntry, LieferandoData
from .entity import LieferandoEntity

CURRENCY = "EUR"


@dataclass(frozen=True, kw_only=True)
class LieferandoSensorDescription(SensorEntityDescription):
    """Beschreibung inkl. Wertfunktion."""

    value_fn: Callable[[LieferandoData], Any]
    picture_fn: Callable[[LieferandoData], str | None] | None = None
    live_only: bool = False


def _latest(attr: str) -> Callable[[LieferandoData], Any]:
    return lambda d: getattr(d.latest, attr) if d.latest else None


SENSORS: tuple[LieferandoSensorDescription, ...] = (
    LieferandoSensorDescription(
        key="status",
        device_class=SensorDeviceClass.ENUM,
        options=STATUSES,
        value_fn=lambda d: d.status,
    ),
    LieferandoSensorDescription(
        key="restaurant",
        value_fn=_latest("restaurant"),
        picture_fn=_latest("restaurant_logo"),
    ),
    LieferandoSensorDescription(
        key="order_number",
        value_fn=_latest("order_number"),
    ),
    LieferandoSensorDescription(
        key="items",
        value_fn=lambda d: (d.latest.items_summary()[:255] or None) if d.latest else None,
    ),
    LieferandoSensorDescription(
        key="total",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=_latest("total"),
    ),
    LieferandoSensorDescription(
        key="ordered_at",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_latest("received"),
    ),
    LieferandoSensorDescription(
        key="delivered_at",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.delivered_at,
    ),
    LieferandoSensorDescription(
        key="live_status",
        live_only=True,
        value_fn=lambda d: (d.latest.status_text or d.latest.status_raw) if d.latest else None,
    ),
    LieferandoSensorDescription(
        key="eta",
        live_only=True,
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda d: d.latest.eta if d.latest and d.active else None,
    ),
    LieferandoSensorDescription(
        key="orders_this_month",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="Bestellungen",
        value_fn=lambda d: d.orders_this_month,
    ),
    LieferandoSensorDescription(
        key="spend_this_month",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=CURRENCY,
        suggested_display_precision=2,
        value_fn=lambda d: d.spend_this_month,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LieferandoConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Sensoren anlegen."""
    coordinator = entry.runtime_data
    async_add_entities(
        LieferandoSensor(coordinator, desc)
        for desc in SENSORS
        if coordinator.live or not desc.live_only
    )


class LieferandoSensor(LieferandoEntity, SensorEntity):
    """Ein Lieferando-Sensor."""

    entity_description: LieferandoSensorDescription

    def __init__(self, coordinator, description: LieferandoSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | float | int | datetime | None:
        """Aktueller Wert."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def entity_picture(self) -> str | None:
        """Restaurant-Logo."""
        if self.entity_description.picture_fn:
            return self.entity_description.picture_fn(self.coordinator.data)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Details der letzten Bestellung am Status-Sensor."""
        data = self.coordinator.data
        key = self.entity_description.key
        if key == "status" and data.latest:
            o = data.latest
            return {
                "order_number": o.order_number,
                "restaurant": o.restaurant,
                "restaurant_address": o.restaurant_address,
                "restaurant_phone": o.restaurant_phone,
                "restaurant_url": o.restaurant_url,
                "tracking_url": o.tracking_url,
                "items": [
                    {"quantity": i.quantity, "name": i.name, "price": i.price}
                    for i in o.items
                ],
                "charges": o.charges,
                "total": o.total,
                "ordered_at": o.received.isoformat(),
                **(
                    {
                        "status_raw": o.status_raw,
                        "status_text": o.status_text,
                        "sub_status_text": o.sub_status_text,
                        "eta": o.eta.isoformat() if o.eta else None,
                        "eta_text": o.eta_text,
                        "is_delayed": o.is_delayed,
                        "courier_trackable": o.courier_trackable,
                        "payment_method": o.payment_method,
                    }
                    if data.live
                    else {}
                ),
            }
        if key == "live_status" and data.latest:
            o = data.latest
            return {
                "detail": o.sub_status_text,
                "eta_text": o.eta_text,
                "eta_window_start": o.eta_start.isoformat() if o.eta_start else None,
                "eta_window_end": o.eta_end.isoformat() if o.eta_end else None,
                "progress_step": o.progress_step,
                "progress_steps": o.progress_steps,
                "status_raw": o.status_raw,
                "status_history": o.status_history,
                "is_delayed": o.is_delayed,
                "driver_tracking": o.driver_tracking,
                "tracking_url": o.tracking_url,
            }
        if key == "orders_this_month":
            return {
                "recent_orders": [
                    {
                        "ordered_at": o.received.isoformat(),
                        "restaurant": o.restaurant,
                        "total": o.total,
                        "order_number": o.order_number,
                    }
                    for o in data.orders[:10]
                ]
            }
        return None
