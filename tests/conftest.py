"""Shared fixtures for WaterGuru tests."""

from __future__ import annotations

from collections.abc import Generator
import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.waterguru import _cassette_known_devices
from custom_components.waterguru.const import DOMAIN
from custom_components.waterguru.waterguru import WaterGuruDevice

FIXTURES = Path(__file__).parent / "fixtures"

USERNAME = "user@example.com"
PASSWORD = "hunter2"
DEVICE_ID = "wb-1"
POD_ID = "12345"


def load_dashboard() -> dict[str, Any]:
    """Load a fresh copy of the dashboard API response."""
    return json.loads((FIXTURES / "dashboard.json").read_text())


def build_devices(dashboard: dict[str, Any]) -> dict[str, WaterGuruDevice]:
    """Build devices the same way WaterGuru.get() does."""
    return {
        wb["waterBodyId"]: WaterGuruDevice(copy.deepcopy(wb))
        for wb in dashboard["waterBodies"]
    }


def entity_id_for(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    """Look up an entity_id by unique_id, failing loudly if missing."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None, f"no {platform} entity with unique_id {unique_id}"
    return entity_id


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Allow loading custom_components in every test."""


@pytest.fixture(autouse=True)
def reset_module_state() -> Generator[None]:
    """Clear module-level caches between tests."""
    yield
    _cassette_known_devices.clear()


@pytest.fixture
def dashboard() -> dict[str, Any]:
    """Return mutable dashboard data; tests can edit it before setup."""
    return load_dashboard()


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a WaterGuru config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"WaterGuru: {USERNAME}",
        unique_id=USERNAME,
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )


@pytest.fixture
def mock_waterguru(dashboard: dict[str, Any]) -> Generator[MagicMock]:
    """Patch the WaterGuru API client everywhere it is constructed.

    get() rebuilds devices from the `dashboard` fixture on each call, so a test
    can mutate `dashboard` and trigger a coordinator refresh to simulate new data.
    """
    client = MagicMock()
    client.get = AsyncMock(side_effect=lambda: build_devices(dashboard))
    client.reset_cassette = AsyncMock()
    client.measure = AsyncMock()
    with (
        patch("custom_components.waterguru.WaterGuru", return_value=client),
        patch("custom_components.waterguru.config_flow.WaterGuru", return_value=client),
    ):
        yield client


@pytest.fixture
def enable_all_entities() -> Generator[None]:
    """Make entities that are disabled by default get enabled."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        yield


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_waterguru: MagicMock
) -> MockConfigEntry:
    """Set up the integration and return its config entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry
