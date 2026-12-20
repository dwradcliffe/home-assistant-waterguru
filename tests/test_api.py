"""Tests for the WaterGuru API client (AWS calls are mocked)."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import botocore.exceptions
import pytest
import requests

from custom_components.waterguru.waterguru import WaterGuru, WaterGuruApiError

from .conftest import load_dashboard

MODULE = "custom_components.waterguru.waterguru"
LAMBDA = "https://lambda.us-west-2.amazonaws.com/2015-03-31/functions"


@pytest.fixture
def client() -> WaterGuru:
    """Return an API client."""
    return WaterGuru("user@example.com", "hunter2", session=MagicMock())


@pytest.fixture
def mock_aws() -> Generator[dict[str, MagicMock]]:
    """Mock Cognito / boto3 so authentication succeeds without network access."""
    with (
        patch(f"{MODULE}.boto3") as boto3,
        patch(f"{MODULE}.AWSSRP") as srp,
        patch(f"{MODULE}.Cognito") as cognito,
        patch(f"{MODULE}.AWS4Auth") as aws4auth,
    ):
        srp.return_value.authenticate_user.return_value = {
            "AuthenticationResult": {
                "IdToken": "id",
                "RefreshToken": "refresh",
                "AccessToken": "access",
            }
        }
        cognito.return_value.get_user.return_value._metadata = {"username": "user-1"}
        identity = boto3.client.return_value
        identity.get_id.return_value = {"IdentityId": "identity-1"}
        identity.get_credentials_for_identity.return_value = {
            "Credentials": {
                "AccessKeyId": "AKIA",
                "SecretKey": "secret",
                "SessionToken": "token",
            }
        }
        yield {"srp": srp, "aws4auth": aws4auth}


@pytest.fixture
def mock_request() -> Generator[MagicMock]:
    """Mock requests.request."""
    with patch(f"{MODULE}.requests.request") as req:
        yield req


def test_get(client: WaterGuru, mock_aws, mock_request: MagicMock) -> None:
    """get() authenticates, calls the dashboard Lambda, and builds devices."""
    mock_request.return_value.json.return_value = load_dashboard()

    devices = client.get()

    assert list(devices) == ["wb-1"]
    assert devices["wb-1"].name == "WaterGuru Backyard Pool"
    args, kwargs = mock_request.call_args
    assert args == ("POST", f"{LAMBDA}/prod-getDashboardView/invocations")
    assert kwargs["json"]["userId"] == "user-1"
    assert kwargs["auth"] is mock_aws["aws4auth"].return_value


def test_get_auth_failure(client: WaterGuru, mock_aws, mock_request) -> None:
    """Cognito errors are wrapped in WaterGuruApiError."""
    mock_aws["srp"].return_value.authenticate_user.side_effect = (
        botocore.exceptions.ClientError(
            {"Error": {"Code": "NotAuthorizedException", "Message": "nope"}},
            "InitiateAuth",
        )
    )
    with pytest.raises(WaterGuruApiError):
        client.get()
    mock_request.assert_not_called()


@pytest.mark.parametrize("method", ["get", "reset_cassette", "measure"])
def test_timeout(client: WaterGuru, mock_aws, mock_request, method: str) -> None:
    """Request timeouts are wrapped in WaterGuruApiError."""
    mock_request.side_effect = requests.exceptions.Timeout
    args = () if method == "get" else ("12345",)
    with pytest.raises(WaterGuruApiError, match="Timeout"):
        getattr(client, method)(*args)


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
def test_pod_actions(
    client: WaterGuru,
    mock_aws,
    mock_request: MagicMock,
    method: str,
    function: str,
    expected_body: dict,
    status: int,
) -> None:
    """Pod actions call the right Lambda with an integer podId."""
    mock_request.return_value.status_code = status

    getattr(client, method)("12345")

    args, kwargs = mock_request.call_args
    assert args == ("POST", f"{LAMBDA}/{function}/invocations")
    assert kwargs["json"].items() >= expected_body.items()
    assert kwargs["json"]["reqUserId"] == "user-1"


@pytest.mark.parametrize("method", ["reset_cassette", "measure"])
def test_pod_action_http_error(
    client: WaterGuru, mock_aws, mock_request: MagicMock, method: str
) -> None:
    """Non-2xx responses raise WaterGuruApiError."""
    mock_request.return_value.status_code = 403
    mock_request.return_value.text = "Forbidden"

    with pytest.raises(WaterGuruApiError, match="403 - Forbidden"):
        getattr(client, method)("12345")

