"""Tests for WaterGuru sensors."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.const import ATTR_ICON, ATTR_UNIT_OF_MEASUREMENT, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.waterguru import INTERVAL
from custom_components.waterguru.const import DOMAIN

from .conftest import DEVICE_ID, entity_id_for


def _state(hass: HomeAssistant, key: str):
    state = hass.states.get(entity_id_for(hass, "sensor", f"{DEVICE_ID}_{key}"))
    assert state is not None
    return state


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_device_registry(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """A device is registered with info from the API."""
    devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), init_integration.entry_id
    )
    assert len(devices) == 1
    device = devices[0]
    assert device.identifiers == {(DOMAIN, DEVICE_ID)}
    assert device.name == "WaterGuru Backyard Pool"
    assert device.manufacturer == "WaterGuru"
    assert device.model == "SENSE S2"
    assert device.serial_number == "12345"
    assert device.sw_version == "2.1.0"


async def test_standard_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    enable_all_entities: None,
) -> None:
    """Pod-level sensors report the API values."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    await _setup(hass, mock_config_entry)

    temp = _state(hass, "temp")
    assert temp.state == "78.5"
    assert temp.attributes[ATTR_UNIT_OF_MEASUREMENT] == "°F"

    assert _state(hass, "battery").state == "85"
    assert _state(hass, "cassette").state == "40"
    assert _state(hass, "rssi").state == "-62"

    days = _state(hass, "cassette_days_remaining")
    assert days.state == "49"
    assert days.attributes[ATTR_UNIT_OF_MEASUREMENT] == "d"
    assert days.attributes["time_left_text"] == "7 weeks left"


async def test_temperature_converted_to_metric(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The Fahrenheit reading is converted for metric installs."""
    temp = _state(hass, "temp")
    assert float(temp.state) == pytest.approx(25.83, abs=0.01)
    assert temp.attributes[ATTR_UNIT_OF_MEASUREMENT] == "°C"


async def test_rssi_disabled_by_default(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The signal strength sensor is disabled by default."""
    entity_id = entity_id_for(hass, "sensor", f"{DEVICE_ID}_rssi")
    entry = er.async_get(hass).async_get(entity_id)
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_measurement_sensors(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Chemistry measurements become sensors with attributes."""
    chlorine = _state(hass, "FREE_CL")
    assert chlorine.state == "1.2"
    assert chlorine.attributes[ATTR_UNIT_OF_MEASUREMENT] == "ppm"
    assert chlorine.attributes[ATTR_ICON] == "mdi:test-tube"
    assert chlorine.attributes["last_measurement"] == "2026-12-19T14:30:00Z"
    assert chlorine.attributes["description"] == "Free chlorine sanitizes the water."
    assert chlorine.attributes["status_color"] == "YELLOW"
    assert chlorine.attributes["advice"] == "Add 2 lbs of chlorine."

    ph = _state(hass, "PH")
    assert ph.state == "7.4"
    assert ph.attributes["device_class"] == "ph"
    assert "advice" not in ph.attributes

    # intValue is used when floatValue is null
    skimmer = _state(hass, "SKIMMER_FLOW")
    assert skimmer.state == "30"
    assert skimmer.attributes[ATTR_ICON] == "mdi:waves"


async def test_alert_sensors(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Alert sensors show Ok when green and the alert condition otherwise."""
    chlorine_alert = _state(hass, "FREE_CL_alert")
    assert chlorine_alert.state == "Low"
    assert chlorine_alert.attributes[ATTR_ICON] == "mdi:alert-outline"

    ph_alert = _state(hass, "PH_alert")
    assert ph_alert.state == "Ok"
    assert ph_alert.attributes[ATTR_ICON] == "mdi:alert-circle-check-outline"


async def test_status_and_last_measurement(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Overall status and last measurement timestamp."""
    status = _state(hass, "status")
    assert status.state == "YELLOW"
    assert status.attributes[ATTR_ICON] == "mdi:alert-outline"

    assert _state(hass, "last_measurement").state == "2026-12-19T14:30:00+00:00"


async def test_status_green_icon(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
) -> None:
    """A GREEN status uses the check icon."""
    dashboard["waterBodies"][0]["status"] = "GREEN"
    await _setup(hass, mock_config_entry)

    assert _state(hass, "status").attributes[ATTR_ICON] == (
        "mdi:alert-circle-check-outline"
    )


async def test_unrecognized_time_left_text(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
) -> None:
    """Unparseable time-left text yields an unknown state but keeps the raw text."""
    dashboard["waterBodies"][0]["pods"][0]["refillables"][1]["timeLeftText"] = "Soon"
    await _setup(hass, mock_config_entry)

    days = _state(hass, "cassette_days_remaining")
    assert days.state == STATE_UNKNOWN
    assert days.attributes["time_left_text"] == "Soon"


async def test_no_last_measurement(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
) -> None:
    """A missing latestMeasureTime gives an unknown timestamp."""
    del dashboard["waterBodies"][0]["latestMeasureTime"]
    await _setup(hass, mock_config_entry)

    assert _state(hass, "last_measurement").state == STATE_UNKNOWN


async def test_last_measurement_without_timezone(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
) -> None:
    """A latestMeasureTime with no timezone is treated as UTC."""
    dashboard["waterBodies"][0]["latestMeasureTime"] = "2026-12-19T14:30:00"
    await _setup(hass, mock_config_entry)

    assert _state(hass, "last_measurement").state == "2026-12-19T14:30:00+00:00"


async def test_measurement_disappears(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    dashboard: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Sensors handle a measurement vanishing from a later update."""
    dashboard["waterBodies"][0]["measurements"] = [
        m for m in dashboard["waterBodies"][0]["measurements"] if m["type"] != "PH"
    ]
    freezer.tick(INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    ph = _state(hass, "PH")
    assert ph.state == STATE_UNKNOWN
    assert "status_color" not in ph.attributes
    alert = _state(hass, "PH_alert")
    assert alert.state == STATE_UNKNOWN
    assert alert.attributes[ATTR_ICON] == "mdi:alert-outline"


async def test_device_disappears(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    dashboard: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Sensors handle the whole device vanishing from a later update."""
    dashboard["waterBodies"] = []
    freezer.tick(INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    for key in ("battery", "FREE_CL", "status", "last_measurement"):
        assert _state(hass, key).state == STATE_UNKNOWN
    assert _state(hass, "status").attributes[ATTR_ICON] == "mdi:alert-outline"
    assert "time_left_text" not in _state(hass, "cassette_days_remaining").attributes
