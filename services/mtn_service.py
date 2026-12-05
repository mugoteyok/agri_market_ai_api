import base64
import os
from urllib.parse import urlparse
import uuid
import json
from decimal import Decimal, InvalidOperation

import requests


class MTNTransferOutcomeUnknown(Exception):
    """Transfer request may have reached MTN; verify by reference."""


# ============================================================
# MTN CONFIGURATION
# ============================================================

# ------------------------------------------------------------
# COLLECTIONS
#
# Used when a customer/farmer/supplier pays Agri AI Assist.
# ------------------------------------------------------------

MTN_COLLECTION_SUBSCRIPTION_KEY = os.getenv(
    "MTN_COLLECTION_SUBSCRIPTION_KEY"
)


# ------------------------------------------------------------
# DISBURSEMENTS
#
# Used when Agri AI Assist pays a farmer or supplier.
# ------------------------------------------------------------

MTN_DISBURSEMENT_SUBSCRIPTION_KEY = os.getenv(
    "MTN_DISBURSEMENT_SUBSCRIPTION_KEY"
)


# ============================================================
# COLLECTION API USER AND API KEY
# ============================================================

MTN_API_USER = os.getenv(
    "MTN_API_USER"
)

MTN_API_KEY = os.getenv(
    "MTN_API_KEY"
)

# Credentials issued for MTN's upgraded MoMo API platform.
# These are selected only when the new platform hostname is configured.
MTN_COLLECTION_USER_ID = os.getenv("MTN_COLLECTION_USER_ID")
MTN_COLLECTION_CREDENTIAL_TOKEN = os.getenv("MTN_COLLECTION_CREDENTIAL_TOKEN")


# ============================================================
# DISBURSEMENT API USER AND API KEY
# ============================================================

MTN_DISBURSEMENT_API_USER = os.getenv(
    "MTN_DISBURSEMENT_API_USER",
    MTN_API_USER
)

MTN_DISBURSEMENT_API_KEY = os.getenv(
    "MTN_DISBURSEMENT_API_KEY",
    MTN_API_KEY
)

# New-platform disbursement credentials, kept separate from collections.
MTN_DISBURSEMENT_USER_ID = os.getenv("MTN_DISBURSEMENT_USER_ID")
MTN_DISBURSEMENT_CREDENTIAL_TOKEN = os.getenv("MTN_DISBURSEMENT_CREDENTIAL_TOKEN")


# ============================================================
# ENVIRONMENT
#
# sandbox
# mtnuganda
# ============================================================

MTN_ENVIRONMENT = os.getenv(
    "MTN_ENVIRONMENT",
    "sandbox"
)


# ============================================================
# COLLECTION BASE URL
# ============================================================

MTN_BASE_URL = os.getenv(
    "MTN_BASE_URL",
    "https://sandbox.momodeveloper.mtn.com"
).rstrip("/")


# ============================================================
# DISBURSEMENT BASE URL
# ============================================================

MTN_DISBURSEMENT_BASE_URL = os.getenv(
    "MTN_DISBURSEMENT_BASE_URL",
    MTN_BASE_URL
).rstrip("/")


def _uses_new_momo_platform(base_url: str) -> bool:
    # Match only the exact hostname of MTN's upgraded MoMo API.
    return (urlparse(str(base_url)).hostname or "").lower() == "momoapi.momo.africa"


def _get_collection_token_credentials():
    if _uses_new_momo_platform(MTN_BASE_URL):
        return MTN_COLLECTION_USER_ID, MTN_COLLECTION_CREDENTIAL_TOKEN
    return MTN_API_USER, MTN_API_KEY


def _get_disbursement_token_credentials():
    if _uses_new_momo_platform(MTN_DISBURSEMENT_BASE_URL):
        return MTN_DISBURSEMENT_USER_ID, MTN_DISBURSEMENT_CREDENTIAL_TOKEN
    return MTN_DISBURSEMENT_API_USER, MTN_DISBURSEMENT_API_KEY


def _append_market_config_errors(missing: list, base_url: str) -> None:
    target = str(MTN_ENVIRONMENT or "").strip().lower()
    currency = str(MTN_CURRENCY or "").strip().upper()

    if _uses_new_momo_platform(base_url) and (not target or target == "sandbox"):
        missing.append("MTN_ENVIRONMENT (set a country target, for example mtnuganda)")

    if target == "mtnuganda" and currency != "UGX":
        missing.append("MTN_CURRENCY (set to UGX for mtnuganda)")


