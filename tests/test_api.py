"""Tests for the WaterGuru API client (AWS and HTTP calls are mocked)."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
import json
from typing import Any
from unittest.mock import MagicMock, patch

import aiohttp
import botocore.exceptions
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from pycognito.exceptions import (
    ForceChangePasswordException,
    SoftwareTokenMFAChallengeException,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.waterguru.waterguru import (
    WaterGuru,
    WaterGuruApiError,
    WaterGuruAuthError,
)

from .conftest import load_dashboard

MODULE = "custom_components.waterguru.waterguru"
LAMBDA = "https://lambda.us-west-2.amazonaws.com/2015-03-31/functions"
DASHBOARD_URL = f"{LAMBDA}/prod-getDashboardView/invocations"


def _client_error(code: str, operation: str = "Op") -> botocore.exceptions.ClientError:
    return botocore.exceptions.ClientError(
        {"Error": {"Code": code, "Message": "nope"}}, operation
    )


def _later(hours: int = 1) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


@pytest.fixture
async def client(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> WaterGuru:
    """Return an API client on Home Assistant's (mocked) aiohttp session."""
    return WaterGuru("user@example.com", "hunter2", session=async_get_clientsession(hass))


@pytest.fixture
def mock_aws() -> Generator[dict[str, Any]]:
    """Mock Cognito / boto3 so authentication succeeds without network access."""
    with (
        patch(f"{MODULE}.boto3") as boto3,
        patch(f"{MODULE}.AWSSRP") as srp,
    ):
        idp = MagicMock()
        identity = MagicMock()
        boto3.session.Session.return_value.client.side_effect = {
            "cognito-idp": idp,
            "cognito-identity": identity,
        }.__getitem__

        srp.return_value.authenticate_user.return_value = {
            "AuthenticationResult": {
                "IdToken": "id",
                "RefreshToken": "refresh",
                "AccessToken": "access",
            }
        }
        idp.initiate_auth.return_value = {
            "AuthenticationResult": {"IdToken": "id2", "AccessToken": "access2"}
        }
        idp.get_user.return_value = {"Username": "user-1"}
        identity.get_id.return_value = {"IdentityId": "identity-1"}
        identity.get_credentials_for_identity.return_value = {
            "Credentials": {
                "AccessKeyId": "AKIA",
                "SecretKey": "secret",
                "SessionToken": "token",
                "Expiration": _later(),
            }
        }
        yield {"boto3": boto3, "srp": srp, "idp": idp, "identity": identity}


def _dashboard_ok(aioclient_mock: AiohttpClientMocker, data: Any = None) -> None:
    aioclient_mock.post(
        DASHBOARD_URL, text=json.dumps(load_dashboard() if data is None else data)
    )


def _sent_json(aioclient_mock: AiohttpClientMocker, index: int = -1) -> dict:
    return json.loads(aioclient_mock.mock_calls[index][2])


