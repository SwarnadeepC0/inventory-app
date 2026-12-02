"""Tests for the Meta CRM integration.

Run with:  python -m unittest discover -s tests -v
"""

import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('META_CRM_FILE_LOG', '0')

import meta_crm  # noqa: E402


class NormalizationTests(unittest.TestCase):

    def test_email_is_trimmed_and_lowercased(self):
        self.assertEqual(meta_crm.normalize_email('  John_Smith@Gmail.com '),
                         'john_smith@gmail.com')

    def test_phone_gains_country_code(self):
        self.assertEqual(meta_crm.normalize_phone('9876543210', '91'), '919876543210')

    def test_phone_with_symbols_and_country_code(self):
        self.assertEqual(meta_crm.normalize_phone('+91 98765-43210', '91'),
                         '919876543210')

    def test_phone_with_leading_zero(self):
        self.assertEqual(meta_crm.normalize_phone('09876543210', '91'),
                         '919876543210')

    def test_empty_phone(self):
        self.assertEqual(meta_crm.normalize_phone('', '91'), '')

    def test_sha256_matches_meta_documentation_vectors(self):
        # Values published in Meta's customer information parameter docs.
        self.assertEqual(
            meta_crm.sha256_hex('john_smith@gmail.com'),
            '62a14e44f765419d10fea99367361a727c12365e2520f32218d505ed9aa0f62f')
        self.assertEqual(
            meta_crm.sha256_hex('16505551212'),
            'e323ec626319ca94ee8bff2e4c87cf613be6ea19919ed1364124e16807ab3176')


class EventBuildingTests(unittest.TestCase):

    def test_lead_event_matches_meta_crm_shape(self):
        event = meta_crm.build_lead_event(
            email='Asha@Example.com',
            phone='9876543210',
            external_id='Asha Rao',
            event_id='customer:Asha Rao',
            event_time=1673035686,
        )

        self.assertEqual(event['event_name'], 'Lead')
        self.assertEqual(event['event_time'], 1673035686)
        self.assertEqual(event['action_source'], 'system_generated')
        self.assertEqual(event['custom_data']['event_source'], 'crm')
        self.assertEqual(event['event_id'], 'customer:Asha Rao')
        self.assertEqual(
            event['user_data']['em'],
            [meta_crm.sha256_hex('asha@example.com')])
        self.assertEqual(
            event['user_data']['ph'],
            [meta_crm.sha256_hex('919876543210')])
        self.assertIn('external_id', event['user_data'])
        self.assertNotIn('asha@example.com', json.dumps(event))

    def test_event_without_identifiers_has_empty_user_data(self):
        event = meta_crm.build_lead_event()
        self.assertEqual(event['user_data'], {})

    def test_meta_lead_id_is_an_integer(self):
        event = meta_crm.build_lead_event(email='a@example.com', lead_id='1234567890123456')
        self.assertEqual(event['user_data']['lead_id'], 1234567890123456)
        self.assertIsInstance(event['user_data']['lead_id'], int)

    def test_numeric_lead_id_is_stable(self):
        first = meta_crm.numeric_lead_id('Asha Rao')
        second = meta_crm.numeric_lead_id('Asha Rao')
        self.assertEqual(first, second)
        self.assertIsInstance(first, int)


class LeadMappingTests(unittest.TestCase):

    def test_lead_to_customer_includes_meta_attribution(self):
        lead = {
            'id': 'lead-1',
            'campaign_id': 'cmp-1',
            'adset_id': 'aset-1',
            'ad_id': 'ad-1',
            'form_id': 'form-1',
            'field_data': [
                {'name': 'full_name', 'values': ['Asha Rao']},
                {'name': 'email', 'values': ['asha@example.com']},
            ],
        }
        customer = meta_crm.lead_to_customer(lead)
        self.assertEqual(customer['meta_lead_id'], 'lead-1')
        self.assertEqual(customer['meta_campaign_id'], 'cmp-1')
        self.assertEqual(customer['meta_adset_id'], 'aset-1')
        self.assertEqual(customer['meta_ad_id'], 'ad-1')
        self.assertEqual(customer['meta_form_id'], 'form-1')
        self.assertEqual(customer['source'], 'Meta Lead Ads')


