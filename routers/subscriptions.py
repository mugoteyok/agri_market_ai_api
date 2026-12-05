from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import AuthenticatedContext, get_authenticated_context
from database import get_admin_supabase
from services.mtn_service import (
    MTN_CURRENCY,
    get_payment_status,
    normalize_collection_msisdn,
    request_payment,
)

router = APIRouter()


class SubscriptionPaymentRequest(BaseModel):
    supplier_id: str
    plan_id: str
    phone_number: str


def _now():
    return datetime.now(timezone.utc).isoformat()


def _admin():
    try:
        return get_admin_supabase()
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Payment service is temporarily unavailable.",
        )


def _provider_result(data):
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict):
        raise HTTPException(
            status_code=502,
            detail="Payment verification returned an invalid result.",
        )
    return data


def _finalize_payment(admin, payment, provider_status, provider):
    try:
        result = admin.rpc(
            "finalize_subscription_payment",
            {
                "p_payment_id": str(payment["id"]),
                "p_supplier_id": str(payment["supplier_id"]),
                "p_provider_status": provider_status,
                "p_provider_transaction_id": (
                    provider.get("financialTransactionId")
                    if isinstance(provider, dict)
                    else None
                ),
                "p_provider_response": provider or {},
            },
        ).execute()
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="The payment result could not be finalized. Please retry verification.",
        )

    return _provider_result(result.data)


@router.post("/subscriptions/payment")
async def create_subscription_payment(
    data: SubscriptionPaymentRequest,
    context: AuthenticatedContext = Depends(get_authenticated_context),
):
    supplier_id = str(context.user.id)

    if data.supplier_id.strip() != supplier_id:
        raise HTTPException(
            status_code=403,
            detail="You cannot create a subscription payment for another supplier.",
        )

    try:
        phone_number = normalize_collection_msisdn(data.phone_number)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail="Enter a valid Uganda Mobile Money phone number.",
        )

    admin = _admin()

    try:
        plan_response = (
            admin.table("subscription_plans")
            .select("*")
            .eq("id", data.plan_id)
            .eq("is_active", True)
            .maybe_single()
            .execute()
        )
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to retrieve the subscription plan.",
        )

    plan = plan_response.data
    if not plan:
        raise HTTPException(
            status_code=404,
            detail="Subscription plan not found or inactive.",
        )

    if str(plan.get("name") or "").strip().lower() == "basic":
        raise HTTPException(
            status_code=400,
            detail="Basic is a free plan and does not require Mobile Money payment.",
        )

    try:
        amount = Decimal(str(plan.get("price_ugx") or "0"))
    except (InvalidOperation, TypeError, ValueError):
        amount = Decimal("0")

    if not amount.is_finite() or amount <= 0:
        raise HTTPException(
            status_code=400,
            detail="This paid plan does not have a valid price.",
        )

    tx_ref = f"AGRISUB-{uuid.uuid4()}"
    mtn_reference_id = str(uuid.uuid4())

    try:
        payment_response = (
            admin.table("subscription_payments")
            .insert({
                "supplier_id": supplier_id,
                "plan_id": data.plan_id,
                "amount_ugx": float(amount),
                "currency": "UGX",
                "payment_provider": "mtn",
                "tx_ref": tx_ref,
                "provider_reference": mtn_reference_id,
                "payment_method": "mobile_money",
                "phone_number": phone_number,
                "status": "pending",
                "created_at": _now(),
                "updated_at": _now(),
            })
            .execute()
        )
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to create the subscription payment record.",
        )

    if not payment_response.data:
        raise HTTPException(
            status_code=503,
            detail="Unable to create the subscription payment record.",
        )

    payment = payment_response.data[0]
    payment_id = str(payment["id"])

    try:
        mtn = request_payment(
            amount=float(amount),
            phone_number=phone_number,
            external_id=tx_ref,
            payer_message=f"Agri Market {plan.get('name')} subscription",
            payee_note="Agri Market subscription payment",
            reference_id=mtn_reference_id,
        )
    except Exception:
        # The request may have reached MTN even if the connection failed.
        # Keep the record pending so a potentially accepted payment is not
        # incorrectly marked failed or accidentally submitted again.
        try:
            (
                admin.table("subscription_payments")
                .update({
                    "raw_response": {"request_error": "MTN request outcome unknown"},
                    "updated_at": _now(),
                })
                .eq("id", payment_id)
                .execute()
            )
        except Exception:
            pass

        return {
            "success": True,
            "request_accepted": False,
            "request_outcome": "unknown",
            "message": (
                "The MTN request outcome is uncertain. This payment has been "
                "saved for verification. Do not start another payment request."
            ),
            "payment_id": payment_id,
            "tx_ref": tx_ref,
            "provider_reference": mtn_reference_id,
            "status": "pending",
            "plan": plan.get("name"),
            "amount": float(amount),
        }

    if not isinstance(mtn, dict):
        raise HTTPException(
            status_code=502,
            detail="MTN returned an invalid payment response.",
        )

    accepted = mtn.get("accepted") is True
    provider_reference = mtn.get("reference_id")

    if not accepted:
        try:
            (
                admin.table("subscription_payments")
                .update({
                    "status": "failed",
                    "raw_response": {
                        "status_code": mtn.get("status_code"),
                        "accepted": False,
                    },
                    "updated_at": _now(),
                })
                .eq("id", payment_id)
                .execute()
            )
        except Exception:
            pass

        raise HTTPException(
            status_code=400,
            detail="MTN did not accept the payment request.",
        )

    try:
        (
            admin.table("subscription_payments")
            .update({
                "provider_reference": provider_reference,
                "raw_response": {
                    "status_code": mtn.get("status_code"),
                    "accepted": True,
                },
                "updated_at": _now(),
            })
            .eq("id", payment_id)
            .execute()
        )
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="MTN accepted the request, but its reference could not be saved. Contact support before retrying.",
        )

    if not provider_reference:
        raise HTTPException(
            status_code=502,
            detail="MTN accepted the request but did not return a payment reference. Contact support before retrying.",
        )

    return {
        "success": True,
        "request_accepted": True,
        "request_outcome": "accepted",
        "message": "Mobile Money payment request sent. Approve the payment on your phone.",
        "payment_id": payment_id,
        "tx_ref": tx_ref,
        "provider_reference": provider_reference,
        "status": "pending",
        "plan": plan.get("name"),
        "amount": float(amount),
    }


