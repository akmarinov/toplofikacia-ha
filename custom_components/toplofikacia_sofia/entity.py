"""Base entities for Toplofikatsia Sofia."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import AnnualCorrection, Consumption, Installation, Invoice, Station
from .const import DOMAIN, MANUFACTURER, PORTAL_URL, STATIONS_STALE_AFTER
from .coordinator import (
    ToploAccidentsCoordinator,
    ToploAccountCoordinator,
    ToploConfigEntry,
    ToploStationsCoordinator,
)


class ToploInstallationEntity(CoordinatorEntity[ToploAccountCoordinator]):
    """An entity tied to one heating installation."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: ToploAccountCoordinator, number: int, key: str
    ) -> None:
        super().__init__(coordinator)
        self._number = number
        self._attr_unique_id = f"{number}_{key}"
        self._attr_translation_key = key
        inst = coordinator.data.installations[number]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(number))},
            name=inst.name or f"Топлофикация {number}",
            manufacturer=MANUFACTURER,
            model="Абонат",
            serial_number=str(number),
            configuration_url=PORTAL_URL,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self) -> bool:
        return super().available and self._number in self.coordinator.data.installations

    @property
    def installation(self) -> Installation:
        return self.coordinator.data.installations[self._number]

    @property
    def invoices(self) -> list[Invoice]:
        return self.coordinator.data.invoices.get(self._number, [])

    @property
    def consumption(self) -> list[Consumption]:
        return self.coordinator.data.consumption.get(self._number, [])

    @property
    def building_consumption(self) -> list[Consumption]:
        return self.coordinator.data.building_consumption.get(self._number, [])

    @property
    def annual_corrections(self) -> list[AnnualCorrection]:
        return self.coordinator.data.annual_corrections.get(self._number, [])


class ToploAccountEntity(CoordinatorEntity[ToploAccidentsCoordinator]):
    """An account-wide entity (network accidents and repairs)."""

    _attr_has_entity_name = True
    # City-wide lists of addresses: too big to store with every state change.
    _unrecorded_attributes = frozenset({"events"})

    def __init__(self, coordinator: ToploAccidentsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"account_{entry.unique_id}")},
            name=MANUFACTURER,
            manufacturer=MANUFACTURER,
            model="Аварии и ремонти",
            configuration_url=f"{PORTAL_URL}/accidents",
            entry_type=DeviceEntryType.SERVICE,
        )


class ToploStationEntity(CoordinatorEntity[ToploStationsCoordinator]):
    """An entity tied to one substation's live readings."""

    _attr_has_entity_name = True
    # Whether the value is a measurement, which stops being true as it ages.
    _is_reading = True

    def __init__(
        self, coordinator: ToploStationsCoordinator, station_id: str, key: str
    ) -> None:
        super().__init__(coordinator)
        self._station_id = station_id
        self._attr_unique_id = f"station_{station_id}_{key}"
        self._attr_translation_key = key
        station = coordinator.data[station_id]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"station_{station_id}")},
            name=f"АС {station.name or station.station_number}",
            manufacturer=MANUFACTURER,
            model="Абонатна станция",
            serial_number=str(station.station_number),
            configuration_url=f"{PORTAL_URL}/monitoring/station/{station_id}",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self) -> bool:
        if not super().available or self._station_id not in self.coordinator.data:
            return False
        measured = self.station.measured
        return (
            not self._is_reading
            or measured is None
            or dt_util.utcnow() - measured <= STATIONS_STALE_AFTER
        )

    @property
    def station(self) -> Station:
        return self.coordinator.data[self._station_id]


def add_station_entities(
    entry: ToploConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    create: Callable[[str, Station], Iterable[ToploStationEntity]],
) -> None:
    """Add station entities now and whenever a later poll reports new ones.

    The first poll may fail, so the stations can't be assumed known at setup.
    Listening also keeps the coordinator polling while there are no entities.
    """
    coordinator = entry.runtime_data.stations
    known: set[str | None] = set()

    @callback
    def add_new() -> None:
        new = [
            entity
            for station_id, station in (coordinator.data or {}).items()
            for entity in create(station_id, station)
            if entity.unique_id not in known
        ]
        if new:
            known.update(entity.unique_id for entity in new)
            async_add_entities(new)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))
