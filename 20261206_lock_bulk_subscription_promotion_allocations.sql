-- Agri AI Assist: immutable, atomic subscription promotion allocations.
-- Basic: 0 slots. Pro: 3 slots / 7 days. Premium: 10 slots / 30 days.
-- Paid MTN promotions remain independent and are not counted by these functions.

BEGIN;

-- A product may have one open promotion across paid and included sources.
CREATE UNIQUE INDEX IF NOT EXISTS product_promotions_one_open_per_product_idx
    ON public.product_promotions (product_id)
    WHERE status IN ('pending', 'active');

-- Do not reset, stop, or re-rank locked allocations merely because a plan row
-- is upgraded or its quota changes. End them only when the subscription ceases
-- to be an eligible active Pro/Premium entitlement or its period expires.
CREATE OR REPLACE FUNCTION public.enforce_subscription_promotion_entitlements()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    v_now timestamptz := clock_timestamp();
BEGIN
    -- Existing allocations are commitments. A plan upgrade or downgrade must
    -- not stop, replace, or unlock them early. Keep allocations while any
    -- current subscription period remains valid, including a cancelled
    -- auto-renewal that has time left in its paid period.
    IF NOT EXISTS (
        SELECT 1
        FROM public.subscriptions s
        WHERE s.supplier_id = NEW.supplier_id
          AND (
              (
                  lower(coalesce(s.status, '')) = 'active'
                  AND (s.current_period_end IS NULL OR s.current_period_end > v_now)
              )
              OR
              (
                  lower(coalesce(s.status, '')) IN ('cancelled', 'canceled')
                  AND s.current_period_end IS NOT NULL
                  AND s.current_period_end > v_now
              )
          )
    ) THEN
        UPDATE public.product_promotions
        SET
            status = 'expired',
            expires_at = least(coalesce(expires_at, v_now), v_now)
        WHERE seller_id = NEW.supplier_id
          AND promotion_source = 'subscription'
          AND payment_status = 'included'
          AND status = 'active';
    END IF;

    RETURN NEW;
END;
$function$;

-- An active included allocation is immutable. The only permitted transition
-- is active -> expired once its expiry timestamp has actually passed.
CREATE OR REPLACE FUNCTION public.guard_subscription_promotion_allocation_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    v_now timestamptz := clock_timestamp();
BEGIN
    IF TG_OP = 'INSERT' THEN
        RETURN NEW;
    END IF;

    IF OLD.promotion_source IS DISTINCT FROM 'subscription'
       OR OLD.payment_status IS DISTINCT FROM 'included'
    THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF TG_OP = 'DELETE' THEN
        -- Product deletion cascades to this table. Block that cascade while
        -- the included allocation is live; after expiry the product may be removed.
        IF OLD.status = 'active'
           AND (OLD.expires_at IS NULL OR OLD.expires_at > v_now)
        THEN
            RAISE EXCEPTION 'Subscription promotion allocations are locked and cannot be deleted before expiry';
        END IF;
        RETURN OLD;
    END IF;

    -- A trusted service-role administrator may perform an explicit override.
    IF coalesce(auth.role(), '') = 'service_role' THEN
        RETURN NEW;
    END IF;

    IF (to_jsonb(NEW) - ARRAY['status', 'expires_at'])
       IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['status', 'expires_at'])
    THEN
        RAISE EXCEPTION 'Subscription promotion allocation details are immutable';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF OLD.status IS DISTINCT FROM 'active'
           OR NEW.status IS DISTINCT FROM 'expired'
           OR NEW.expires_at IS NULL
           OR NEW.expires_at > v_now
        THEN
            RAISE EXCEPTION 'Subscription promotion allocations remain locked until expiry';
        END IF;
    END IF;

    IF NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
        IF NEW.status IS DISTINCT FROM 'expired'
           OR NEW.expires_at IS NULL
           OR NEW.expires_at > v_now
           OR (OLD.expires_at IS NOT NULL AND NEW.expires_at > OLD.expires_at)
        THEN
            RAISE EXCEPTION 'Subscription promotion expiry cannot be extended or changed before expiry';
        END IF;
    END IF;

    RETURN NEW;
END;
$function$;

DROP TRIGGER IF EXISTS trg_guard_subscription_promotion_allocations
    ON public.product_promotions;