@router.get("/subscriptions/payments/pending")
async def list_pending_subscription_payments(
    context: AuthenticatedContext = Depends(get_authenticated_context),
):
    """Return a small, supplier-scoped list of payments awaiting MTN confirmation."""
    supplier_id = str(context.user.id)
    admin = _admin()

    try:
        response = (
            admin.table("subscription_payments")
            .select(
                "id, plan_id, amount_ugx, currency, status, "
                "provider_reference, created_at, subscription_plans(name)"
            )
            .eq("supplier_id", supplier_id)
            .eq("status", "pending")
            .order("created_at", desc=True)
            .limit(20)
            .execute()
        )
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to retrieve pending subscription payments.",
        )

    payments = []
    for row in response.data or []:
        plan_data = row.get("subscription_plans") or {}
        if isinstance(plan_data, list):
            plan_data = plan_data[0] if plan_data else {}
        if not isinstance(plan_data, dict):
            plan_data = {}

        payments.append({
            "payment_id": str(row.get("id") or ""),
            "plan": plan_data.get("name") or "Subscription",
            "amount": row.get("amount_ugx"),
            "currency": row.get("currency") or "UGX",
            "status": row.get("status") or "pending",
            "created_at": row.get("created_at"),
            "can_verify": bool(row.get("provider_reference")),
        })

    return {"payments": payments}


