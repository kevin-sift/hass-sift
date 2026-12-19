"""Sift diagnostic sensors."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import DATA_MULTI_TARGET, DATA_STATS, DATA_TARGETS, DOMAIN
from .targets import diagnostic_object_ids


def _stat_sensors(
    stats: dict[str, Any],
    *,
    target_name: str | None,
) -> list[SiftStatSensor]:
    """Build the four diagnostic sensors for one target (or legacy mode)."""
    object_ids = diagnostic_object_ids(target_name)
    if target_name is None:
        labels = {
            "last_success": "Sift last success",
            "consecutive_failures": "Sift consecutive failures",
            "queue_depth": "Sift queue depth",
            "dropped_points": "Sift dropped points",
        }
    else:
        labels = {
            "last_success": f"Sift {target_name} last success",
            "consecutive_failures": f"Sift {target_name} consecutive failures",
            "queue_depth": f"Sift {target_name} queue depth",
            "dropped_points": f"Sift {target_name} dropped points",
        }
    return [
        SiftStatSensor(
            stats,
            labels["last_success"],
            object_ids["last_success"],
            "last_success",
            True,
        ),
        SiftStatSensor(
            stats,
            labels["consecutive_failures"],
            object_ids["consecutive_failures"],
            "consecutive_failures",
        ),
        SiftStatSensor(
            stats,
            labels["queue_depth"],
            object_ids["queue_depth"],
            "queue_depth",
        ),
        SiftStatSensor(
            stats,
            labels["dropped_points"],
            object_ids["dropped_points"],
            "dropped_points",
        ),
    ]


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up Sift diagnostic sensors."""
    data = hass.data.get(DOMAIN) or {}
    entities: list[SiftStatSensor] = []

    if data.get(DATA_MULTI_TARGET):
        for name, target in (data.get(DATA_TARGETS) or {}).items():
            stats = target.get(DATA_STATS)
            if stats:
                entities.extend(_stat_sensors(stats, target_name=name))
    else:
        stats = data.get(DATA_STATS)
        if stats:
            entities.extend(_stat_sensors(stats, target_name=None))

    if entities:
        async_add_entities(entities)


class SiftStatSensor(SensorEntity):
    """Expose one hass.data[sift][stats] field."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = True

    def __init__(
        self,
        stats: dict[str, Any],
        name: str,
        unique_id: str,
        key: str,
        is_timestamp: bool = False,
    ) -> None:
        self._stats = stats
        self._key = key
        self._is_timestamp = is_timestamp
        self._attr_name = name
        self._attr_unique_id = unique_id
        if is_timestamp:
            self._attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        value = self._stats.get(self._key)
        if self._is_timestamp:
            if isinstance(value, datetime):
                return value
            return None
        return value