# ============================================================
# CALLBACK URL
#
# This should be configured as an environment variable.
#
# Example:
#
# https://agri-market-ai-api.onrender.com/api/mtn/callback
# ============================================================

MTN_CALLBACK_URL = os.getenv(
    "MTN_CALLBACK_URL",
    ""
).strip()


# ============================================================
# CURRENCY
# ============================================================

MTN_CURRENCY = os.getenv(
    "MTN_CURRENCY",
    "EUR"
)
MTN_ALLOW_SANDBOX_TEST_MSISDNS = os.getenv(
    "MTN_ALLOW_SANDBOX_TEST_MSISDNS", "false",
).strip().lower() in {"1", "true", "yes"}

SANDBOX_COLLECTION_TEST_MSISDNS = frozenset({
    "46733123450",  # FAILED
    "46733123451",  # REJECTED
    "46733123452",  # EXPIRED
    "46733123453",  # ONGOING
    "46733123454",  # DELAYED
    "56733123453",  # SUCCESSFUL (legacy community test number)
})

def normalize_collection_msisdn(phone_number: str) -> str:
    """Normalize Uganda MSISDNs and explicitly enabled MTN sandbox test numbers."""
    if not isinstance(phone_number, str):
        raise ValueError("Mobile Money phone number is required.")
    normalized = phone_number.strip().replace(" ", "").replace("+", "")
    if not normalized:
        raise ValueError("Mobile Money phone number is required.")
    if (
        str(MTN_ENVIRONMENT).strip().lower() == "sandbox"
        and MTN_ALLOW_SANDBOX_TEST_MSISDNS
        and normalized in SANDBOX_COLLECTION_TEST_MSISDNS
    ):
        return normalized
    if normalized.startswith("0"):
        normalized = "256" + normalized[1:]
    if not normalized.isdigit():
        raise ValueError("Invalid Mobile Money phone number.")
    if not normalized.startswith("256") or len(normalized) != 12:
        raise ValueError("Use a valid Uganda Mobile Money number.")
    return normalized


# ============================================================
# VALIDATE COLLECTIONS CONFIGURATION
# ============================================================

def validate_collection_config():
    missing = []

    if not MTN_COLLECTION_SUBSCRIPTION_KEY:
        missing.append("MTN_COLLECTION_SUBSCRIPTION_KEY")

    user_id, credential = _get_collection_token_credentials()
    new_platform = _uses_new_momo_platform(MTN_BASE_URL)
    user_name = "MTN_COLLECTION_USER_ID" if new_platform else "MTN_API_USER"
    credential_name = (
        "MTN_COLLECTION_CREDENTIAL_TOKEN" if new_platform else "MTN_API_KEY"
    )

    if not user_id:
        missing.append(user_name)
    if not credential:
        missing.append(credential_name)

    _append_market_config_errors(missing, MTN_BASE_URL)

    if missing:
        raise Exception(
            "Missing MTN Collections environment variables: "
            + ", ".join(missing)
        )


# VALIDATE DISBURSEMENTS CONFIGURATION
# ============================================================

def validate_disbursement_config():
    missing = []

    if not MTN_DISBURSEMENT_SUBSCRIPTION_KEY:
        missing.append("MTN_DISBURSEMENT_SUBSCRIPTION_KEY")

    user_id, credential = _get_disbursement_token_credentials()
    new_platform = _uses_new_momo_platform(MTN_DISBURSEMENT_BASE_URL)
    user_name = (
        "MTN_DISBURSEMENT_USER_ID" if new_platform else "MTN_DISBURSEMENT_API_USER"
    )
    credential_name = (
        "MTN_DISBURSEMENT_CREDENTIAL_TOKEN"
        if new_platform
        else "MTN_DISBURSEMENT_API_KEY"
    )

    if not user_id:
        missing.append(user_name)
    if not credential:
        missing.append(credential_name)

    _append_market_config_errors(missing, MTN_DISBURSEMENT_BASE_URL)

    if missing:
        raise Exception(
            "Missing MTN Disbursement environment variables: "
            + ", ".join(missing)
        )