@router.get("/subscriptions/payment/{payment_id}/verify")
async def verify_subscription_payment(
    payment_id: str,
    context: AuthenticatedContext = Depends(get_authenticated_context),
):
    try:
        payment_uuid = str(UUID(payment_id))
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail="Invalid payment ID.",
        )

    supplier_id = str(context.user.id)
    admin = _admin()

    try:
        payment_response = (
            admin.table("subscription_payments")
            .select("*")
            .eq("id", payment_uuid)
            .eq("supplier_id", supplier_id)
            .maybe_single()
            .execute()
        )
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to retrieve the subscription payment.",
        )

    payment = payment_response.data
    if not payment:
        raise HTTPException(
            status_code=404,
            detail="Subscription payment not found.",
        )

    current_status = str(payment.get("status") or "").strip().lower()

    if current_status == "successful":
        result = _finalize_payment(
            admin,
            payment,
            "SUCCESSFUL",
            payment.get("raw_response") or {},
        )
        return result

    if current_status == "refunded":
        return {
            "success": False,
            "status": "refunded",
            "payment_status": "refunded",
            "payment_id": payment_uuid,
        }

    provider_reference = payment.get("provider_reference")
    if not provider_reference:
        raise HTTPException(
            status_code=409,
            detail="The MTN payment reference is not available. Contact support if you approved the payment.",
        )

    try:
        provider = get_payment_status(str(provider_reference))
    except Exception:
        raise HTTPException(
            status_code=502,
            detail="Unable to verify the payment with MTN. Please retry.",
        )

    if not isinstance(provider, dict):
        raise HTTPException(
            status_code=502,
            detail="MTN returned an invalid payment status.",
        )

    provider_status = str(provider.get("status") or "").strip().upper()

    if provider_status not in {
        "SUCCESSFUL",
        "FAILED",
        "REJECTED",
        "EXPIRED",
        "CANCELLED",
    }:
        return {
            "success": False,
            "status": "pending",
            "message": "Payment is still awaiting MTN confirmation.",
            "payment_id": payment_uuid,
            "mtn_status": provider_status or "UNKNOWN",
        }

    # Validate the provider's transaction identity and exact amount/currency
    # before allowing the service-role finalization RPC to change financial state.
    expected_external_id = str(payment.get("tx_ref") or "")
    actual_external_id = str(provider.get("externalId") or "")

    if not expected_external_id or actual_external_id != expected_external_id:
        raise HTTPException(
            status_code=502,
            detail="MTN transaction reference does not match this payment. Contact support.",
        )

    try:
        expected_amount = Decimal(str(payment.get("amount_ugx")))
        actual_amount = Decimal(str(provider.get("amount")))
    except (InvalidOperation, TypeError, ValueError):
        raise HTTPException(
            status_code=502,
            detail="MTN payment amount is missing or invalid.",
        )

    if (
        not expected_amount.is_finite()
        or not actual_amount.is_finite()
        or expected_amount <= 0
        or actual_amount != expected_amount
    ):
        raise HTTPException(
            status_code=502,
            detail="MTN payment amount does not match this payment. Contact support.",
        )

    expected_currency = str(MTN_CURRENCY or "").strip().upper()
    actual_currency = str(provider.get("currency") or "").strip().upper()

    if not expected_currency or actual_currency != expected_currency:
        raise HTTPException(
            status_code=502,
            detail="MTN payment currency does not match the configured currency.",
        )

    return _finalize_payment(
        admin,
        payment,
        provider_status,
        provider,
    )


@router.get("/subscriptions/status/{supplier_id}")
async def get_subscription_status(
    supplier_id: str,
    context: AuthenticatedContext = Depends(get_authenticated_context),
):
    authenticated_supplier_id = str(context.user.id)

    if supplier_id != authenticated_supplier_id:
        raise HTTPException(
            status_code=404,
            detail="Subscription not found.",
        )

    admin = _admin()

    try:
        response = (
            admin.table("subscriptions")
            .select(
                """
                *,
                subscription_plans (
                    id,
                    name,
                    description,
                    price_ugx,
                    billing_interval,
                    features
                )
                """
            )
            .eq("supplier_id", authenticated_supplier_id)
            .maybe_single()
            .execute()
        )
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Unable to retrieve the subscription.",
        )

    subscription = response.data

    if not subscription:
        return {
            "status": "none",
            "subscription": None,
        }

    if (
        subscription.get("status") == "active"
        and subscription.get("current_period_end")
    ):
        try:
            expiry = datetime.fromisoformat(
                str(subscription["current_period_end"]).replace("Z", "+00:00")
            )

            if expiry < datetime.now(timezone.utc):
                (
                    admin.table("subscriptions")
                    .update({
                        "status": "expired",
                        "updated_at": _now(),
                    })
                    .eq("id", subscription["id"])
                    .eq("supplier_id", authenticated_supplier_id)
                    .execute()
                )
                subscription["status"] = "expired"
        except (TypeError, ValueError):
            pass

    return {
        "status": subscription.get("status"),
        "subscription": subscription,
    }
