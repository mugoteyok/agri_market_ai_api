from unittest.mock import Mock, patch
import base64

from services import mtn_service


def _response():
    response = Mock()
    response.status_code = 200
    response.json.return_value = {"access_token": "test-access-token"}
    return response


def test_collection_access_token_sends_target_environment_header():
    response = _response()
    with patch.object(mtn_service, "validate_collection_config"), patch.object(mtn_service.requests, "post", return_value=response) as post, patch.multiple(mtn_service, MTN_API_USER="collection-user", MTN_API_KEY="collection-key", MTN_BASE_URL="https://sandbox.example", MTN_COLLECTION_SUBSCRIPTION_KEY="collection-sub-key", MTN_ENVIRONMENT="sandbox"):
        token = mtn_service.get_access_token()
        encoded = base64.b64encode(b"collection-user:collection-key").decode("utf-8")
        post.assert_called_once_with("https://sandbox.example/collection/token/", headers={"Authorization": f"Basic {encoded}", "Ocp-Apim-Subscription-Key": "collection-sub-key", "X-Target-Environment": "sandbox"}, timeout=30)
    assert token == "test-access-token"


def test_disbursement_access_token_sends_target_environment_header():
    response = _response()
    with patch.object(mtn_service, "validate_disbursement_config"), patch.object(mtn_service.requests, "post", return_value=response) as post, patch.multiple(mtn_service, MTN_DISBURSEMENT_API_USER="disbursement-user", MTN_DISBURSEMENT_API_KEY="disbursement-key", MTN_DISBURSEMENT_BASE_URL="https://sandbox.example", MTN_DISBURSEMENT_SUBSCRIPTION_KEY="disbursement-sub-key", MTN_ENVIRONMENT="sandbox"):
        token = mtn_service.get_disbursement_access_token()
        encoded = base64.b64encode(b"disbursement-user:disbursement-key").decode("utf-8")
        post.assert_called_once_with("https://sandbox.example/disbursement/token/", headers={"Authorization": f"Basic {encoded}", "Ocp-Apim-Subscription-Key": "disbursement-sub-key", "X-Target-Environment": "sandbox"}, timeout=30)
    assert token == "test-access-token"