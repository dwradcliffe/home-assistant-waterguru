import logging

from aiohttp import ClientSession
import boto3
import botocore
import requests
from requests_aws4auth import AWS4Auth
from pycognito import Cognito
from pycognito.aws_srp import AWSSRP
from pycognito.exceptions import WarrantException

from .waterguru_device import WaterGuruDevice

_LOGGER = logging.getLogger(__name__)

_LAMBDA_URL = "https://lambda.us-west-2.amazonaws.com/2015-03-31/functions/{}/invocations"
_HEADERS = {'User-Agent': 'aws-sdk-iOS/2.24.3 iOS/14.7.1 en_US invoker', 'Content-Type': 'application/x-amz-json-1.0'}

class WaterGuruApiError(Exception):
    """Raised when an error occurs while accessing the WaterGuru API."""

class WaterGuru:
    """WaterGuru API wrapper."""

    def __init__(self, username: str, password: str, session: ClientSession):
        """Initialize the API wrapper."""
        self._username = username
        self._password = password
        self._session = session

    def _get_auth_and_user(self):
        """Handle AWS Cognito authentication and return auth object and userId."""
        try:
            return self._authenticate()
        except (
            botocore.exceptions.BotoCoreError,
            botocore.exceptions.ClientError,
            WarrantException,
            NotImplementedError,
        ) as e:
            raise WaterGuruApiError(f"Authentication failed: {e}") from e

    def _authenticate(self):
        """Run the Cognito login and exchange tokens for AWS credentials."""
        region_name = "us-west-2"
        pool_id = "us-west-2_icsnuWQWw"
        identity_pool_id = "us-west-2:691e3287-5776-40f2-a502-759de65a8f1c"
        client_id = "7pk5du7fitqb419oabb3r92lni"
        idp_pool = "cognito-idp.us-west-2.amazonaws.com/" + pool_id

        # Use a private session: boto3's default session is process-wide (shared
        # with anything else in Home Assistant using boto3) and creating clients
        # from it is not thread-safe.
        boto_session = boto3.session.Session(region_name=region_name)
        client = boto_session.client('cognito-idp')
        aws = AWSSRP(username=self._username, password=self._password, pool_id=pool_id, client_id=client_id, client=client)

        tokens = aws.authenticate_user()

        id_token = tokens['AuthenticationResult']['IdToken']
        refresh_token = tokens['AuthenticationResult']['RefreshToken']
        access_token = tokens['AuthenticationResult']['AccessToken']

        u = Cognito(pool_id, client_id, id_token=id_token, refresh_token=refresh_token, access_token=access_token, session=boto_session)
        user = u.get_user()
        userId = user._metadata['username']

        identity_client = boto_session.client('cognito-identity')
        identity_response = identity_client.get_id(IdentityPoolId=identity_pool_id)
        identity_id = identity_response['IdentityId']

        credentials_response = identity_client.get_credentials_for_identity(IdentityId=identity_id, Logins={idp_pool:id_token})
        credentials = credentials_response['Credentials']

        auth = AWS4Auth(
            credentials['AccessKeyId'],
            credentials['SecretKey'],
            region_name,
            'lambda',
            session_token=credentials['SessionToken']
        )

        return auth, userId

    def _invoke(self, auth: AWS4Auth, function: str, body: dict, action: str) -> requests.Response:
        """Invoke a WaterGuru Lambda function and return the successful response."""
        try:
            response = requests.request(
                'POST', _LAMBDA_URL.format(function), auth=auth, json=body, headers=_HEADERS, timeout=9.9
            )
        except requests.exceptions.Timeout as e:
            raise WaterGuruApiError("Timeout while accessing WaterGuru API") from e
        except requests.exceptions.RequestException as e:
            raise WaterGuruApiError(f"Error while accessing WaterGuru API: {e}") from e

        if response.status_code not in (200, 202):
            raise WaterGuruApiError(f"Failed to {action}: {response.status_code} - {response.text}")
        return response

    def get(self):
        """Get the latest data from the WaterGuru API."""
        _LOGGER.info("Fetching data from WaterGuru API...")

        auth, userId = self._get_auth_and_user()
        body = {"userId": userId, "clientType": "WEB_APP", "clientVersion": "0.2.3", "clip": False}
        response = self._invoke(auth, 'prod-getDashboardView', body, "fetch data")

        try:
            data = response.json()
        except ValueError as e:
            raise WaterGuruApiError(f"Invalid response from WaterGuru API: {response.text}") from e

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

    def reset_cassette(self, pod_id: str) -> None:
        """Reset the cassette percentage to 100% via AWS Lambda invocation."""
        _LOGGER.info("Resetting cassette on WaterGuru pod %s...", pod_id)

        auth, userId = self._get_auth_and_user()
        body = {
            "podId": int(pod_id),
            "refillableReq": {
                "padPctLeft": 100
            },
            "clientType": "WEB_APP",
            "clientVersion": "0.2.3",
            "reqUserId": userId,
        }
        self._invoke(auth, 'prod-managePod', body, "reset cassette")

    def measure(self, pod_id: str) -> None:
        """Trigger a manual measurement via AWS Lambda invocation."""
        _LOGGER.info("Triggering manual measurement on WaterGuru pod %s...", pod_id)

        auth, userId = self._get_auth_and_user()
        body = {
            "asapReq": {
                "bleRange": False,
                "doOnce": True
            },
            "podId": int(pod_id),
            "clientType": "WEB_APP",
            "clientVersion": "0.2.3",
            "reqUserId": userId,
        }
        self._invoke(auth, 'prod-measure', body, "trigger measurement")