# GET COLLECTION ACCESS TOKEN
# ============================================================

def get_access_token():

    validate_collection_config()

    user_id, credential_token = _get_collection_token_credentials()
    credentials = f"{user_id}:{credential_token}"

    encoded_credentials = (
        base64.b64encode(
            credentials.encode("utf-8")
        )
        .decode("utf-8")
    )

    url = (
        f"{MTN_BASE_URL}"
        "/collection/token/"
    )

    headers = {

        "Authorization":
            f"Basic {encoded_credentials}",

        "Ocp-Apim-Subscription-Key":
            MTN_COLLECTION_SUBSCRIPTION_KEY,

        "X-Target-Environment":

            MTN_ENVIRONMENT,
    }

    try:

        response = requests.post(
            url,
            headers=headers,
            timeout=30
        )

    except requests.RequestException as e:

        raise Exception(
            "Unable to connect to MTN "
            f"Collections token service: {str(e)}"
        )

    if response.status_code != 200:

        raise Exception(
            "Failed to get MTN Collections access token: "
            f"{response.status_code} "
            f"{response.text}"
        )

    data = response.json()

    access_token = data.get(
        "access_token"
    )

    if not access_token:

        raise Exception(
            "MTN Collections did not return an access token."
        )

    return access_token


# ============================================================
# GET DISBURSEMENT ACCESS TOKEN
# ============================================================

def get_disbursement_access_token():

    validate_disbursement_config()

    user_id, credential_token = _get_disbursement_token_credentials()
    credentials = f"{user_id}:{credential_token}"

    encoded_credentials = (
        base64.b64encode(
            credentials.encode("utf-8")
        )
        .decode("utf-8")
    )

    url = (
        f"{MTN_DISBURSEMENT_BASE_URL}"
        "/disbursement/token/"
    )

    headers = {

        "Authorization":
            f"Basic {encoded_credentials}",

        "Ocp-Apim-Subscription-Key":
            MTN_DISBURSEMENT_SUBSCRIPTION_KEY,

        "X-Target-Environment":

            MTN_ENVIRONMENT,
    }

    try:

        response = requests.post(
            url,
            headers=headers,
            timeout=30
        )

    except requests.RequestException as e:

        raise Exception(
            "Unable to connect to MTN "
            f"Disbursement token service: {str(e)}"
        )

    if response.status_code != 200:

        raise Exception(
            "Failed to get MTN Disbursement "
            "access token: "
            f"{response.status_code} "
            f"{response.text}"
        )

    data = response.json()

    access_token = data.get(
        "access_token"
    )

    if not access_token:

        raise Exception(
            "MTN Disbursement service did not "
            "return an access token."
        )

    return access_token


# ============================================================
# REQUEST PAYMENT
#
# MTN COLLECTIONS
# ============================================================