async def test_get(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """get() authenticates, calls the dashboard Lambda signed, and builds devices."""
    _dashboard_ok(aioclient_mock)

    devices = await client.get()

    assert list(devices) == ["wb-1"]
    assert devices["wb-1"].name == "WaterGuru Backyard Pool"
    assert aioclient_mock.call_count == 1
    method, url, _, headers = aioclient_mock.mock_calls[0]
    assert (method, str(url)) == ("POST", DASHBOARD_URL)
    assert _sent_json(aioclient_mock)["userId"] == "user-1"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA/")
    assert "/us-west-2/lambda/aws4_request" in headers["Authorization"]
    assert headers["X-Amz-Security-Token"] == "token"
    assert headers["Content-Type"] == "application/x-amz-json-1.0"

    mock_aws["idp"].get_user.assert_called_once_with(AccessToken="access")
    mock_aws["identity"].get_credentials_for_identity.assert_called_once_with(
        IdentityId="identity-1",
        Logins={"cognito-idp.us-west-2.amazonaws.com/us-west-2_icsnuWQWw": "id"},
    )


@pytest.mark.parametrize("pods", [[], None, "missing"])
async def test_get_skips_water_body_without_pod(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, pods
) -> None:
    """Water bodies with no pod are skipped instead of failing the whole update."""
    dashboard = load_dashboard()
    no_pod = {"waterBodyId": "wb-2", "name": "Hot Tub", "status": "GREEN"}
    if pods != "missing":
        no_pod["pods"] = pods
    dashboard["waterBodies"].append(no_pod)
    _dashboard_ok(aioclient_mock, dashboard)

    devices = await client.get()

    assert list(devices) == ["wb-1"]


async def test_auth_uses_private_boto3_session(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """Authentication never touches boto3's process-wide default session."""
    _dashboard_ok(aioclient_mock)

    await client.get()

    boto3 = mock_aws["boto3"]
    boto3.setup_default_session.assert_not_called()
    boto3.client.assert_not_called()
    boto3.session.Session.assert_called_once_with(region_name="us-west-2")
    assert mock_aws["srp"].call_args.kwargs["client"] is mock_aws["idp"]


async def test_credentials_are_cached(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """Calls made while the AWS credentials are valid do not log in again."""
    _dashboard_ok(aioclient_mock)
    aioclient_mock.post(f"{LAMBDA}/prod-measure/invocations", status=202)

    await client.get()
    await client.get()
    await client.measure("12345")

    assert aioclient_mock.call_count == 3
    mock_aws["srp"].return_value.authenticate_user.assert_called_once()
    mock_aws["idp"].initiate_auth.assert_not_called()
    mock_aws["identity"].get_credentials_for_identity.assert_called_once()
    mock_aws["boto3"].session.Session.assert_called_once()


async def test_concurrent_calls_log_in_once(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """A poll and a button press at the same moment share one login."""
    _dashboard_ok(aioclient_mock)
    aioclient_mock.post(f"{LAMBDA}/prod-measure/invocations", status=202)

    await asyncio.gather(client.get(), client.measure("12345"))

    mock_aws["srp"].return_value.authenticate_user.assert_called_once()
    mock_aws["identity"].get_credentials_for_identity.assert_called_once()


async def test_expired_credentials_use_refresh_token(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """Expiring AWS credentials are renewed with the refresh token, not the password."""
    _dashboard_ok(aioclient_mock)
    creds = mock_aws["identity"].get_credentials_for_identity.return_value["Credentials"]
    creds["Expiration"] = datetime.now(timezone.utc) + timedelta(minutes=1)

    await client.get()
    creds["Expiration"] = _later()
    await client.get()

    mock_aws["srp"].return_value.authenticate_user.assert_called_once()
    mock_aws["idp"].initiate_auth.assert_called_once_with(
        ClientId="7pk5du7fitqb419oabb3r92lni",
        AuthFlow="REFRESH_TOKEN_AUTH",
        AuthParameters={"REFRESH_TOKEN": "refresh"},
    )
    assert mock_aws["identity"].get_credentials_for_identity.call_count == 2
    last = mock_aws["identity"].get_credentials_for_identity.call_args.kwargs
    assert list(last["Logins"].values()) == ["id2"]
    # The user and identity ids are looked up once and reused.
    mock_aws["idp"].get_user.assert_called_once()
    mock_aws["identity"].get_id.assert_called_once()


async def test_rejected_refresh_token_falls_back_to_password(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """An expired or revoked refresh token leads to a password login."""
    _dashboard_ok(aioclient_mock)
    creds = mock_aws["identity"].get_credentials_for_identity.return_value["Credentials"]
    creds["Expiration"] = datetime.now(timezone.utc)
    mock_aws["idp"].initiate_auth.side_effect = _client_error("NotAuthorizedException")

    await client.get()
    await client.get()

    mock_aws["idp"].initiate_auth.assert_called_once()
    assert mock_aws["srp"].return_value.authenticate_user.call_count == 2


@pytest.mark.parametrize(
    "error",
    [
        botocore.exceptions.EndpointConnectionError(endpoint_url="https://x"),
        _client_error("TooManyRequestsException"),
    ],
    ids=["no_network", "throttled"],
)
async def test_refresh_other_error_is_api_error(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, error
) -> None:
    """A refresh that fails for another reason is an API error, not an auth error."""
    _dashboard_ok(aioclient_mock)
    creds = mock_aws["identity"].get_credentials_for_identity.return_value["Credentials"]
    creds["Expiration"] = datetime.now(timezone.utc)
    await client.get()

    mock_aws["idp"].initiate_auth.side_effect = error
    with pytest.raises(WaterGuruApiError) as exc:
        await client.get()
    assert not isinstance(exc.value, WaterGuruAuthError)


async def test_403_gets_new_credentials_and_retries(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """A 403 from Lambda renews the credentials and retries once."""
    responses = iter([(403, "Forbidden"), (200, json.dumps(load_dashboard()))])

    async def respond(method, url, data):
        status, text = next(responses)
        return AiohttpClientMockResponse(method, url, status=status, text=text)

    aioclient_mock.post(DASHBOARD_URL, side_effect=respond)

    devices = await client.get()

    assert list(devices) == ["wb-1"]
    assert aioclient_mock.call_count == 2
    assert mock_aws["identity"].get_credentials_for_identity.call_count == 2
    mock_aws["srp"].return_value.authenticate_user.assert_called_once()
    mock_aws["idp"].initiate_auth.assert_called_once()


@pytest.mark.parametrize(
    "error",
    [
        _client_error("NotAuthorizedException", "InitiateAuth"),
        _client_error("UserNotFoundException", "InitiateAuth"),
        _client_error("PasswordResetRequiredException", "InitiateAuth"),
        ForceChangePasswordException("change it"),
    ],
    ids=["not_authorized", "no_user", "reset_required", "force_change"],
)
async def test_login_rejected_is_auth_error(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, error
) -> None:
    """Login rejections raise WaterGuruAuthError so Home Assistant asks to reauthenticate."""
    mock_aws["srp"].return_value.authenticate_user.side_effect = error
    with pytest.raises(WaterGuruAuthError):
        await client.get()
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    "break_auth",
    [
        lambda aws: setattr(
            aws["idp"].get_user, "side_effect", _client_error("ResourceNotFoundException")
        ),
        lambda aws: setattr(
            aws["identity"].get_id, "side_effect", _client_error("ResourceNotFoundException")
        ),
        lambda aws: setattr(
            aws["identity"].get_credentials_for_identity,
            "side_effect",
            _client_error("NotAuthorizedException"),
        ),
        lambda aws: setattr(
            aws["identity"].get_id,
            "side_effect",
            botocore.exceptions.EndpointConnectionError(endpoint_url="https://x"),
        ),
        lambda aws: setattr(
            aws["srp"].return_value.authenticate_user,
            "side_effect",
            _client_error("TooManyRequestsException"),
        ),
        lambda aws: setattr(
            aws["srp"].return_value.authenticate_user,
            "side_effect",
            SoftwareTokenMFAChallengeException("MFA", {}),
        ),
    ],
    ids=["get_user", "get_id", "get_credentials", "no_network", "throttled", "mfa"],
)
async def test_auth_step_failure(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, break_auth
) -> None:
    """Other authentication failures are API errors, not reauth triggers."""
    break_auth(mock_aws)
    with pytest.raises(WaterGuruApiError, match="Authentication failed") as exc:
        await client.get()
    assert not isinstance(exc.value, WaterGuruAuthError)
    assert aioclient_mock.call_count == 0


def _mock_all(aioclient_mock: AiohttpClientMocker, **kwargs) -> None:
    for function in ("prod-getDashboardView", "prod-managePod", "prod-measure"):
        aioclient_mock.post(f"{LAMBDA}/{function}/invocations", **kwargs)


async def _call(client: WaterGuru, method: str) -> None:
    args = () if method == "get" else ("12345",)
    await getattr(client, method)(*args)


@pytest.mark.parametrize("method", ["get", "reset_cassette", "measure"])
async def test_connection_error(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, method: str
) -> None:
    """Connection errors are wrapped in WaterGuruApiError."""
    _mock_all(aioclient_mock, exc=aiohttp.ClientConnectionError("refused"))
    with pytest.raises(WaterGuruApiError, match="refused"):
        await _call(client, method)


@pytest.mark.parametrize("method", ["get", "reset_cassette", "measure"])
async def test_timeout(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, method: str
) -> None:
    """Request timeouts are wrapped in WaterGuruApiError."""
    _mock_all(aioclient_mock, exc=TimeoutError())
    with pytest.raises(WaterGuruApiError, match="Timeout"):
        await _call(client, method)


async def test_get_http_error(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """A non-2xx dashboard response raises WaterGuruApiError."""
    aioclient_mock.post(DASHBOARD_URL, status=500, text="Internal Server Error")
    with pytest.raises(WaterGuruApiError, match="500 - Internal Server Error"):
        await client.get()
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"errorMessage": "Task timed out", "errorType": "Runtime.ExitError"},
        {"waterBodies": None},
        ["not", "a", "dict"],
    ],
)
async def test_get_unexpected_payload(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, payload
) -> None:
    """A Lambda error body or other unexpected payload raises WaterGuruApiError."""
    _dashboard_ok(aioclient_mock, payload)
    with pytest.raises(WaterGuruApiError, match="Unexpected response"):
        await client.get()


async def test_get_invalid_json(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker
) -> None:
    """A non-JSON body raises WaterGuruApiError."""
    aioclient_mock.post(DASHBOARD_URL, text="<html>")
    with pytest.raises(WaterGuruApiError, match="Invalid response"):
        await client.get()


@pytest.mark.parametrize(
    ("method", "function", "expected_body"),
    [
        (
            "reset_cassette",
            "prod-managePod",
            {"podId": 12345, "refillableReq": {"padPctLeft": 100}},
        ),
        (
            "measure",
            "prod-measure",
            {"podId": 12345, "asapReq": {"bleRange": False, "doOnce": True}},
        ),
    ],
)
@pytest.mark.parametrize("status", [200, 202])
async def test_pod_actions(
    client: WaterGuru,
    mock_aws,
    aioclient_mock: AiohttpClientMocker,
    method: str,
    function: str,
    expected_body: dict,
    status: int,
) -> None:
    """Pod actions call the right Lambda with an integer podId."""
    aioclient_mock.post(f"{LAMBDA}/{function}/invocations", status=status)

    await getattr(client, method)("12345")

    assert aioclient_mock.call_count == 1
    assert str(aioclient_mock.mock_calls[0][1]) == f"{LAMBDA}/{function}/invocations"
    body = _sent_json(aioclient_mock)
    assert body.items() >= expected_body.items()
    assert body["reqUserId"] == "user-1"


@pytest.mark.parametrize("method", ["reset_cassette", "measure"])
async def test_pod_action_http_error(
    client: WaterGuru, mock_aws, aioclient_mock: AiohttpClientMocker, method: str
) -> None:
    """Non-2xx responses raise WaterGuruApiError (403 after one retry)."""
    _mock_all(aioclient_mock, status=403, text="Forbidden")

    with pytest.raises(WaterGuruApiError, match="403 - Forbidden"):
        await _call(client, method)
    assert aioclient_mock.call_count == 2
