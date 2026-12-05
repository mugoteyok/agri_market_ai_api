from unittest.mock import Mock, patch

from services import mtn_service


BASE_URL = "https://sandbox.momodeveloper.mtn.com"


def _response():
    response = Mock(status_code=202, text="")
    response.json.return_value = {"status": "PENDING"}
    return response


def _request(reference_id=None):
    return mtn_service.request_payment(
        amount=100000,
        phone_number="256700000000",
        external_id="AGRISUB-test",
        payer_message="Subscription test",
        payee_note="Subscription test",
        reference_id=reference_id,
    )


def test_request_payment_uses_preallocated_reference():
    response = _response()
    with (
        patch.object(mtn_service, "validate_collection_config"),
        patch.object(mtn_service, "get_access_token", return_value="access-token"),
        patch.object(mtn_service.requests, "post", return_value=response) as post,
        patch.multiple(
            mtn_service,
            MTN_BASE_URL=BASE_URL,
            MTN_COLLECTION_SUBSCRIPTION_KEY="test-subscription-key",
            MTN_ENVIRONMENT="sandbox",
            MTN_CURRENCY="EUR",
            MTN_CALLBACK_URL=None,
        ),
    ):
        result = _request("preallocated-mtn-reference")

    assert post.call_args.kwargs["headers"]["X-Reference-Id"] == "preallocated-mtn-reference"
    assert result["reference_id"] == "preallocated-mtn-reference"
    assert result["accepted"] is True


def test_request_payment_generates_reference_for_existing_callers():
    response = _response()
    with (
        patch.object(mtn_service, "validate_collection_config"),
        patch.object(mtn_service, "get_access_token", return_value="access-token"),
        patch.object(mtn_service.requests, "post", return_value=response) as post,
        patch.object(mtn_service.uuid, "uuid4", return_value="generated-mtn-reference"),
        patch.multiple(
            mtn_service,
            MTN_BASE_URL=BASE_URL,
            MTN_COLLECTION_SUBSCRIPTION_KEY="test-subscription-key",
            MTN_ENVIRONMENT="sandbox",
            MTN_CURRENCY="EUR",
            MTN_CALLBACK_URL=None,
        ),
    ):
        result = _request()

    assert post.call_args.kwargs["headers"]["X-Reference-Id"] == "generated-mtn-reference"
    assert result["reference_id"] == "generated-mtn-reference"
