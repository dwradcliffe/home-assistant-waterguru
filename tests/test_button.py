"""Tests for WaterGuru buttons and the override switch."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.waterguru.waterguru import WaterGuruApiError, WaterGuruAuthError

from .conftest import DEVICE_ID, POD_ID, entity_id_for


def _set_cassette(dashboard: dict[str, Any], pct: int, text: str | None) -> None:
    lab = dashboard["waterBodies"][0]["pods"][0]["refillables"][1]
    lab["pctLeft"] = pct
    if text is None:
        lab.pop("timeLeftText", None)
    else:
        lab["timeLeftText"] = text


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _press(hass: HomeAssistant, key: str) -> None:
    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id_for(hass, "button", f"{DEVICE_ID}_{key}")},
        blocking=True,
    )
    await hass.async_block_till_done()


def _override_entity_id(hass: HomeAssistant) -> str:
    return entity_id_for(hass, "switch", f"{DEVICE_ID}_cassette_override")


async def _set_override(hass: HomeAssistant, on: bool) -> None:
    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON if on else SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: _override_entity_id(hass)},
        blocking=True,
    )


# --- Override switch ---------------------------------------------------------


async def test_override_switch_disabled_by_default(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The override switch is disabled by default."""
    entry = er.async_get(hass).async_get(_override_entity_id(hass))
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_override_switch_toggles(
    hass: HomeAssistant,
    enable_all_entities: None,
    init_integration: MockConfigEntry,
) -> None:
    """The override switch can be turned on and off."""
    entity_id = _override_entity_id(hass)
    assert hass.states.get(entity_id).state == STATE_OFF

    await _set_override(hass, True)
    assert hass.states.get(entity_id).state == STATE_ON

    await _set_override(hass, False)
    assert hass.states.get(entity_id).state == STATE_OFF


# --- Manual measurement button ----------------------------------------------


async def test_measure_button(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_waterguru: MagicMock
) -> None:
    """Pressing the measure button calls the API with the pod id."""
    await _press(hass, "manual_measurement")
    mock_waterguru.measure.assert_called_once_with(POD_ID)


async def test_measure_button_api_error(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_waterguru: MagicMock
) -> None:
    """API errors from a measurement are raised as HomeAssistantError."""
    mock_waterguru.measure.side_effect = WaterGuruApiError("boom")

    with pytest.raises(HomeAssistantError, match="Failed to trigger measurement: boom"):
        await _press(hass, "manual_measurement")



@pytest.mark.parametrize(
    ("button", "method"),
    [("manual_measurement", "measure"), ("replace_cassette", "reset_cassette")],
)
async def test_button_auth_error_starts_reauth(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
    button: str,
    method: str,
) -> None:
    """A rejected password during a button press starts the reauth flow."""
    _set_cassette(dashboard, 0, None)
    await hass.data["waterguru"][init_integration.entry_id].async_refresh()
    getattr(mock_waterguru, method).side_effect = WaterGuruAuthError("bad password")

    with pytest.raises(HomeAssistantError, match="bad password"):
        await _press(hass, button)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    assert flows[0]["context"]["entry_id"] == init_integration.entry_id

async def test_measure_button_device_missing(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_waterguru: MagicMock
) -> None:
    """Pressing when the device has no data raises."""
    hass.data["waterguru"][init_integration.entry_id].data.clear()

    with pytest.raises(HomeAssistantError, match="Device data not available"):
        await _press(hass, "manual_measurement")
    mock_waterguru.measure.assert_not_called()


# --- Replace cassette button ------------------------------------------------


@pytest.mark.parametrize("pct", [0, -3])
async def test_reset_button_when_empty(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
    pct: int,
) -> None:
    """An empty cassette can be reset, and data is refreshed afterwards."""
    _set_cassette(dashboard, pct, "0 days left")
    await _setup(hass, mock_config_entry)
    calls_before = mock_waterguru.get.call_count

    await _press(hass, "replace_cassette")

    mock_waterguru.reset_cassette.assert_called_once_with(POD_ID)
    assert mock_waterguru.get.call_count > calls_before


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("7 weeks left", "Cannot replace: 49 days remaining."),
        (None, "Cannot replace: 40% remaining."),
    ],
)
async def test_reset_button_blocked_with_life_left(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
    text: str | None,
    message: str,
) -> None:
    """Resetting a cassette with life left is refused unless overridden."""
    _set_cassette(dashboard, 40, text)
    await _setup(hass, mock_config_entry)

    with pytest.raises(HomeAssistantError, match=message):
        await _press(hass, "replace_cassette")
    mock_waterguru.reset_cassette.assert_not_called()


async def test_reset_button_with_override(
    hass: HomeAssistant,
    enable_all_entities: None,
    init_integration: MockConfigEntry,
    mock_waterguru: MagicMock,
) -> None:
    """With the override on, reset proceeds and the override turns itself off."""
    await _set_override(hass, True)

    await _press(hass, "replace_cassette")

    mock_waterguru.reset_cassette.assert_called_once_with(POD_ID)
    assert hass.states.get(_override_entity_id(hass)).state == STATE_OFF


async def test_reset_button_failure_keeps_override(
    hass: HomeAssistant,
    enable_all_entities: None,
    init_integration: MockConfigEntry,
    mock_waterguru: MagicMock,
) -> None:
    """A failed reset leaves the override on so the user can retry."""
    await _set_override(hass, True)
    mock_waterguru.reset_cassette.side_effect = WaterGuruApiError("boom")

    with pytest.raises(HomeAssistantError, match="Failed to reset cassette: boom"):
        await _press(hass, "replace_cassette")

    assert hass.states.get(_override_entity_id(hass)).state == STATE_ON


async def test_reset_button_device_missing(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_waterguru: MagicMock
) -> None:
    """Pressing when the device has no data raises."""
    hass.data["waterguru"][init_integration.entry_id].data.clear()

    with pytest.raises(HomeAssistantError, match="Device data not available"):
        await _press(hass, "replace_cassette")
    mock_waterguru.reset_cassette.assert_not_called()


async def test_entity_ids_use_device_name(
    hass: HomeAssistant,
    enable_all_entities: None,
    init_integration: MockConfigEntry,
) -> None:
    """Button and switch entity IDs use the pool name, not the account title."""
    assert entity_id_for(hass, "button", f"{DEVICE_ID}_replace_cassette") == (
        "button.waterguru_backyard_pool_replace_cassette"
    )
    assert entity_id_for(hass, "button", f"{DEVICE_ID}_manual_measurement") == (
        "button.waterguru_backyard_pool_manual_measurement"
    )
    assert _override_entity_id(hass) == (
        "switch.waterguru_backyard_pool_temporarily_allow_early_cassette_replacement"
    )
