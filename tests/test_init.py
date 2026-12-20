"""Tests for WaterGuru setup, unload, and cassette repair issues."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.waterguru import INTERVAL
from custom_components.waterguru.const import CASSETTE_ISSUE_PREFIX, DOMAIN
from custom_components.waterguru.waterguru import WaterGuruApiError, WaterGuruAuthError

from .conftest import DEVICE_ID, entity_id_for

ISSUE_ID = f"{CASSETTE_ISSUE_PREFIX}{DEVICE_ID}"


def _set_cassette_pct(dashboard: dict[str, Any], pct: int) -> None:
    for r in dashboard["waterBodies"][0]["pods"][0]["refillables"]:
        if r["type"] == "LAB":
            r["pctLeft"] = pct


async def _refresh(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_setup_and_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The entry loads, stores its coordinator, and unloads cleanly."""
    entry = init_integration
    assert entry.state is ConfigEntryState.LOADED
    assert entry.entry_id in hass.data[DOMAIN]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert entry.entry_id not in hass.data[DOMAIN]


async def test_setup_retry_on_api_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
) -> None:
    """An API error during the first refresh puts the entry into retry."""
    mock_waterguru.get.side_effect = WaterGuruApiError("timeout")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY



async def test_setup_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
) -> None:
    """A rejected password during setup fails setup and asks to reauthenticate."""
    mock_waterguru.get.side_effect = WaterGuruAuthError("bad password")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_update_auth_error_starts_reauth(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_waterguru: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rejected password while polling asks to reauthenticate."""
    mock_waterguru.get.side_effect = WaterGuruAuthError("bad password")
    await _refresh(hass, freezer)

    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    assert flows[0]["context"]["entry_id"] == init_integration.entry_id

async def test_update_failure_marks_entities_unavailable(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_waterguru: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Coordinator failures after setup make entities unavailable, then recover."""
    entity_id = entity_id_for(hass, "sensor", f"{DEVICE_ID}_battery")
    assert hass.states.get(entity_id).state == "85"

    original = mock_waterguru.get.side_effect
    mock_waterguru.get.side_effect = WaterGuruApiError("timeout")
    await _refresh(hass, freezer)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    mock_waterguru.get.side_effect = original
    await _refresh(hass, freezer)
    assert hass.states.get(entity_id).state == "85"


async def test_no_issue_when_cassette_has_life(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """No repair issue is raised while the cassette has life left."""
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_issue_created_when_cassette_empty(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
) -> None:
    """An empty cassette at setup raises a fixable repair issue."""
    _set_cassette_pct(dashboard, 0)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None
    assert issue.is_fixable
    assert issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "cassette_empty"
    assert issue.translation_placeholders == {"name": "WaterGuru Backyard Pool"}
    assert issue.data == {"device_id": DEVICE_ID, "name": "WaterGuru Backyard Pool"}


async def test_issue_tracks_cassette_level_across_updates(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    dashboard: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The issue appears when the cassette goes negative and clears on refill."""
    issues = ir.async_get(hass)

    _set_cassette_pct(dashboard, -5)
    await _refresh(hass, freezer)
    assert issues.async_get_issue(DOMAIN, ISSUE_ID) is not None

    _set_cassette_pct(dashboard, 100)
    await _refresh(hass, freezer)
    assert issues.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_issue_cleared_when_device_removed(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    dashboard: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device disappearing from the API clears its issue."""
    issues = ir.async_get(hass)
    _set_cassette_pct(dashboard, 0)
    await _refresh(hass, freezer)
    assert issues.async_get_issue(DOMAIN, ISSUE_ID) is not None

    dashboard["waterBodies"] = []
    await _refresh(hass, freezer)
    assert issues.async_get_issue(DOMAIN, ISSUE_ID) is None


async def test_issue_cleared_on_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_waterguru: MagicMock,
    dashboard: dict[str, Any],
) -> None:
    """Unloading the entry removes its repair issues."""
    _set_cassette_pct(dashboard, 0)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is not None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None