def request_payment(

    amount: float,

    phone_number: str,

    external_id: str,

    payer_message: str,

    payee_note: str,

    reference_id: str | None = None,

):

    validate_collection_config()

    if amount <= 0:

        raise Exception(
            "Payment amount must be greater than zero."
        )

    if not phone_number:

        raise Exception(
            "Mobile Money phone number is required."
        )

    if not external_id:

        raise Exception(
            "External transaction ID is required."
        )

    access_token = get_access_token()

    # --------------------------------------------------------
    # THIS IS THE MTN TRANSACTION REFERENCE.
    #
    # It must later be used when checking payment status.
    # --------------------------------------------------------

    reference_id = str(reference_id or uuid.uuid4())

    url = (
        f"{MTN_BASE_URL}"
        "/collection/v1_0/requesttopay"
    )

    headers = {

        "Authorization":
            f"Bearer {access_token}",

        "X-Reference-Id":
            reference_id,

        "X-Target-Environment":
            MTN_ENVIRONMENT,

        "Ocp-Apim-Subscription-Key":
            MTN_COLLECTION_SUBSCRIPTION_KEY,

        "Content-Type":
            "application/json",

    }

    # --------------------------------------------------------
    # ONLY SEND CALLBACK IF CONFIGURED
    # --------------------------------------------------------

    if MTN_CALLBACK_URL:

        headers[
            "X-Callback-Url"
        ] = MTN_CALLBACK_URL

    body = {

        "amount":
            str(amount),

        "currency":
            MTN_CURRENCY,

        "externalId":
            external_id,

        "payer": {

            "partyIdType":
                "MSISDN",

            "partyId":
                phone_number,

        },

        "payerMessage":
            payer_message,

        "payeeNote":
            payee_note,

    }

    print("========== MTN REQUEST ==========")
    print("URL:", url)
    print("REFERENCE ID:", reference_id)
    print("EXTERNAL ID:", external_id)
    print("CALLBACK URL:", MTN_CALLBACK_URL or "NOT SET")
    print("BODY:", body)
    print("=================================")

    try:

        response = requests.post(
            url,
            headers=headers,
            json=body,
            timeout=30
        )

    except requests.RequestException as e:

        raise Exception(
            "Unable to connect to MTN "
            f"payment service: {str(e)}"
        )

    # --------------------------------------------------------
    # TRY TO PARSE MTN RESPONSE
    # --------------------------------------------------------

    response_data = None

    try:

        response_data = response.json()

    except Exception:

        response_data = None

    return {

        "accepted":
            response.status_code == 202,

        "status_code":
            response.status_code,

        # IMPORTANT:
        # Save this ID for get_payment_status().
        "reference_id":
            reference_id,

        # This is your own transaction/order ID.
        "external_id":
            external_id,

        "response":
            response_data,

        "response_text":
            response.text,

    }


# ============================================================
# GET PAYMENT STATUS
#
# MTN COLLECTIONS
# ============================================================

def get_payment_status(

    reference_id: str

):

    validate_collection_config()

    if not reference_id:

        raise Exception(
            "MTN payment reference is required."
        )

    access_token = (
        get_access_token()
    )

    url = (
        f"{MTN_BASE_URL}"
        "/collection/v1_0/requesttopay"
        f"/{reference_id}"
    )

    headers = {

        "Authorization":
            f"Bearer {access_token}",

        "X-Target-Environment":
            MTN_ENVIRONMENT,

        "Ocp-Apim-Subscription-Key":
            MTN_COLLECTION_SUBSCRIPTION_KEY,

    }

    try:

        response = requests.get(
            url,
            headers=headers,
            timeout=30
        )

    except requests.RequestException as e:

        raise Exception(
            "Unable to connect to MTN "
            f"payment status service: {str(e)}"
        )

    if response.status_code != 200:

        raise Exception(
            "Failed to get MTN payment status: "
            f"{response.status_code} "
            f"{response.text}"
        )

    return response.json()


# ============================================================
# TRANSFER MONEY
#
# MTN DISBURSEMENTS
# ============================================================

def transfer_money(
    amount: float,
    phone_number: str,
    external_id: str,
    reference_id: str | None = None,
):

    validate_disbursement_config()

    if amount <= 0:

        raise Exception(
            "Transfer amount must be greater than zero."
        )

    if not phone_number:

        raise Exception(
            "Mobile Money phone number is required."
        )

    if not external_id:

        raise Exception(
            "External transaction ID is required."
        )

    access_token = (
        get_disbursement_access_token()
    )

    reference_id = reference_id or str(uuid.uuid4())

    url = (
        f"{MTN_DISBURSEMENT_BASE_URL}"
        "/disbursement/v1_0/transfer"
    )

    headers = {

        "Authorization":
            f"Bearer {access_token}",

        "X-Reference-Id":
            reference_id,

        "X-Target-Environment":
            MTN_ENVIRONMENT,

        "Ocp-Apim-Subscription-Key":
            MTN_DISBURSEMENT_SUBSCRIPTION_KEY,

        "Content-Type":
            "application/json",

    }

    if MTN_CALLBACK_URL:

        headers[
            "X-Callback-Url"
        ] = MTN_CALLBACK_URL

    body = {

        "amount":
            str(amount),

        "currency":
            MTN_CURRENCY,

        "externalId":
            external_id,

        "payee": {

            "partyIdType":
                "MSISDN",

            "partyId":
                phone_number,

        },

        "payerMessage":
            "Agri AI Assist wallet withdrawal",

        "payeeNote":
            "Agri AI Assist wallet withdrawal",

    }

    try:

        response = requests.post(
            url,
            headers=headers,
            json=body,
            timeout=30
        )

    except requests.RequestException as e:
        raise MTNTransferOutcomeUnknown(
            "MTN transfer outcome is unknown for reference "
            f"{reference_id}; verify status before retrying."
        ) from e

    return {

        "accepted":
            response.status_code == 202,

        "status_code":
            response.status_code,

        "reference_id":
            reference_id,

        "external_id":
            external_id,

        "response_text":
            response.text,

    }


