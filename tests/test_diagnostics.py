"""Tests for WaterGuru diagnostics."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant


async def test_diagnostics_redacts_sensitive_fields(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Diagnostics include device data with personal fields redacted."""
    result = await get_diagnostics_for_config_entry(hass, hass_client, init_integration)

    assert len(result) == 1
    device = result[0]
    assert device["name"] == "WaterGuru Backyard Pool"
    assert device["status"] == "YELLOW"
    assert device["standard_sensors"]["cassette_days_remaining"] == 49

    raw = device["raw_data"]
    for key in ("waterBodyId", "userId", "addr1", "city", "state", "zip", "imageUrl"):
        assert raw[key] == REDACTED, key
    pod = raw["pods"][0]["pod"]
    assert pod["ipAddr"] == REDACTED
    assert pod["wifiId"] == REDACTED
    assert pod["podId"] == REDACTED
    # Non-sensitive data is kept
    assert pod["product"] == "SENSE S2"
    assert raw["name"] == "Backyard Pool"
