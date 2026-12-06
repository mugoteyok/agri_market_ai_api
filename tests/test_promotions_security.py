import inspect
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch
from fastapi import HTTPException
from routers import promotions
from services import mtn_service

SUPPLIER="11111111-1111-4111-8111-111111111111"
OTHER="22222222-2222-4222-8222-222222222222"
PRODUCT="33333333-3333-4333-8333-333333333333"
PROMOTION="44444444-4444-4444-8444-444444444444"
PAYMENT_REF="PROMOTION-PAYMENT-REF"

class Query:
    def __init__(self,data=None):
        self.data=data
        self.filters=[]
        self.inserted=None
        self.updated=None
    def select(self,*a,**k): return self
    def eq(self,k,v): self.filters.append((k,v)); return self
    def in_(self,k,v): self.filters.append((k,v)); return self
    def lte(self,k,v): self.filters.append((k,v)); return self
    def gt(self,k,v): self.filters.append((k,v)); return self
    def order(self,*a,**k): return self
    def limit(self,*a,**k): return self
    def insert(self,p): self.inserted=p; return self
    def update(self,p): self.updated=p; return self
    def execute(self): return SimpleNamespace(data=self.data)

class Client:
    def __init__(self,*queries):
        self.queries=list(queries)
        self.tables=[]
    def table(self,name):
        self.tables.append(name)
        return self.queries.pop(0)

def make_context(uid=SUPPLIER,db=None):
    return SimpleNamespace(user=SimpleNamespace(id=uid),db=db or Client())

def promotion_row():
    return {"id":PROMOTION,"seller_id":SUPPLIER,"product_id":PRODUCT,"seller_type":"supplier","promotion_type":"discounted","duration_days":7,"original_price":10000,"promoted_price":8000,"discount_percentage":20,"payment_status":"pending","payment_reference":PAYMENT_REF,"mtn_reference_id":"MTN-REFERENCE","status":"pending"}

def product_row():
    return {"id":PRODUCT,"product_name":"Farm input","product_type":"supply","seller_id":SUPPLIER,"seller_type":"supplier","price_per_unit":10000}

def provider_status(status="SUCCESSFUL",**overrides):
    data={"status":status,"externalId":PAYMENT_REF,"amount":"5000","currency":"UGX"}
    data.update(overrides)
    return data