# ============================================================
# GET TRANSFER STATUS
# ============================================================

def get_transfer_status(

    reference_id: str

):

    validate_disbursement_config()

    if not reference_id:

        raise Exception(
            "MTN transfer reference is required."
        )

    access_token = (
        get_disbursement_access_token()
    )

    url = (
        f"{MTN_DISBURSEMENT_BASE_URL}"
        "/disbursement/v1_0/transfer"
        f"/{reference_id}"
    )

    headers = {

        "Authorization":
            f"Bearer {access_token}",

        "X-Target-Environment":
            MTN_ENVIRONMENT,

        "Ocp-Apim-Subscription-Key":
            MTN_DISBURSEMENT_SUBSCRIPTION_KEY,

    }

    try:

        response = requests.get(
            url,
            headers=headers,
            timeout=30
        )

    except requests.RequestException as e:

        raise Exception(
            "Unable to connect to MTN "
            f"transfer status service: {str(e)}"
        )

    if response.status_code != 200:

        raise Exception(
            "Failed to get MTN transfer status: "
            f"{response.status_code} "
            f"{response.text}"
        )

    return response.json()

# ============================================================
# VERIFY COLLECTION STATUS DETAILS
#
# A status lookup must match the order's stored external ID,
# amount and configured MTN currency before the order can be
# marked paid or failed.
# ============================================================


def apply_collection_payment_result(
    order: dict,
    provider_status: dict,
    admin_client=None,
) -> dict:
    # Apply an MTN-final collection status through the atomic database RPC.
    if not isinstance(order, dict) or not isinstance(provider_status, dict):
        raise ValueError("MTN payment transition data is invalid.")

    status = str(provider_status.get("status") or "").strip().upper()
    if status not in {"SUCCESSFUL", "FAILED", "REJECTED"}:
        return {
            "processed": False,
            "payment_status": str(order.get("payment_status") or "pending"),
        }

    # Verify transaction identity, amount, and currency before any state-changing RPC.
    verify_collection_payment(order, provider_status)

    external_id = str(order.get("payment_external_id") or "").strip()
    if not external_id:
        raise ValueError("Order payment externalId is missing.")

    if admin_client is None:
        from database import get_admin_supabase
        admin_client = get_admin_supabase()

    response = admin_client.rpc(
        "apply_mtn_collection_result",
        {
            "p_order_id": order.get("id"),
            "p_external_id": external_id,
            "p_provider_status": status,
        },
    ).execute()

    result = response.data
    if isinstance(result, list):
        result = result[0] if result else None
    if not isinstance(result, dict):
        raise RuntimeError("Payment transition RPC returned an invalid response.")
    return result


def verify_collection_payment(order: dict, provider_status: dict) -> None:
    if not isinstance(order, dict) or not isinstance(provider_status, dict):
        raise ValueError("MTN payment status response is invalid.")

    expected_external_id = str(order.get("payment_external_id") or "").strip()
    actual_external_id = str(provider_status.get("externalId") or "").strip()

    if not expected_external_id or actual_external_id != expected_external_id:
        raise ValueError("MTN externalId does not match the order.")

    try:
        expected_amount = Decimal(str(order.get("total_amount")))
        actual_amount = Decimal(str(provider_status.get("amount")))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("MTN payment amount is missing or invalid.")

    if (
        not expected_amount.is_finite()
        or not actual_amount.is_finite()
        or expected_amount <= 0
        or actual_amount != expected_amount
    ):
        raise ValueError("MTN payment amount does not match the order.")

    expected_currency = str(MTN_CURRENCY or "").strip().upper()
    actual_currency = str(provider_status.get("currency") or "").strip().upper()

    if not expected_currency or actual_currency != expected_currency:
        raise ValueError("MTN payment currency does not match the configured currency.")
