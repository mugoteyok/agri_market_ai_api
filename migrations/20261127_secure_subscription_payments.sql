BEGIN;

CREATE OR REPLACE FUNCTION public.finalize_subscription_payment(
    p_payment_id uuid,
    p_supplier_id uuid,
    p_provider_status text,
    p_provider_transaction_id text DEFAULT NULL,
    p_provider_response jsonb DEFAULT '{}'::jsonb
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    v_payment public.subscription_payments%ROWTYPE;
    v_plan public.subscription_plans%ROWTYPE;
    v_subscription public.subscriptions%ROWTYPE;
    v_status text;
    v_old_status text;
    v_target_status text;
    v_now timestamptz := now();
    v_period_end timestamptz;
    v_interval text;
BEGIN
    IF p_payment_id IS NULL OR p_supplier_id IS NULL THEN
        RAISE EXCEPTION 'Payment and supplier identifiers are required';
    END IF;

    v_status := upper(trim(coalesce(p_provider_status, '')));

    IF v_status NOT IN ('SUCCESSFUL', 'FAILED', 'REJECTED', 'EXPIRED', 'CANCELLED') THEN
        RAISE EXCEPTION 'Unsupported final provider status';
    END IF;

    SELECT *
    INTO v_payment
    FROM public.subscription_payments
    WHERE id = p_payment_id
      AND supplier_id = p_supplier_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Subscription payment not found';
    END IF;

    v_old_status := lower(coalesce(v_payment.status, 'pending'));

    -- Idempotent successful-payment handling.
    IF v_old_status = 'successful' THEN
        IF v_payment.subscription_id IS NULL THEN
            RAISE EXCEPTION 'Successful payment has no linked subscription; reconciliation required';
        END IF;

        SELECT *
        INTO v_subscription
        FROM public.subscriptions
        WHERE id = v_payment.subscription_id
          AND supplier_id = p_supplier_id;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'Linked subscription is missing; reconciliation required';
        END IF;

        RETURN jsonb_build_object(
            'success', true,
            'status', 'active',
            'payment_status', 'successful',
            'payment_id', v_payment.id,
            'subscription', to_jsonb(v_subscription),
            'already_processed', true
        );
    END IF;

    IF v_old_status = 'refunded' THEN
        RETURN jsonb_build_object(
            'success', false,
            'status', 'refunded',
            'payment_status', 'refunded',
            'payment_id', v_payment.id,
            'already_processed', true
        );
    END IF;

    IF v_status = 'SUCCESSFUL' THEN
        IF v_payment.amount_ugx IS NULL OR v_payment.amount_ugx <= 0 THEN
            RAISE EXCEPTION 'Subscription payment amount is invalid';
        END IF;

        IF coalesce(v_payment.payment_provider, '') <> 'mtn' THEN
            RAISE EXCEPTION 'Unexpected subscription payment provider';
        END IF;

        IF coalesce(v_payment.provider_reference, '') = '' THEN
            RAISE EXCEPTION 'MTN provider reference is missing';
        END IF;

        SELECT *
        INTO v_plan
        FROM public.subscription_plans
        WHERE id = v_payment.plan_id;

        IF NOT FOUND OR lower(trim(v_plan.name)) = 'basic' THEN
            RAISE EXCEPTION 'Valid paid subscription plan not found';
        END IF;

        v_interval := lower(coalesce(v_plan.billing_interval, ''));

        IF v_interval = 'monthly' THEN
            v_period_end := v_now + interval '30 days';
        ELSIF v_interval = 'yearly' THEN
            v_period_end := v_now + interval '365 days';
        ELSE
            RAISE EXCEPTION 'Unsupported subscription billing interval';
        END IF;

        SELECT *
        INTO v_subscription
        FROM public.subscriptions
        WHERE supplier_id = p_supplier_id
        FOR UPDATE;

        IF FOUND THEN
            UPDATE public.subscriptions
            SET
                plan_id = v_payment.plan_id,
                status = 'active',
                started_at = v_now,
                current_period_start = v_now,
                current_period_end = v_period_end,
                auto_renew = false,
                cancelled_at = NULL,
                updated_at = v_now
            WHERE id = v_subscription.id
            RETURNING * INTO v_subscription;
        ELSE
            INSERT INTO public.subscriptions (
                supplier_id, plan_id, status,
                started_at, current_period_start,
                current_period_end, auto_renew,
                created_at, updated_at
            )
            VALUES (
                p_supplier_id, v_payment.plan_id, 'active',
                v_now, v_now, v_period_end, false,
                v_now, v_now
            )
            RETURNING * INTO v_subscription;
        END IF;

        UPDATE public.subscription_payments
        SET
            status = 'successful',
            subscription_id = v_subscription.id,
            provider_transaction_id = coalesce(
                nullif(trim(p_provider_transaction_id), ''),
                provider_transaction_id
            ),
            paid_at = coalesce(paid_at, v_now),
            raw_response = coalesce(p_provider_response, '{}'::jsonb),
            updated_at = v_now
        WHERE id = v_payment.id;

        INSERT INTO public.financial_audit_log (
            actor_type, event_type, entity_type,
            entity_id, old_status, new_status,
            metadata, created_at
        )
        VALUES (
            'SYSTEM',
            CASE
                WHEN v_old_status IN ('failed', 'cancelled')
                    THEN 'SUBSCRIPTION_PAYMENT_LATE_SUCCESS'
                ELSE 'SUBSCRIPTION_PAYMENT_SUCCESS'
            END,
            'subscription_payment',
            v_payment.id,
            v_old_status,
            'successful',
            jsonb_build_object(
                'supplier_id', p_supplier_id,
                'subscription_id', v_subscription.id,
                'plan_id', v_payment.plan_id,
                'provider_transaction_id', p_provider_transaction_id,
                'tx_ref', v_payment.tx_ref
            ),
            v_now
        );

        RETURN jsonb_build_object(
            'success', true,
            'status', 'active',
            'payment_status', 'successful',
            'payment_id', v_payment.id,
            'subscription', to_jsonb(v_subscription),
            'already_processed', false
        );
    END IF;

    -- Do not create duplicate failure transitions or audit events.
    v_target_status :=
        CASE WHEN v_status = 'CANCELLED' THEN 'cancelled'
             ELSE 'failed'
        END;

    IF v_old_status IN ('failed', 'cancelled') THEN
        RETURN jsonb_build_object(
            'success', false,
            'status', 'failed',
            'payment_status', v_old_status,
            'payment_id', v_payment.id,
            'already_processed', true
        );
    END IF;

    UPDATE public.subscription_payments
    SET
        status = v_target_status,
        raw_response = coalesce(p_provider_response, '{}'::jsonb),
        updated_at = v_now
    WHERE id = v_payment.id;

    INSERT INTO public.financial_audit_log (
        actor_type, event_type, entity_type,
        entity_id, old_status, new_status,
        failure_reason, metadata, created_at
    )
    VALUES (
        'SYSTEM',
        'SUBSCRIPTION_PAYMENT_FAILURE',
        'subscription_payment',
        v_payment.id,
        v_old_status,
        v_target_status,
        coalesce(p_provider_response->>'reason', v_status),
        jsonb_build_object(
            'supplier_id', p_supplier_id,
            'plan_id', v_payment.plan_id,
            'tx_ref', v_payment.tx_ref,
            'provider_status', v_status
        ),
        v_now
    );

    RETURN jsonb_build_object(
        'success', false,
        'status', 'failed',
        'payment_status', v_target_status,
        'payment_id', v_payment.id,
        'already_processed', false
    );
END;
$function$;

REVOKE ALL ON FUNCTION public.finalize_subscription_payment(
    uuid, uuid, text, text, jsonb
) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.finalize_subscription_payment(
    uuid, uuid, text, text, jsonb
) TO service_role;

ALTER FUNCTION public.activate_free_subscription()
    SET search_path TO 'pg_catalog', 'public', 'pg_temp';

REVOKE EXECUTE ON FUNCTION public.activate_free_subscription()
    FROM PUBLIC, anon;

GRANT EXECUTE ON FUNCTION public.activate_free_subscription()
    TO authenticated, service_role;

ALTER FUNCTION public.cancel_my_subscription()
    SET search_path TO 'pg_catalog', 'public', 'pg_temp';

REVOKE EXECUTE ON FUNCTION public.cancel_my_subscription()
    FROM PUBLIC, anon;

GRANT EXECUTE ON FUNCTION public.cancel_my_subscription()
    TO authenticated, service_role;

COMMIT;