CREATE TRIGGER trg_guard_subscription_promotion_allocations
BEFORE UPDATE OR DELETE ON public.product_promotions
FOR EACH ROW
EXECUTE FUNCTION public.guard_subscription_promotion_allocation_mutation();

-- Report current included usage; malformed active rows without an expiry
-- remain locked and continue consuming a slot rather than freeing allowance.
CREATE OR REPLACE FUNCTION public.get_subscription_promotion_usage()
RETURNS TABLE(
    used integer,
    max_allowed integer,
    max_days integer,
    can_promote boolean,
    plan_name text
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
    SELECT
        (
            SELECT count(*)::integer
            FROM public.product_promotions pp
            WHERE pp.seller_id = auth.uid()
              AND pp.promotion_source = 'subscription'
              AND pp.payment_status = 'included'
              AND pp.status = 'active'
              AND (pp.expires_at IS NULL OR pp.expires_at > now())
        ) AS used,
        coalesce(e.max_active_promotions, 0) AS max_allowed,
        coalesce(e.max_days, 0) AS max_days,
        (coalesce(e.can_promote, false) AND lower(coalesce(s.status, '')) = 'active' AND (s.current_period_end IS NULL OR s.current_period_end > now())) AS can_promote,
        coalesce(sp.name, 'Basic') AS plan_name
    FROM (SELECT auth.uid() AS supplier_id) caller
    LEFT JOIN LATERAL (
        SELECT s.*
        FROM public.subscriptions s
        WHERE s.supplier_id = caller.supplier_id
          AND (
              (lower(coalesce(s.status, '')) = 'active'
               AND (s.current_period_end IS NULL OR s.current_period_end > now()))
              OR
              (lower(coalesce(s.status, '')) IN ('cancelled', 'canceled')
               AND s.current_period_end IS NOT NULL
               AND s.current_period_end > now())
          )
        ORDER BY s.current_period_end DESC NULLS LAST
        LIMIT 1
    ) s ON true
    LEFT JOIN public.subscription_plans sp ON sp.id = s.plan_id AND sp.is_active = true
    LEFT JOIN public.promotion_plan_entitlements e ON lower(e.plan_name) = lower(sp.name)
    WHERE caller.supplier_id IS NOT NULL;
$function$;

-- Bulk allocation is one PostgreSQL transaction. It validates every selected
-- product before inserting any row, so a failed product allocates nothing.
CREATE OR REPLACE FUNCTION public.start_subscription_promotions(
    p_product_ids uuid[],
    p_days integer
)
RETURNS SETOF public.product_promotions
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    v_uid uuid := auth.uid();
    v_subscription public.subscriptions%ROWTYPE;
    v_plan public.subscription_plans%ROWTYPE;
    v_entitlement public.promotion_plan_entitlements%ROWTYPE;
    v_active_count integer := 0;
    v_product_count integer := 0;
    v_existing_count integer := 0;
    v_now timestamptz := clock_timestamp();
    v_expires_at timestamptz;
BEGIN
    IF v_uid IS NULL THEN
        RAISE EXCEPTION 'Not authenticated';
    END IF;

    IF p_product_ids IS NULL
       OR cardinality(p_product_ids) < 1
       OR cardinality(p_product_ids) > 10
       OR array_position(p_product_ids, NULL) IS NOT NULL
    THEN
        RAISE EXCEPTION 'Select between 1 and 10 products';
    END IF;

    IF (SELECT count(DISTINCT selected_id) FROM unnest(p_product_ids) AS selected(selected_id))
       <> cardinality(p_product_ids)
    THEN
        RAISE EXCEPTION 'Duplicate products are not allowed in one allocation';
    END IF;

    -- Serialize all allocation attempts for this supplier.
    PERFORM pg_advisory_xact_lock(hashtextextended(v_uid::text, 0));

    -- Lock owned product rows in deterministic order to protect against
    -- concurrent product changes while this allocation transaction runs.
    PERFORM p.id
    FROM public.products p
    WHERE p.id = ANY(p_product_ids)
      AND p.seller_id = v_uid
      AND p.seller_type = 'supplier'
      AND p.product_type = 'supply'
      AND p.status = 'available'
    ORDER BY p.id
    FOR UPDATE;
    GET DIAGNOSTICS v_product_count = ROW_COUNT;

    IF v_product_count <> cardinality(p_product_ids) THEN
        RAISE EXCEPTION 'One or more selected products are unavailable or are not owned by this supplier';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM public.products p
        WHERE p.id = ANY(p_product_ids)
          AND coalesce(p.price_per_unit, 0) <= 0
    ) THEN
        RAISE EXCEPTION 'One or more selected products have an invalid price';
    END IF;

    -- The supplier must have a currently active paid subscription.
    SELECT s.*
    INTO v_subscription
    FROM public.subscriptions s
    WHERE s.supplier_id = v_uid
      AND lower(coalesce(s.status, '')) = 'active'
      AND (s.current_period_end IS NULL OR s.current_period_end > v_now)
    ORDER BY s.current_period_end DESC NULLS LAST
    LIMIT 1
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'UPGRADE_REQUIRED: an active Pro or Premium subscription is required';
    END IF;

    SELECT sp.*
    INTO v_plan
    FROM public.subscription_plans sp
    WHERE sp.id = v_subscription.plan_id
      AND sp.is_active = true;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'UPGRADE_REQUIRED: subscription plan could not be verified';
    END IF;

    SELECT e.*
    INTO v_entitlement
    FROM public.promotion_plan_entitlements e
    WHERE lower(e.plan_name) = lower(v_plan.name);

    IF NOT FOUND
       OR NOT coalesce(v_entitlement.can_promote, false)
       OR coalesce(v_entitlement.max_active_promotions, 0) <= 0
       OR coalesce(v_entitlement.max_days, 0) <= 0
    THEN
        RAISE EXCEPTION 'UPGRADE_REQUIRED: your current plan does not include promotions';
    END IF;

    IF p_days IS DISTINCT FROM v_entitlement.max_days THEN
        RAISE EXCEPTION 'Your % plan includes promotions lasting exactly % days',
            v_plan.name, v_entitlement.max_days;
    END IF;

    -- Expire only stale active rows for the products being selected. This
    -- releases the unique open-product index without changing valid allocations.
    UPDATE public.product_promotions pp
    SET status = 'expired'
    WHERE pp.product_id = ANY(p_product_ids)
      AND pp.status = 'active'
      AND pp.payment_status IN ('paid', 'included')
      AND pp.expires_at IS NOT NULL
      AND pp.expires_at <= v_now;

    -- Included use is counted separately from paid MTN promotions.
    SELECT count(*)::integer
    INTO v_active_count
    FROM public.product_promotions pp
    WHERE pp.seller_id = v_uid
      AND pp.promotion_source = 'subscription'
      AND pp.payment_status = 'included'
      AND pp.status = 'active'
      AND (pp.expires_at IS NULL OR pp.expires_at > v_now);

    IF v_active_count + cardinality(p_product_ids) > v_entitlement.max_active_promotions THEN
        RAISE EXCEPTION 'LIMIT_REACHED: % active slots used; this selection needs % more slots and the plan allows %',
            v_active_count, cardinality(p_product_ids), v_entitlement.max_active_promotions;
    END IF;

    -- Paid or included pending/active promotions prevent a product being
    -- allocated twice. The unique index is the final concurrency safeguard.
    SELECT count(*)::integer
    INTO v_existing_count
    FROM public.product_promotions pp
    WHERE pp.product_id = ANY(p_product_ids)
      AND pp.status IN ('pending', 'active')
      AND (pp.expires_at IS NULL OR pp.expires_at > v_now);

    IF v_existing_count > 0 THEN
        RAISE EXCEPTION 'One or more selected products already have a pending or active promotion';
    END IF;

    -- Never extend an allocation beyond the subscription's current validity.
    v_expires_at := least(
        v_now + make_interval(days => p_days),
        coalesce(v_subscription.current_period_end, 'infinity'::timestamptz)
    );

    RETURN QUERY
    INSERT INTO public.product_promotions (
        product_id,
        seller_id,
        seller_type,
        promotion_type,
        original_price,
        promoted_price,
        discount_percentage,
        duration_days,
        starts_at,
        expires_at,
        payment_status,
        payment_reference,
        mtn_reference_id,
        payment_method,
        paid_at,
        status,
        created_at,
        promotion_source,
        entitlement_plan
    )
    SELECT
        p.id,
        v_uid,
        'supplier',
        'subscription',
        p.price_per_unit,
        p.price_per_unit,
        0,
        p_days,
        v_now,
        v_expires_at,
        'included',
        NULL,
        NULL,
        'subscription',
        NULL,
        'active',
        v_now,
        'subscription',
        v_plan.name
    FROM public.products p
    WHERE p.id = ANY(p_product_ids)
      AND p.seller_id = v_uid
      AND p.seller_type = 'supplier'
      AND p.product_type = 'supply'
      AND p.status = 'available'
    ORDER BY p.id
    RETURNING *;
