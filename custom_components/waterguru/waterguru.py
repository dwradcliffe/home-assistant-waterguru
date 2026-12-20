"""WaterGuru API client."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout
import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
import botocore.exceptions
from pycognito.aws_srp import AWSSRP
from pycognito.exceptions import ForceChangePasswordException, WarrantException

from .waterguru_device import WaterGuruDevice

_LOGGER = logging.getLogger(__name__)

_REGION = "us-west-2"
_USER_POOL_ID = "us-west-2_icsnuWQWw"
_IDENTITY_POOL_ID = "us-west-2:691e3287-5776-40f2-a502-759de65a8f1c"
_CLIENT_ID = "7pk5du7fitqb419oabb3r92lni"
_LOGIN_PROVIDER = f"cognito-idp.{_REGION}.amazonaws.com/{_USER_POOL_ID}"

_LAMBDA_URL = "https://lambda.us-west-2.amazonaws.com/2015-03-31/functions/{}/invocations"
_HEADERS = {'User-Agent': 'aws-sdk-iOS/2.24.3 iOS/14.7.1 en_US invoker', 'Content-Type': 'application/x-amz-json-1.0'}
_TIMEOUT = ClientTimeout(total=10)

# Get new AWS credentials this long before the current ones expire.
_EXPIRY_MARGIN = timedelta(minutes=5)

# Cognito error codes from a password login that mean the stored credentials
# no longer work and the user has to do something about it.
_AUTH_ERROR_CODES = {
    "NotAuthorizedException",
    "UserNotFoundException",
    "UserNotConfirmedException",
    "PasswordResetRequiredException",
}


class WaterGuruApiError(Exception):
    """Raised when an error occurs while accessing the WaterGuru API."""


class WaterGuruAuthError(WaterGuruApiError):
    """Raised when WaterGuru rejects the username or password."""


def _error_code(err: botocore.exceptions.ClientError) -> str | None:
    return err.response.get("Error", {}).get("Code")


class WaterGuru:
    """WaterGuru API wrapper.

    Logs in with the password once, then keeps the Cognito refresh token and
    the temporary AWS credentials it yields, so later calls only sign requests.
    When the AWS credentials expire it uses the refresh token, and only falls
    back to the password if Cognito rejects that.
    """

    def __init__(self, username: str, password: str, session: ClientSession) -> None:
        """Initialize the API wrapper."""
        self._username = username
        self._password = password
        self._session = session
        self._lock = asyncio.Lock()

        self._idp: Any = None
        self._identity: Any = None
        self._refresh_token: str | None = None
        self._user_id: str | None = None
        self._identity_id: str | None = None
        self._credentials: Credentials | None = None
        self._credentials_expire = datetime.min.replace(tzinfo=timezone.utc)

    async def _async_get_credentials(self) -> tuple[Credentials, str]:
        """Return valid AWS credentials and the WaterGuru user id."""
        # The lock keeps a poll and a button press from both logging in.
        async with self._lock:
            if (
                self._credentials is None
                or self._credentials_expire - _EXPIRY_MARGIN <= datetime.now(timezone.utc)
            ):
                await asyncio.get_running_loop().run_in_executor(None, self._authenticate)
            assert self._credentials is not None and self._user_id is not None
            return self._credentials, self._user_id

    def _authenticate(self) -> None:
        """Get new AWS credentials. Blocking: boto3 does synchronous I/O."""
        try:
            self._do_authenticate()
        except (
            botocore.exceptions.BotoCoreError,
            botocore.exceptions.ClientError,
            WarrantException,
            NotImplementedError,
        ) as e:
            raise WaterGuruApiError(f"Authentication failed: {e}") from e

    def _do_authenticate(self) -> None:
        if self._idp is None:
            # Use a private session: boto3's default session is process-wide
            # (shared with anything else in Home Assistant using boto3) and
            # creating clients from it is not thread-safe.
            boto_session = boto3.session.Session(region_name=_REGION)
            self._idp = boto_session.client("cognito-idp")
            self._identity = boto_session.client("cognito-identity")

        tokens = self._refresh() if self._refresh_token else None
        if tokens is None:
            tokens = self._login()

        if self._user_id is None:
            self._user_id = self._idp.get_user(AccessToken=tokens["AccessToken"])["Username"]
        if self._identity_id is None:
            self._identity_id = self._identity.get_id(IdentityPoolId=_IDENTITY_POOL_ID)["IdentityId"]

        creds = self._identity.get_credentials_for_identity(
            IdentityId=self._identity_id,
            Logins={_LOGIN_PROVIDER: tokens["IdToken"]},
        )["Credentials"]
        self._credentials = Credentials(creds["AccessKeyId"], creds["SecretKey"], creds["SessionToken"])
        self._credentials_expire = creds["Expiration"]

    def _login(self) -> dict[str, Any]:
        """Log in with the username and password and return the Cognito tokens."""
        _LOGGER.debug("Logging in to WaterGuru with password")
        srp = AWSSRP(
            username=self._username,
            password=self._password,
            pool_id=_USER_POOL_ID,
            client_id=_CLIENT_ID,
            client=self._idp,
        )
        try:
            result = srp.authenticate_user()["AuthenticationResult"]
        except ForceChangePasswordException as e:
            raise WaterGuruAuthError("WaterGuru requires a password change") from e
        except botocore.exceptions.ClientError as e:
            if _error_code(e) in _AUTH_ERROR_CODES:
                raise WaterGuruAuthError(f"Invalid credentials: {e}") from e
            raise
        self._refresh_token = result["RefreshToken"]
        return result

    def _refresh(self) -> dict[str, Any] | None:
        """Get new Cognito tokens with the refresh token, or None if it was rejected."""
        _LOGGER.debug("Refreshing WaterGuru tokens")
        try:
            result = self._idp.initiate_auth(
                ClientId=_CLIENT_ID,
                AuthFlow="REFRESH_TOKEN_AUTH",
                AuthParameters={"REFRESH_TOKEN": self._refresh_token},
            )["AuthenticationResult"]
        except botocore.exceptions.ClientError as e:
            if _error_code(e) != "NotAuthorizedException":
                raise
            # Expired or revoked: log in with the password instead.
            self._refresh_token = None
            return None
        # Cognito only returns a new refresh token if rotation is enabled.
        self._refresh_token = result.get("RefreshToken", self._refresh_token)
        return result

    async def _invoke(
        self, function: str, build_body: Callable[[str], dict[str, Any]], action: str
    ) -> str:
        """Invoke a WaterGuru Lambda function and return the response body.

        build_body gets the WaterGuru user id and returns the request body.
        """
        url = _LAMBDA_URL.format(function)

        for attempt in (1, 2):
            credentials, user_id = await self._async_get_credentials()
            payload = json.dumps(build_body(user_id)).encode()
            request = AWSRequest(method="POST", url=url, data=payload, headers=dict(_HEADERS))
            SigV4Auth(credentials, "lambda", _REGION).add_auth(request)
            try:
                async with self._session.post(
                    url, data=payload, headers=dict(request.headers.items()), timeout=_TIMEOUT
                ) as response:
                    status = response.status
                    text = await response.text()
            except TimeoutError as e:
                raise WaterGuruApiError("Timeout while accessing WaterGuru API") from e
            except ClientError as e:
                raise WaterGuruApiError(f"Error while accessing WaterGuru API: {e}") from e

            if status == 403 and attempt == 1:
                # The credentials may have been invalidated before they were
                # due to expire; get new ones and try once more.
                _LOGGER.debug("WaterGuru API returned 403, getting new credentials")
                self._credentials = None
                continue
            if status not in (200, 202):
                raise WaterGuruApiError(f"Failed to {action}: {status} - {text}")
            return text

        raise AssertionError("unreachable")  # pragma: no cover

    async def get(self) -> dict[str, WaterGuruDevice]:
        """Get the latest data from the WaterGuru API."""
        _LOGGER.info("Fetching data from WaterGuru API...")

        text = await self._invoke(
            'prod-getDashboardView',
            lambda user_id: {"userId": user_id, "clientType": "WEB_APP", "clientVersion": "0.2.3", "clip": False},
            "fetch data",
        )

        try:
            data = json.loads(text)
        except ValueError as e:
            raise WaterGuruApiError(f"Invalid response from WaterGuru API: {text}") from e

        # A Lambda that fails still returns 200, with the error in the body.
        if not isinstance(data, dict) or not isinstance(data.get('waterBodies'), list):
            raise WaterGuruApiError(f"Unexpected response from WaterGuru API: {data}")

        devices = {}
        for waterBodyData in data['waterBodies']:
            # A water body with no paired pod has no readings and nothing the
            # buttons could act on, and WaterGuruDevice expects a pod.
            if not waterBodyData.get('pods'):
                _LOGGER.debug("Skipping water body %s with no pod", waterBodyData.get('name'))
                continue
            devices[waterBodyData['waterBodyId']] = WaterGuruDevice(waterBodyData)
        return devices

    async def reset_cassette(self, pod_id: str) -> None:
        """Reset the cassette percentage to 100% via AWS Lambda invocation."""
        _LOGGER.info("Resetting cassette on WaterGuru pod %s...", pod_id)

        pod = int(pod_id)
        await self._invoke(
            'prod-managePod',
            lambda user_id: {
                "podId": pod,
                "refillableReq": {
                    "padPctLeft": 100
                },
                "clientType": "WEB_APP",
                "clientVersion": "0.2.3",
                "reqUserId": user_id,
            },
            "reset cassette",
        )

    async def measure(self, pod_id: str) -> None:
        """Trigger a manual measurement via AWS Lambda invocation."""
        _LOGGER.info("Triggering manual measurement on WaterGuru pod %s...", pod_id)

        pod = int(pod_id)
        await self._invoke(
            'prod-measure',
            lambda user_id: {
                "asapReq": {
                    "bleRange": False,
                    "doOnce": True
                },
                "podId": pod,
                "clientType": "WEB_APP",
                "clientVersion": "0.2.3",
                "reqUserId": user_id,
            },
            "trigger measurement",
        )