class SignatureTests(unittest.TestCase):

    def setUp(self):
        self._saved = meta_crm.CONFIG.copy()
        meta_crm.CONFIG['app_secret'] = 'test-app-secret'

    def tearDown(self):
        meta_crm.CONFIG.clear()
        meta_crm.CONFIG.update(self._saved)

    def _sign(self, body):
        return 'sha256=' + hmac.new(b'test-app-secret', body, hashlib.sha256).hexdigest()

    def test_valid_signature(self):
        body = b'{"object":"page"}'
        self.assertTrue(meta_crm.verify_signature(body, self._sign(body)))

    def test_bad_signature(self):
        body = b'{"object":"page"}'
        self.assertFalse(meta_crm.verify_signature(body, 'sha256=deadbeef'))

    def test_missing_signature(self):
        self.assertFalse(meta_crm.verify_signature(b'{}', ''))

    def test_missing_secret_rejects(self):
        meta_crm.CONFIG['app_secret'] = ''
        body = b'{}'
        self.assertFalse(meta_crm.verify_signature(body, self._sign(body)))


class WebhookTests(unittest.TestCase):

    def setUp(self):
        self._saved = meta_crm.CONFIG.copy()
        meta_crm.CONFIG['app_secret'] = 'test-app-secret'
        self.tmp_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.tmp_dir, 'meta_leads.json')
        self._state_patch = mock.patch.object(meta_crm, 'LEADS_STATE_FILE', self.state_file)
        self._state_patch.start()

    def tearDown(self):
        self._state_patch.stop()
        meta_crm.CONFIG.clear()
        meta_crm.CONFIG.update(self._saved)
        if os.path.exists(self.state_file):
            os.remove(self.state_file)
        os.rmdir(self.tmp_dir)

    def _payload(self, leadgen_id='123'):
        body = {
            'object': 'page',
            'entry': [{
                'id': 'page-1',
                'changes': [{
                    'field': 'leadgen',
                    'value': {
                        'leadgen_id': leadgen_id,
                        'form_id': 'form-1',
                        'page_id': 'page-1',
                    },
                }],
            }],
        }
        raw = json.dumps(body).encode('utf-8')
        signature = 'sha256=' + hmac.new(
            b'test-app-secret', raw, hashlib.sha256).hexdigest()
        return raw, signature

    def test_rejects_invalid_signature(self):
        status, payload = meta_crm.handle_webhook(b'{}', 'sha256=nope')
        self.assertEqual(status, 403)

    def test_ignores_non_page_objects(self):
        raw = json.dumps({'object': 'instagram', 'entry': []}).encode('utf-8')
        signature = 'sha256=' + hmac.new(
            b'test-app-secret', raw, hashlib.sha256).hexdigest()
        status, payload = meta_crm.handle_webhook(raw, signature)
        self.assertEqual(status, 200)
        self.assertEqual(payload['status'], 'ignored')

    def test_creates_customer_and_is_idempotent(self):
        raw, signature = self._payload('lead-123')
        lead = {
            'id': 'lead-123',
            'created_time': '2026-12-01T10:00:00+0000',
            'campaign_id': 'camp-1',
            'adset_id': 'adset-1',
            'ad_id': 'ad-1',
            'form_id': 'form-1',
            'field_data': [
                {'name': 'full_name', 'values': ['Asha Rao']},
                {'name': 'email', 'values': ['asha@example.com']},
                {'name': 'phone_number', 'values': ['9876543210']},
                {'name': 'city', 'values': ['Kolkata']},
            ],
        }
        saved = []

        def save_customer(customer):
            saved.append(customer)
            return True, 'Customer created'

        with mock.patch.object(meta_crm, 'fetch_lead',
                               return_value={'ok': True, 'lead': lead}):
            status, payload = meta_crm.handle_webhook(raw, signature,
                                                      save_customer=save_customer)
            self.assertEqual(status, 200)
            self.assertEqual(payload['processed'], 1)

            # A Meta retry of the same lead must not create a second customer.
            status, payload = meta_crm.handle_webhook(raw, signature,
                                                      save_customer=save_customer)

        self.assertEqual(status, 200)
        self.assertEqual(payload['skipped'], 1)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]['display_name'], 'Asha Rao')
        self.assertEqual(saved[0]['email'], 'asha@example.com')
        self.assertEqual(saved[0]['phone1'], '9876543210')
        self.assertEqual(saved[0]['city'], 'Kolkata')
        self.assertEqual(saved[0]['source'], 'Meta Lead Ads')
        self.assertEqual(saved[0]['meta_lead_id'], 'lead-123')
        self.assertEqual(saved[0]['meta_campaign_id'], 'camp-1')
        self.assertEqual(saved[0]['meta_adset_id'], 'adset-1')
        self.assertEqual(saved[0]['meta_ad_id'], 'ad-1')
        self.assertEqual(saved[0]['meta_form_id'], 'form-1')
        self.assertEqual(saved[0]['meta_page_id'], 'page-1')

    def test_fetch_failure_asks_meta_to_retry(self):
        raw, signature = self._payload('lead-bad')
        with mock.patch.object(meta_crm, 'fetch_lead',
                               return_value={'ok': False, 'error': 'boom'}):
            status, payload = meta_crm.handle_webhook(raw, signature,
                                                      save_customer=lambda c: (True, 'ok'))
        self.assertEqual(status, 500)
        self.assertEqual(payload['failed'], 1)


