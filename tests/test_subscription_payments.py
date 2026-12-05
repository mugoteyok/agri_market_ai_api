import inspect
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch
from fastapi import HTTPException
from routers import subscriptions

SUPPLIER = '11111111-1111-4111-8111-111111111111'
OTHER = '22222222-2222-4222-8222-222222222222'
PAYMENT = '33333333-3333-4333-8333-333333333333'

class Query:
    def __init__(self, data=None):
        self.data = data
        self.filters = []
        self.inserted = None
        self.updated = None
        self.ordering = None
        self.limit_count = None
    def select(self, *a, **k): return self
    def eq(self, k, v): self.filters.append((k, v)); return self
    def order(self, column, desc=False): self.ordering = (column, desc); return self
    def limit(self, count): self.limit_count = count; return self
    def maybe_single(self): return self
    def insert(self, p): self.inserted = p; return self
    def update(self, p): self.updated = p; return self
    def execute(self): return SimpleNamespace(data=self.data)

class Admin:
    def __init__(self, queries, rpc_data=None):
        self.queries = iter(queries)
        self.rpc_calls = []
        self.rpc_data = rpc_data
    def table(self, name): return next(self.queries)
    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        return Query(self.rpc_data)

def context(uid=SUPPLIER): return SimpleNamespace(user=SimpleNamespace(id=uid))
def payment():
    return {'id': PAYMENT, 'supplier_id': SUPPLIER, 'status': 'pending', 'provider_reference': 'mtn-ref', 'tx_ref': 'AGRISUB-test', 'amount_ugx': '100000.00', 'raw_response': {}}
def provider(status='SUCCESSFUL'):
    return {'status': status, 'externalId': 'AGRISUB-test', 'amount': '100000', 'currency': 'EUR', 'financialTransactionId': 'mtn-tx'}