class PromotionSecurityTests(IsolatedAsyncioTestCase):
    def test_all_private_routes_require_authentication(self):
        endpoints=(promotions.create_promotion,promotions.pay_for_promotion,promotions.check_promotion_payment_status,promotions.get_supplier_promotions,promotions.cancel_promotion,promotions.expire_promotion)
        for endpoint in endpoints:
            dependency=inspect.signature(endpoint).parameters["context"].default
            self.assertIs(dependency.dependency,promotions.get_authenticated_context)

    async def test_create_rejects_another_supplier_before_database_access(self):
        db=Client()
        request=promotions.PromotionCreate(product_id=PRODUCT,seller_id=OTHER,promoted_price=8000,duration_days=7)
        with patch.object(promotions,"get_admin_supabase") as admin:
            with self.assertRaises(HTTPException) as raised:
                await promotions.create_promotion(request,make_context(db=db))
        self.assertEqual(raised.exception.status_code,403)
        self.assertEqual(db.tables,[])
        admin.assert_not_called()

    async def test_create_rejects_product_owned_by_another_supplier(self):
        db=Client(Query([{"seller_id":OTHER}]))
        request=promotions.PromotionCreate(product_id=PRODUCT,seller_id=SUPPLIER,promoted_price=8000,duration_days=7)
        with patch.object(promotions,"get_admin_supabase") as admin:
            with self.assertRaises(HTTPException) as raised:
                await promotions.create_promotion(request,make_context(db=db))
        self.assertEqual(raised.exception.status_code,403)
        admin.assert_not_called()

    async def test_supplier_cannot_read_another_suppliers_promotions(self):
        db=Client()
        with self.assertRaises(HTTPException) as raised:
            await promotions.get_supplier_promotions(OTHER,make_context(db=db))
        self.assertEqual(raised.exception.status_code,403)
        self.assertEqual(db.tables,[])

    async def test_supplier_promotion_read_is_scoped_to_authenticated_seller(self):
        query=Query([])
        result=await promotions.get_supplier_promotions(SUPPLIER,make_context(db=Client(query)))
        self.assertEqual(result,[])
        self.assertIn(("seller_id",SUPPLIER),query.filters)

    async def test_payment_lookup_is_scoped_to_authenticated_seller(self):
        query=Query(None)
        with self.assertRaises(HTTPException) as raised:
            await promotions.pay_for_promotion(PROMOTION,promotions.PromotionPaymentRequest(mobile_number="0700000000"),make_context(db=Client(query)))
        self.assertEqual(raised.exception.status_code,404)
        self.assertIn(("seller_id",SUPPLIER),query.filters)

    async def test_payment_status_lookup_is_scoped_to_authenticated_seller(self):
        query=Query(None)
        with self.assertRaises(HTTPException) as raised:
            await promotions.check_promotion_payment_status(PROMOTION,make_context(db=Client(query)))
        self.assertEqual(raised.exception.status_code,404)
        self.assertIn(("seller_id",SUPPLIER),query.filters)

    async def test_cancel_and_expire_updates_are_seller_scoped(self):
        for endpoint in (promotions.cancel_promotion, promotions.expire_promotion):
            query = Query([])
            admin = Client(query)
            with patch.object(promotions, "get_admin_supabase", return_value=admin):
                with self.assertRaises(HTTPException) as raised:
                    await endpoint(PROMOTION, make_context())

            self.assertEqual(raised.exception.status_code, 404)
            self.assertIn(("id", PROMOTION), query.filters)
            self.assertIn(("seller_id", SUPPLIER), query.filters)

            if endpoint is promotions.cancel_promotion:
                self.assertIn(("promotion_source", "subscription"), query.filters)
                self.assertIn(("payment_status", "included"), query.filters)
                self.assertIn(("status", "active"), query.filters)
                self.assertEqual(query.updated, {"status": "stopped"})
            else:
                self.assertIn(("status", "active"), query.filters)
                self.assertIn(("payment_status", ["paid", "included"]), query.filters)
                expiry_filters = [
                    value for key, value in query.filters if key == "expires_at"
                ]
                self.assertEqual(len(expiry_filters), 1)
                self.assertTrue(expiry_filters[0].endswith("+00:00"))
                self.assertEqual(query.updated, {"status": "expired"})



    async def test_cancel_stops_only_active_subscription_included_promotion(self):
        query = Query([{"id": PROMOTION, "status": "stopped"}])
        admin = Client(query)

        with patch.object(promotions, "get_admin_supabase", return_value=admin):
            result = await promotions.cancel_promotion(PROMOTION, make_context())

        self.assertEqual(result["promotion"]["status"], "stopped")
        self.assertEqual(query.updated, {"status": "stopped"})
        self.assertIn(("seller_id", SUPPLIER), query.filters)
        self.assertIn(("promotion_source", "subscription"), query.filters)
        self.assertIn(("payment_status", "included"), query.filters)
        self.assertIn(("status", "active"), query.filters)

    async def test_expire_requires_active_paid_or_included_promotion_past_expiry(self):
        query = Query([{"id": PROMOTION, "status": "expired"}])
        admin = Client(query)

        with patch.object(promotions, "get_admin_supabase", return_value=admin):
            result = await promotions.expire_promotion(PROMOTION, make_context())

        self.assertEqual(result["promotion"]["status"], "expired")
        self.assertEqual(query.updated, {"status": "expired"})
        self.assertIn(("seller_id", SUPPLIER), query.filters)
        self.assertIn(("status", "active"), query.filters)
        self.assertIn(("payment_status", ["paid", "included"]), query.filters)
        self.assertTrue(any(key == "expires_at" for key, _ in query.filters))

    async def test_public_active_promotions_include_paid_and_included(self):
        query=Query([{"payment_status":"paid"},{"payment_status":"included"}])
        with patch.object(promotions,"supabase",Client(query)):
            result=await promotions.get_active_promotions()
        self.assertEqual(len(result),2)
        self.assertIn(("payment_status",["paid","included"]),query.filters)

    async def test_verified_success_activates_only_pending_supplier_promotion(self):
        promotion_query=Query([promotion_row()])
        product_query=Query([product_row()])
        db=Client(promotion_query,product_query)
        update_query=Query([{"id":PROMOTION,"payment_status":"paid","status":"active"}])
        admin=Client(update_query)
        with patch.object(mtn_service,"MTN_CURRENCY","UGX"), patch.object(promotions,"get_payment_status",return_value=provider_status()), patch.object(promotions,"get_admin_supabase",return_value=admin), patch.object(promotions,"notify_seller"), patch.object(promotions,"notify_all_farmers"):
            result=await promotions.check_promotion_payment_status(PROMOTION,make_context(db=db))
        self.assertEqual(result["payment_status"],"paid")
        self.assertEqual(result["status"],"active")
        self.assertEqual(update_query.updated["payment_status"],"paid")
        self.assertIn(("id",PROMOTION),update_query.filters)
        self.assertIn(("seller_id",SUPPLIER),update_query.filters)
        self.assertIn(("payment_status","pending"),update_query.filters)

    async def test_mismatched_mtn_details_never_activate_promotion(self):
        bad_responses=(provider_status(externalId="WRONG-REFERENCE"),provider_status(amount="5001"),provider_status(currency="EUR"))
        for bad in bad_responses:
            db=Client(Query([promotion_row()]))
            admin=Mock()
            with patch.object(mtn_service,"MTN_CURRENCY","UGX"), patch.object(promotions,"get_payment_status",return_value=bad), patch.object(promotions,"get_admin_supabase",return_value=admin):
                with self.assertRaises(HTTPException) as raised:
                    await promotions.check_promotion_payment_status(PROMOTION,make_context(db=db))
            self.assertEqual(raised.exception.status_code,502)
            admin.assert_not_called()

    async def test_pending_mtn_result_does_not_activate_promotion(self):
        db=Client(Query([promotion_row()]))
        admin=Mock()
        with patch.object(promotions,"get_payment_status",return_value={"status":"PENDING"}), patch.object(promotions,"get_admin_supabase",return_value=admin):
            result=await promotions.check_promotion_payment_status(PROMOTION,make_context(db=db))
        self.assertEqual(result["payment_status"],"pending")
        self.assertEqual(result["status"],"pending")
        admin.assert_not_called()

    async def test_verified_failed_payment_is_marked_failed_not_active(self):
        db=Client(Query([promotion_row()]))
        update_query=Query([{"id":PROMOTION,"payment_status":"failed"}])
        admin=Client(update_query)
        with patch.object(mtn_service,"MTN_CURRENCY","UGX"), patch.object(promotions,"get_payment_status",return_value=provider_status(status="FAILED")), patch.object(promotions,"get_admin_supabase",return_value=admin):
            result=await promotions.check_promotion_payment_status(PROMOTION,make_context(db=db))
        self.assertEqual(result["payment_status"],"failed")
        self.assertEqual(update_query.updated,{"payment_status":"failed"})
        self.assertIn(("seller_id",SUPPLIER),update_query.filters)

        self.assertIn(("payment_status","pending"),update_query.filters)

    async def test_delayed_failed_result_does_not_overwrite_concurrent_success(self):

        db=Client(Query([promotion_row()]),Query([{"id":PROMOTION,"payment_status":"paid","status":"active"}]))

        update_query=Query([])

        admin=Client(update_query)

        with patch.object(mtn_service,"MTN_CURRENCY","UGX"), patch.object(promotions,"get_payment_status",return_value=provider_status(status="FAILED")), patch.object(promotions,"get_admin_supabase",return_value=admin):

            result=await promotions.check_promotion_payment_status(PROMOTION,make_context(db=db))

        self.assertEqual(result["payment_status"],"paid")

        self.assertEqual(result["status"],"active")

        self.assertIn(("payment_status","pending"),update_query.filters)



    async def test_failed_payment_write_error_is_not_reported_as_saved(self):

        db=Client(Query([promotion_row()]))

        update_query=Query([])

        admin=Client(update_query)

        with patch.object(mtn_service,"MTN_CURRENCY","UGX"), patch.object(promotions,"get_payment_status",return_value=provider_status(status="FAILED")), patch.object(promotions,"get_admin_supabase",return_value=admin), patch.object(update_query,"execute",side_effect=RuntimeError("database unavailable")):

            with self.assertRaises(HTTPException) as raised:

                await promotions.check_promotion_payment_status(PROMOTION,make_context(db=db))

        self.assertEqual(raised.exception.status_code,502)



if __name__=="__main__":
    import unittest
    unittest.main()
