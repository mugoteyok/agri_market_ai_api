from unittest.mock import Mock, patch
import base64

from services import mtn_service


BASE_URL = "https://momoapi.momo.africa"


def _response():
    response = Mock()
    response.status_code = 200
    response.json.return_value = {"access_token": "test-access-token"}
    return response


def test_collection_new_platform_uses_user_id_and_credential_token():
    response = _response()
    with (
        patch.object(mtn_service, "validate_collection_config"),
        patch.object(mtn_service.requests, "post", return_value=response) as post,
        patch.multiple(
            mtn_service,
            MTN_BASE_URL=BASE_URL,
            MTN_COLLECTION_USER_ID="new-collection-id",
            MTN_COLLECTION_CREDENTIAL_TOKEN="new-collection-token",
            MTN_COLLECTION_SUBSCRIPTION_KEY="collection-sub-key",
            MTN_API_USER="legacy-user",
            MTN_API_KEY="legacy-key",
            MTN_ENVIRONMENT="mtnuganda",
        ),
    ):
        token = mtn_service.get_access_token()

    encoded = base64.b64encode(
        b"new-collection-id:new-collection-token"
    ).decode("utf-8")
    post.assert_called_once_with(
        BASE_URL + "/collection/token/",
        headers={
            "Authorization": f"Basic {encoded}",
            "Ocp-Apim-Subscription-Key": "collection-sub-key",
            "X-Target-Environment": "mtnuganda",
        },
        timeout=30,
    )
    assert token == "test-access-token"


def test_disbursement_new_platform_uses_user_id_and_credential_token():
    response = _response()
    with (
        patch.object(mtn_service, "validate_disbursement_config"),
        patch.object(mtn_service.requests, "post", return_value=response) as post,
        patch.multiple(
            mtn_service,
            MTN_DISBURSEMENT_BASE_URL=BASE_URL,
            MTN_DISBURSEMENT_USER_ID="new-disbursement-id",
            MTN_DISBURSEMENT_CREDENTIAL_TOKEN="new-disbursement-token",
            MTN_DISBURSEMENT_SUBSCRIPTION_KEY="disbursement-sub-key",
            MTN_DISBURSEMENT_API_USER="legacy-user",
            MTN_DISBURSEMENT_API_KEY="legacy-key",
            MTN_ENVIRONMENT="mtnuganda",
        ),
    ):
        token = mtn_service.get_disbursement_access_token()

    encoded = base64.b64encode(
        b"new-disbursement-id:new-disbursement-token"
    ).decode("utf-8")
    post.assert_called_once_with(
        BASE_URL + "/disbursement/token/",
        headers={
            "Authorization": f"Basic {encoded}",
            "Ocp-Apim-Subscription-Key": "disbursement-sub-key",
            "X-Target-Environment": "mtnuganda",
        },
        timeout=30,
    )
    assert token == "test-access-token"


def test_new_collection_host_rejects_legacy_credentials():
    with patch.multiple(
        mtn_service,
        MTN_BASE_URL=BASE_URL,
        MTN_COLLECTION_SUBSCRIPTION_KEY="sub-key",
        MTN_COLLECTION_USER_ID=None,
        MTN_COLLECTION_CREDENTIAL_TOKEN=None,
        MTN_API_USER="old-user",
        MTN_API_KEY="old-key",
        MTN_ENVIRONMENT="mtnuganda",
        MTN_CURRENCY="UGX",
    ):
        try:
            mtn_service.validate_collection_config()
        except Exception as exc:
            assert "MTN_COLLECTION_USER_ID" in str(exc)
            assert "MTN_COLLECTION_CREDENTIAL_TOKEN" in str(exc)
        else:
            raise AssertionError("Legacy credentials must not be accepted on the new platform.")


def test_new_disbursement_host_rejects_legacy_credentials():
    with patch.multiple(
        mtn_service,
        MTN_DISBURSEMENT_BASE_URL=BASE_URL,
        MTN_DISBURSEMENT_SUBSCRIPTION_KEY="sub-key",
        MTN_DISBURSEMENT_USER_ID=None,
        MTN_DISBURSEMENT_CREDENTIAL_TOKEN=None,
        MTN_DISBURSEMENT_API_USER="old-user",
        MTN_DISBURSEMENT_API_KEY="old-key",
        MTN_ENVIRONMENT="mtnuganda",
        MTN_CURRENCY="UGX",
    ):
        try:
            mtn_service.validate_disbursement_config()
        except Exception as exc:
            assert "MTN_DISBURSEMENT_USER_ID" in str(exc)
            assert "MTN_DISBURSEMENT_CREDENTIAL_TOKEN" in str(exc)
        else:
            raise AssertionError("Legacy credentials must not be accepted on the new platform.")


def test_new_platform_requires_country_target_not_sandbox():
    with patch.multiple(
        mtn_service,
        MTN_BASE_URL=BASE_URL,
        MTN_COLLECTION_SUBSCRIPTION_KEY="sub-key",
        MTN_COLLECTION_USER_ID="user",
        MTN_COLLECTION_CREDENTIAL_TOKEN="token",
        MTN_ENVIRONMENT="sandbox",
        MTN_CURRENCY="EUR",
    ):
        try:
            mtn_service.validate_collection_config()
        except Exception as exc:
            assert "MTN_ENVIRONMENT" in str(exc)
        else:
            raise AssertionError("New platform must use a country target.")


def test_uganda_target_requires_ugx_currency():
    with patch.multiple(
        mtn_service,
        MTN_BASE_URL=BASE_URL,
        MTN_COLLECTION_SUBSCRIPTION_KEY="sub-key",
        MTN_COLLECTION_USER_ID="user",
        MTN_COLLECTION_CREDENTIAL_TOKEN="token",
        MTN_ENVIRONMENT="mtnuganda",
        MTN_CURRENCY="EUR",
    ):
        try:
            mtn_service.validate_collection_config()
        except Exception as exc:
            assert "MTN_CURRENCY" in str(exc)
        else:
            raise AssertionError("Uganda production must use UGX.")