class SubscriptionRouteTests(IsolatedAsyncioTestCase):
    def test_all_routes_require_authentication(self):
        for endpoint in (subscriptions.create_subscription_payment, subscriptions.list_pending_subscription_payments, subscriptions.verify_subscription_payment, subscriptions.get_subscription_status):
            dependency = inspect.signature(endpoint).parameters['context'].default
            self.assertIs(dependency.dependency, subscriptions.get_authenticated_context)

    async def test_pending_payment_history_is_supplier_scoped_and_sanitized(self):
        history = Query([{
            'id': PAYMENT,
            'plan_id': 'pro',
            'amount_ugx': '30000.00',
            'currency': 'UGX',
            'status': 'pending',
            'provider_reference': 'private-mtn-reference',
            'created_at': '2026-12-03T10:00:00+00:00',
            'subscription_plans': {'name': 'Pro'},
            'phone_number': '256700000000',
        }])
        admin = Admin([history])
        with patch.object(subscriptions, '_admin', return_value=admin):
            result = await subscriptions.list_pending_subscription_payments(context())

        self.assertIn(('supplier_id', SUPPLIER), history.filters)
        self.assertIn(('status', 'pending'), history.filters)
        self.assertEqual(history.ordering, ('created_at', True))
        self.assertEqual(history.limit_count, 20)
        self.assertEqual(len(result['payments']), 1)
        item = result['payments'][0]
        self.assertEqual(item['payment_id'], PAYMENT)
        self.assertEqual(item['plan'], 'Pro')
        self.assertEqual(item['amount'], '30000.00')
        self.assertTrue(item['can_verify'])
        self.assertNotIn('provider_reference', item)
        self.assertNotIn('phone_number', item)

    async def test_pending_payment_history_returns_empty_list(self):
        admin = Admin([Query([])])
        with patch.object(subscriptions, '_admin', return_value=admin):
            result = await subscriptions.list_pending_subscription_payments(context())
        self.assertEqual(result, {'payments': []})

    async def test_payment_creation_rejects_another_supplier(self):
        with patch.object(subscriptions, '_admin') as admin:
            with self.assertRaises(HTTPException) as raised:
                await subscriptions.create_subscription_payment(subscriptions.SubscriptionPaymentRequest(supplier_id=OTHER, plan_id='pro', phone_number='0700000000'), context())
        self.assertEqual(raised.exception.status_code, 403)
        admin.assert_not_called()

    async def test_basic_plan_cannot_start_paid_payment(self):
        admin = Admin([Query({'id': 'basic', 'name': 'Basic', 'price_ugx': 0})])
        with patch.object(subscriptions, '_admin', return_value=admin), patch.object(subscriptions, 'normalize_collection_msisdn', return_value='256700000000'), patch.object(subscriptions, 'request_payment') as request:
            with self.assertRaises(HTTPException) as raised:
                await subscriptions.create_subscription_payment(subscriptions.SubscriptionPaymentRequest(supplier_id=SUPPLIER, plan_id='basic', phone_number='0700000000'), context())
        self.assertEqual(raised.exception.status_code, 400)
        request.assert_not_called()

    async def test_ambiguous_mtn_request_stays_pending_and_returns_recovery_ids(self):
        plan = Query({'id': 'pro', 'name': 'Pro', 'price_ugx': 100000})
        inserted = Query([{'id': PAYMENT}])
        updated = Query([])
        admin = Admin([plan, inserted, updated])
        with patch.object(subscriptions, '_admin', return_value=admin), patch.object(subscriptions, 'normalize_collection_msisdn', return_value='256700000000'), patch.object(subscriptions, 'request_payment', side_effect=TimeoutError('timeout')) as request:
            result = await subscriptions.create_subscription_payment(subscriptions.SubscriptionPaymentRequest(supplier_id=SUPPLIER, plan_id='pro', phone_number='0700000000'), context())
        self.assertEqual(result['status'], 'pending')
        self.assertFalse(result['request_accepted'])
        self.assertEqual(result['payment_id'], PAYMENT)
        self.assertTrue(result['provider_reference'])
        self.assertEqual(inserted.inserted['status'], 'pending')
        self.assertEqual(inserted.inserted['provider_reference'], result['provider_reference'])
        self.assertEqual(request.call_args.kwargs['reference_id'], result['provider_reference'])
        self.assertEqual(updated.updated['raw_response']['request_error'], 'MTN request outcome unknown')

    async def test_accepted_mtn_request_uses_preallocated_reference(self):
        plan = Query({'id': 'pro', 'name': 'Pro', 'price_ugx': 100000})
        inserted = Query([{'id': PAYMENT}])
        updated = Query([])
        admin = Admin([plan, inserted, updated])
        with patch.object(subscriptions, '_admin', return_value=admin), patch.object(subscriptions, 'normalize_collection_msisdn', return_value='256700000000'), patch.object(subscriptions, 'request_payment', side_effect=lambda **kwargs: {'accepted': True, 'status_code': 202, 'reference_id': kwargs['reference_id']}) as request:
            result = await subscriptions.create_subscription_payment(subscriptions.SubscriptionPaymentRequest(supplier_id=SUPPLIER, plan_id='pro', phone_number='0700000000'), context())
        self.assertEqual(result['status'], 'pending')
        self.assertTrue(result['request_accepted'])
        self.assertEqual(result['provider_reference'], inserted.inserted['provider_reference'])
        self.assertEqual(request.call_args.kwargs['reference_id'], inserted.inserted['provider_reference'])

    async def test_verified_success_calls_finalizer(self):
        admin = Admin([Query(payment())], {'success': True, 'status': 'active'})
        with patch.object(subscriptions, '_admin', return_value=admin), patch.object(subscriptions, 'MTN_CURRENCY', 'EUR'), patch.object(subscriptions, 'get_payment_status', return_value=provider()):
            result = await subscriptions.verify_subscription_payment(PAYMENT, context())
        self.assertEqual(result['status'], 'active')
        self.assertEqual(len(admin.rpc_calls), 1)
        name, params = admin.rpc_calls[0]
        self.assertEqual(name, 'finalize_subscription_payment')
        self.assertEqual(params['p_provider_status'], 'SUCCESSFUL')
        self.assertEqual(params['p_provider_transaction_id'], 'mtn-tx')

    async def test_mismatched_mtn_details_never_finalize(self):
        bad_responses = ({**provider(), 'externalId': 'wrong'}, {**provider(), 'amount': '100001'}, {**provider(), 'currency': 'UGX'})
        for bad in bad_responses:
            admin = Admin([Query(payment())])
            with patch.object(subscriptions, '_admin', return_value=admin), patch.object(subscriptions, 'MTN_CURRENCY', 'EUR'), patch.object(subscriptions, 'get_payment_status', return_value=bad):
                with self.assertRaises(HTTPException) as raised:
                    await subscriptions.verify_subscription_payment(PAYMENT, context())
            self.assertEqual(raised.exception.status_code, 502)
            self.assertEqual(admin.rpc_calls, [])

    async def test_pending_provider_status_does_not_finalize(self):
        admin = Admin([Query(payment())])
        with patch.object(subscriptions, '_admin', return_value=admin), patch.object(subscriptions, 'get_payment_status', return_value={'status': 'PENDING'}):
            result = await subscriptions.verify_subscription_payment(PAYMENT, context())
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(admin.rpc_calls, [])

    async def test_payment_lookup_is_supplier_scoped(self):
        lookup = Query(None)
        admin = Admin([lookup])
        with patch.object(subscriptions, '_admin', return_value=admin):
            with self.assertRaises(HTTPException) as raised:
                await subscriptions.verify_subscription_payment(PAYMENT, context())
        self.assertEqual(raised.exception.status_code, 404)
        self.assertIn(('supplier_id', SUPPLIER), lookup.filters)

    async def test_status_route_rejects_another_supplier(self):
        with patch.object(subscriptions, '_admin') as admin:
            with self.assertRaises(HTTPException) as raised:
                await subscriptions.get_subscription_status(OTHER, context())
        self.assertEqual(raised.exception.status_code, 404)
        admin.assert_not_called()

if __name__ == '__main__':
    import unittest
    unittest.main()