class PurchaseTests(unittest.TestCase):

    def setUp(self):
        self._saved = meta_crm.CONFIG.copy()
        meta_crm.CONFIG['default_country_code'] = '91'
        self.tmp_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.tmp_dir, 'meta_purchases.json')
        self._patch = mock.patch.object(meta_crm, 'PURCHASES_STATE_FILE', self.state_file)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        meta_crm.CONFIG.clear()
        meta_crm.CONFIG.update(self._saved)
        if os.path.exists(self.state_file):
            os.remove(self.state_file)
        os.rmdir(self.tmp_dir)

    def test_purchase_event_has_value_currency_and_order_id(self):
        event = meta_crm.build_purchase_event(
            'ORD0007', 1234.5, 'inr',
            email='asha@example.com',
            phone='9876543210',
            external_id='Asha Rao',
            event_time=1673035686,
        )
        self.assertEqual(event['event_name'], 'Purchase')
        self.assertEqual(event['custom_data']['value'], 1234.5)
        self.assertEqual(event['custom_data']['currency'], 'INR')
        self.assertEqual(event['custom_data']['order_id'], 'ORD0007')
        self.assertEqual(event['event_id'], 'order:ORD0007')
        self.assertEqual(event['action_source'], 'system_generated')
        self.assertNotIn('asha@example.com', json.dumps(event))

    def test_purchase_ledger_is_idempotent(self):
        self.assertFalse(meta_crm.purchase_already_sent('ORD0007'))
        meta_crm.mark_purchase_sent('ORD0007')
        self.assertTrue(meta_crm.purchase_already_sent('ORD0007'))

    def test_disabled_integration_does_not_mark_purchase(self):
        meta_crm.CONFIG['enabled'] = False
        result = meta_crm.send_purchase_event_async(
            'ORD0008', 100, email='a@example.com')
        self.assertFalse(result['ok'])
        self.assertFalse(meta_crm.purchase_already_sent('ORD0008'))

    def test_successful_purchase_marks_order(self):
        meta_crm.CONFIG['send_async'] = False
        with mock.patch.object(meta_crm, 'send_events', return_value={'ok': True}):
            result = meta_crm.send_purchase_event_async(
                'ORD0009', 500, email='a@example.com', phone='9876543210')
        self.assertTrue(result['ok'])
        self.assertTrue(meta_crm.purchase_already_sent('ORD0009'))