END;
$function$;

-- Keep the original single-product RPC compatible with older app versions,
-- but route it through the same atomic and immutable allocation rules.
CREATE OR REPLACE FUNCTION public.start_subscription_promotion(
    p_product_id uuid,
    p_days integer
)
RETURNS public.product_promotions
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    v_promotion public.product_promotions%ROWTYPE;
BEGIN
    SELECT *
    INTO v_promotion
    FROM public.start_subscription_promotions(ARRAY[p_product_id], p_days);

    IF NOT FOUND THEN
        RAISE EXCEPTION 'The included promotion could not be allocated';
    END IF;

    RETURN v_promotion;
END;
$function$;

-- The legacy stop RPC is disabled. Suppliers cannot free a slot by cancelling.
CREATE OR REPLACE FUNCTION public.stop_subscription_promotion(p_promotion_id uuid)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
BEGIN
    RAISE EXCEPTION 'LOCKED: included promotion allocations cannot be stopped before expiry';
END;
$function$;

-- Paid promotions expire by their own timestamp. Included allocations also
-- expire when their promotion period ends or their subscription period ends.
-- Cancelled subscriptions retain allocations until current_period_end.
CREATE OR REPLACE FUNCTION public.expire_subscription_promotions()
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path TO 'pg_catalog', 'public', 'pg_temp'
AS $function$
DECLARE
    v_now timestamptz := clock_timestamp();
