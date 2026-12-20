"""Tests for the WaterGuru cassette repair flow."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.waterguru.const import CASSETTE_ISSUE_PREFIX, DOMAIN
from custom_components.waterguru.waterguru import WaterGuruApiError

from .conftest import DEVICE_ID, POD_ID

ISSUE_ID = f"{CASSETTE_ISSUE_PREFIX}{DEVICE_ID}"


@pytest.fixture
async def empty_cassette_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
) -> MockConfigEntry:
    """Set up repairs and the integration with an empty cassette."""
    dashboard["waterBodies"][0]["pods"][0]["refillables"][1]["pctLeft"] = 0
    assert await async_setup_component(hass, "repairs", {})
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None
    return mock_config_entry


async def _start_flow(hass: HomeAssistant) -> dict[str, Any]:
    manager = repairs_flow_manager(hass)
    assert manager is not None
    return await manager.async_init(DOMAIN, data={"issue_id": ISSUE_ID})


async def test_menu(hass: HomeAssistant, empty_cassette_entry: MockConfigEntry) -> None:
    """The fix flow opens with a confirm/ignore menu."""
    result = await _start_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["confirm", "ignore"]
    assert result["description_placeholders"] == {"name": "WaterGuru Backyard Pool"}


async def test_confirm_resets_cassette(
    hass: HomeAssistant,
    empty_cassette_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
) -> None:
    """Confirming presses the reset button and resolves the issue."""
    manager = repairs_flow_manager(hass)
    result = await _start_flow(hass)
    result = await manager.async_configure(result["flow_id"], {"next_step_id": "confirm"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"

    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_waterguru.reset_cassette.assert_called_once_with(POD_ID)
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_confirm_button_missing(
    hass: HomeAssistant,
    empty_cassette_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
) -> None:
    """If the reset button entity is gone, the flow aborts."""
    registry = er.async_get(hass)
    button_id = registry.async_get_entity_id(
        "button", DOMAIN, f"{DEVICE_ID}_replace_cassette"
    )
    registry.async_remove(button_id)

    manager = repairs_flow_manager(hass)
    result = await _start_flow(hass)
    result = await manager.async_configure(result["flow_id"], {"next_step_id": "confirm"})
    result = await manager.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "entity_not_found"
    mock_waterguru.reset_cassette.assert_not_called()


async def test_confirm_reset_fails(
    hass: HomeAssistant,
    empty_cassette_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
) -> None:
    """A failed reset aborts the flow with the error and keeps the issue."""
    mock_waterguru.reset_cassette.side_effect = WaterGuruApiError("boom")

    manager = repairs_flow_manager(hass)
    result = await _start_flow(hass)
    result = await manager.async_configure(result["flow_id"], {"next_step_id": "confirm"})
    result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reset_failed"
    assert result["description_placeholders"] == {
        "error": "Failed to reset cassette: boom"
    }
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None


async def test_ignore(
    hass: HomeAssistant, empty_cassette_entry: MockConfigEntry
) -> None:
    """Ignoring dismisses the issue without deleting it."""
    manager = repairs_flow_manager(hass)
    result = await _start_flow(hass)
    result = await manager.async_configure(result["flow_id"], {"next_step_id": "ignore"})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "ignored"
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.dismissed_version is not None


async def test_ignore_after_issue_deleted(
    hass: HomeAssistant, empty_cassette_entry: MockConfigEntry
) -> None:
    """Ignoring an issue that was deleted while the flow was open still aborts."""
    manager = repairs_flow_manager(hass)
    result = await _start_flow(hass)
    ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)

    result = await manager.async_configure(result["flow_id"], {"next_step_id": "ignore"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "ignored"