class MakeBridgeTests(unittest.TestCase):

    def setUp(self):
        self._saved = meta_crm.CONFIG.copy()
        meta_crm.CONFIG['make_webhook_token'] = 'test-make-secret'
        self.tmp_dir = tempfile.mkdtemp()
        self.state_file = os.path.join(self.tmp_dir, 'meta_leads.json')
        self._state_patch = mock.patch.object(meta_crm, 'LEADS_STATE_FILE', self.state_file)
        self._state_patch.start()

    def tearDown(self):
        self._state_patch.stop()
        meta_crm.CONFIG.clear()
        meta_crm.CONFIG.update(self._saved)
        if os.path.exists(self.state_file):
            os.remove(self.state_file)
        os.rmdir(self.tmp_dir)

    def test_token_check(self):
        self.assertTrue(meta_crm.make_token_ok('test-make-secret'))
        self.assertFalse(meta_crm.make_token_ok('wrong'))
        self.assertFalse(meta_crm.make_token_ok(''))

    def test_missing_token_config_rejects(self):
        meta_crm.CONFIG['make_webhook_token'] = ''
        self.assertFalse(meta_crm.make_token_ok('test-make-secret'))

    def test_field_data_payload_creates_customer(self):
        payload = {
            'id': 'make-lead-1',
            'form_id': 'form-1',
            'campaign_id': 'camp-1',
            'field_data': [
                {'name': 'full_name', 'values': ['Asha Rao']},
                {'name': 'email', 'values': ['asha@example.com']},
                {'name': 'phone_number', 'values': ['9876543210']},
            ],
        }
        saved = []

        def save_customer(customer):
            saved.append(customer)
            return True, 'ok'

        status, body = meta_crm.handle_make_lead(payload, save_customer=save_customer)
        self.assertEqual(status, 200)
        self.assertEqual(body['processed'], 1)
        self.assertEqual(saved[0]['display_name'], 'Asha Rao')
        self.assertEqual(saved[0]['meta_campaign_id'], 'camp-1')
        self.assertEqual(saved[0]['source'], 'Meta Lead Ads')

        # A retry of the same lead must not create a second customer.
        status, body = meta_crm.handle_make_lead(payload, save_customer=save_customer)
        self.assertEqual(body['skipped'], 1)
        self.assertEqual(len(saved), 1)

    def test_flat_payload_creates_customer(self):
        payload = {
            'leadgen_id': 'make-lead-2',
            'full_name': 'Rahul Sen',
            'email': 'rahul@example.com',
            'phone_number': '9123456780',
        }
        saved = []

        def save_customer(customer):
            saved.append(customer)
            return True, 'ok'

        status, body = meta_crm.handle_make_lead(payload, save_customer=save_customer)
        self.assertEqual(status, 200)
        self.assertEqual(saved[0]['display_name'], 'Rahul Sen')
        self.assertEqual(saved[0]['email'], 'rahul@example.com')
        self.assertEqual(saved[0]['phone1'], '9123456780')
        self.assertEqual(saved[0]['meta_lead_id'], 'make-lead-2')

    def test_missing_lead_id_is_rejected(self):
        status, _ = meta_crm.handle_make_lead({'full_name': 'X'},
                                              save_customer=lambda c: (True, 'ok'))
        self.assertEqual(status, 400)

    def test_empty_payload_is_rejected(self):
        status, _ = meta_crm.handle_make_lead({}, save_customer=lambda c: (True, 'ok'))
        self.assertEqual(status, 400)


if __name__ == '__main__':
    unittest.main()
