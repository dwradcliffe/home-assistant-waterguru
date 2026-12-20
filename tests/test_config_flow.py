"""Tests for the WaterGuru config flow."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.waterguru.const import DOMAIN
from custom_components.waterguru.waterguru import WaterGuruApiError, WaterGuruAuthError

from .conftest import PASSWORD, USERNAME


async def test_user_flow_success(
    hass: HomeAssistant, mock_waterguru: MagicMock
) -> None:
    """A valid login creates an entry with a lowercased username."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "User@Example.COM", CONF_PASSWORD: PASSWORD},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"WaterGuru: {USERNAME}"
    assert result["data"] == {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    assert result["result"].unique_id == USERNAME
    mock_waterguru.get.assert_called()


async def test_user_flow_cannot_connect_then_recover(
    hass: HomeAssistant, mock_waterguru: MagicMock
) -> None:
    """An API error shows cannot_connect and the user can retry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    original = mock_waterguru.get.side_effect
    mock_waterguru.get.side_effect = WaterGuruApiError("bad credentials")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    mock_waterguru.get.side_effect = original
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_waterguru: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Configuring the same account twice aborts, regardless of case."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: USERNAME.upper(), CONF_PASSWORD: PASSWORD},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_waterguru.get.assert_not_called()


async def test_user_flow_invalid_auth(
    hass: HomeAssistant, mock_waterguru: MagicMock
) -> None:
    """A rejected password shows invalid_auth."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    mock_waterguru.get.side_effect = WaterGuruAuthError("bad password")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_USERNAME: USERNAME, CONF_PASSWORD: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_reauth_flow(
    hass: HomeAssistant,
    mock_waterguru: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Reauth asks only for the password, saves it, and reloads the entry."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == USERNAME

    with patch(
        "custom_components.waterguru.config_flow.WaterGuru", return_value=mock_waterguru
    ) as client_cls:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new-password"}
        )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert client_cls.call_args.kwargs["username"] == USERNAME
    assert client_cls.call_args.kwargs["password"] == "new-password"
    assert mock_config_entry.data == {CONF_USERNAME: USERNAME, CONF_PASSWORD: "new-password"}


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (WaterGuruAuthError("bad password"), "invalid_auth"),
        (WaterGuruApiError("timeout"), "cannot_connect"),
    ],
)
async def test_reauth_flow_error_then_recover(
    hass: HomeAssistant,
    mock_waterguru: MagicMock,
    mock_config_entry: MockConfigEntry,
    error: Exception,
    expected: str,
) -> None:
    """Reauth shows an error, keeps the old password, and lets the user retry."""
    mock_config_entry.add_to_hass(hass)
    result = await mock_config_entry.start_reauth_flow(hass)

    original = mock_waterguru.get.side_effect
    mock_waterguru.get.side_effect = error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "still-wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": expected}
    assert mock_config_entry.data[CONF_PASSWORD] == PASSWORD

    mock_waterguru.get.side_effect = original
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_PASSWORD] == "new-password"
