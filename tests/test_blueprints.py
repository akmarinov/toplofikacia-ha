"""Run the bundled automation blueprints in a test Home Assistant."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)

BLUEPRINTS = Path(__file__).parent.parent / "blueprints" / "automation" / "toplofikacia_sofia"
HEATING_ON = "binary_sensor.as_test_heating_on"
THERMOSTATS = ["climate.living_room", "climate.bedroom"]


def _install(hass: HomeAssistant, name: str) -> str:
    dest = Path(hass.config.path("blueprints", "automation", "toplofikacia_sofia"))
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy(BLUEPRINTS / name, dest / name)
    return f"toplofikacia_sofia/{name}"


def _phone(hass: HomeAssistant) -> str:
    entry = MockConfigEntry(domain="mobile_app")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("mobile_app", "phone")}, name="Test iPhone"
    )
    return device.id


async def _setup_pause(hass: HomeAssistant) -> dict[str, list]:
    """Set up the pause blueprint with real scenes and fake thermostats."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "scene", {})
    modes = async_mock_service(hass, "climate", "set_hvac_mode")
    temperatures = async_mock_service(hass, "climate", "set_temperature")
    notified = async_mock_service(hass, "notify", "mobile_app_test_iphone")

    @callback
    def apply_mode(event: Event) -> None:
        data = event.data["service_data"]
        if event.data["service"] == "set_hvac_mode":
            entities = data["entity_id"]
            for entity in [entities] if isinstance(entities, str) else entities:
                hass.states.async_set(entity, data["hvac_mode"], {"temperature": 21})

    hass.bus.async_listen(EVENT_CALL_SERVICE, apply_mode)
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "id": "pause",
                "use_blueprint": {
                    "path": _install(hass, "pause_thermostats.yaml"),
                    "input": {
                        "heating_on": HEATING_ON,
                        "thermostats": THERMOSTATS,
                        "notify_devices": [_phone(hass)],
                    },
                },
            }
        },
    )
    await hass.async_block_till_done()
    assert [hass.states.get(e).state for e in hass.states.async_entity_ids("automation")] == ["on"]
    return {"modes": modes, "temperatures": temperatures, "notified": notified}


async def _heating(hass: HomeAssistant, *states: str) -> None:
    for state in states:
        hass.states.async_set(HEATING_ON, state)
        await hass.async_block_till_done()


async def _wait(hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: int) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _thermostats(hass: HomeAssistant) -> list[str]:
    return [hass.states.get(entity).state for entity in THERMOSTATS]


@pytest.fixture
def thermostats(hass: HomeAssistant) -> None:
    """One heating thermostat and one in auto, with district heating on."""
    hass.states.async_set(HEATING_ON, "on")
    for entity, mode in zip(THERMOSTATS, ("heat", "auto"), strict=True):
        hass.states.async_set(entity, mode, {"temperature": 21})


async def test_pause_and_resume_thermostats(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, thermostats: None
) -> None:
    calls = await _setup_pause(hass)

    # Two full cycles: the snapshot of the first must not leak into the second.
    for cycle in (1, 2):
        # A single off reading isn't enough.
        await _heating(hass, "off")
        await _wait(hass, freezer, 60)
        assert _thermostats(hass) == ["heat", "auto"]

        await _wait(hass, freezer, 61)
        assert _thermostats(hass) == ["off", "off"]
        assert "paused" in calls["notified"][-1].data["message"]

        await _heating(hass, "on")
        assert _thermostats(hass) == ["heat", "auto"]
        assert calls["temperatures"][-1].data["temperature"] == 21
        assert "on again" in calls["notified"][-1].data["message"]
        assert len(calls["notified"]) == 2 * cycle
        assert not hass.states.async_entity_ids("scene")


async def test_failed_poll_does_not_cancel_pause(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, thermostats: None
) -> None:
    await _setup_pause(hass)
    await _heating(hass, "off")
    await _wait(hass, freezer, 60)
    await _heating(hass, "unavailable", "off")
    await _wait(hass, freezer, 121)
    assert _thermostats(hass) == ["off", "off"]


async def test_failed_polls_while_paused_keep_snapshot(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, thermostats: None
) -> None:
    calls = await _setup_pause(hass)
    await _heating(hass, "off")
    await _wait(hass, freezer, 121)
    await _heating(hass, "unavailable", "off")
    await _wait(hass, freezer, 121)
    # Someone turns one on by hand: it's theirs now, so it isn't paused again.
    hass.states.async_set(THERMOSTATS[0], "heat", {"temperature": 25})
    await _heating(hass, "unavailable", "off")
    await _wait(hass, freezer, 121)
    assert _thermostats(hass) == ["heat", "off"]
    assert len(calls["notified"]) == 1

    # Heat returns behind another failed poll.
    await _heating(hass, "unavailable", "on")
    assert _thermostats(hass) == ["heat", "auto"]
    assert len(calls["notified"]) == 2


async def test_failed_restore_drops_snapshot(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, thermostats: None
) -> None:
    calls = await _setup_pause(hass)
    await _heating(hass, "off")
    await _wait(hass, freezer, 121)
    async_mock_service(
        hass, "climate", "set_temperature", raise_exception=HomeAssistantError("no response")
    )
    await _heating(hass, "on")
    assert not hass.states.async_entity_ids("scene")
    assert len(calls["notified"]) == 2


async def test_failed_poll_while_heating_does_nothing(
    hass: HomeAssistant, thermostats: None
) -> None:
    calls = await _setup_pause(hass)
    await _heating(hass, "unavailable", "on")
    assert not any(calls.values())


async def test_resume_without_snapshot_leaves_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """After a restart the thermostats are off and the snapshot is gone."""
    hass.states.async_set(HEATING_ON, "off")
    for entity in THERMOSTATS:
        hass.states.async_set(entity, "off", {"temperature": 21})
    calls = await _setup_pause(hass)

    # Must not snapshot "off" and later claim to have restored it.
    await _heating(hass, "unavailable", "off")
    await _wait(hass, freezer, 121)
    assert not hass.states.async_entity_ids("scene")
    assert not calls["notified"]

    await _heating(hass, "on")
    assert not calls["modes"]
    assert _thermostats(hass) == ["off", "off"]
    assert "no saved thermostat" in calls["notified"][0].data["message"]


async def test_temperature_alert(hass: HomeAssistant) -> None:
    sensors = {
        "heating_temperature": "sensor.as_test_heating_temperature",
        "heating_target": "sensor.as_test_heating_target_temperature",
        "hot_water_temperature": "sensor.as_test_hot_water_temperature",
        "hot_water_target": "sensor.as_test_hot_water_target_temperature",
    }
    hass.states.async_set(HEATING_ON, "on")
    hass.states.async_set(sensors["heating_temperature"], "50.0")
    hass.states.async_set(sensors["heating_target"], "56.0")
    hass.states.async_set(sensors["hot_water_temperature"], "55.0")
    hass.states.async_set(sensors["hot_water_target"], "55.0")
    notified = async_mock_service(hass, "notify", "mobile_app_test_iphone")
    phone = _phone(hass)

    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "use_blueprint": {
                    "path": _install(hass, "temperature_alert.yaml"),
                    "input": {**sensors, "heating_on": HEATING_ON, "notify_devices": [phone]},
                },
            }
        },
    )
    await hass.async_block_till_done()

    # 45 is about 20% under 56 but not quite (44.8 is the line).
    hass.states.async_set(sensors["heating_temperature"], "45.0")
    await hass.async_block_till_done()
    assert not notified

    hass.states.async_set(sensors["hot_water_temperature"], "43.0")
    await hass.async_block_till_done()
    assert len(notified) == 1
    assert notified[0].data["message"] == "Hot water is 43.0 °C against a 55.0 °C target."

    # Still low: no repeat until it recovers and drops again.
    hass.states.async_set(sensors["hot_water_temperature"], "42.0")
    await hass.async_block_till_done()
    assert len(notified) == 1

    # Heating is ignored while the season is off.
    hass.states.async_set(HEATING_ON, "off")
    hass.states.async_set(sensors["heating_temperature"], "21.0")
    await hass.async_block_till_done()
    assert len(notified) == 1

    hass.states.async_set(HEATING_ON, "on")
    await hass.async_block_till_done()
    assert len(notified) == 2
    assert notified[1].data["title"] == "Toplofikatsia: heating is low"