BEGIN
    -- Paid and included promotions expire at their own stored expiry.
    UPDATE public.product_promotions
    SET status = 'expired'
    WHERE status = 'active'
      AND expires_at IS NOT NULL
      AND expires_at <= v_now;

    -- Included allocations also expire when the supplier has no remaining
    -- active subscription period. Do not release them merely because a plan
    -- was upgraded/downgraded or its current slot limit changed.
    UPDATE public.product_promotions pp
    SET
        status = 'expired',
        expires_at = least(coalesce(pp.expires_at, v_now), v_now)
    WHERE pp.status = 'active'
      AND pp.promotion_source = 'subscription'
      AND pp.payment_status = 'included'
      AND NOT EXISTS (
          SELECT 1
          FROM public.subscriptions s
          WHERE s.supplier_id = pp.seller_id
            AND (
                (
                    lower(coalesce(s.status, '')) = 'active'
                    AND (s.current_period_end IS NULL OR s.current_period_end > v_now)
                )
                OR
                (
                    lower(coalesce(s.status, '')) IN ('cancelled', 'canceled')
                    AND s.current_period_end IS NOT NULL
                    AND s.current_period_end > v_now
                )
            )
      );
END;
$function$;

-- Keep the entitlement lookup/usage RPC's original response contract.
REVOKE ALL ON FUNCTION public.guard_subscription_promotion_allocation_mutation()
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.guard_subscription_promotion_allocation_mutation()
    TO service_role;

REVOKE ALL ON FUNCTION public.enforce_subscription_promotion_entitlements()
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.enforce_subscription_promotion_entitlements()
    TO service_role;

REVOKE ALL ON FUNCTION public.get_subscription_promotion_usage()
    FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.get_subscription_promotion_usage()
    TO authenticated, service_role;

REVOKE ALL ON FUNCTION public.start_subscription_promotions(uuid[], integer)
    FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.start_subscription_promotions(uuid[], integer)
    TO authenticated, service_role;

REVOKE ALL ON FUNCTION public.start_subscription_promotion(uuid, integer) FROM PUBLIC, anon;
GRANT EXECUTE ON FUNCTION public.start_subscription_promotion(uuid, integer) TO authenticated, service_role;

REVOKE ALL ON FUNCTION public.stop_subscription_promotion(uuid)
    FROM PUBLIC, anon, authenticated, service_role;

REVOKE ALL ON FUNCTION public.expire_subscription_promotions()
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.expire_subscription_promotions()
    TO service_role;

REVOKE INSERT, UPDATE, DELETE ON TABLE public.product_promotions
    FROM anon, authenticated;

COMMIT;
