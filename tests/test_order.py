"""Verify the money-moving and name-handling paths without placing an OVHcloud order."""

import hashlib
import json
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
import sys


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = types.ModuleType("odAccess")
PACKAGE.__path__ = [str(ROOT / "addon" / "globalPlugins" / "odAccess")]
sys.modules["odAccess"] = PACKAGE

from odAccess import api
from odAccess import domains
from odAccess.state import Store


ACCOUNT = {
    "id": "test-ovh",
    "name": "Example Holder",
    "region": "PL",
    "credentials": {"application_key": "TestApp", "application_secret": "ExampleSecret", "consumer_key": "TestConsumer"},
}
WHEN = 1796762700
PRICE = {"text": "24,60 PLN", "currencyCode": "PLN", "value": "24.60"}
OFFER = {
    "orderable": True, "action": "create", "pricingMode": "create-default", "duration": ["P2Y", "P1Y"],
    "prices": [{"label": "TOTAL", "price": PRICE}, {"label": "RENEW", "price": PRICE}],
}
CART = "/order/cart/cart-123"


class FixtureClient:
    def __init__(self):
        self.calls = []
        self.total = PRICE
        self.item = "standard domain"
        self.default = 11
        self.checkout_response = {"orderId": 12345, "url": "https://www.ovh.com/cgi-bin/order/displayOrder.cgi?orderId=12345"}
        self.requirements = [
            {"label": "OWNER_LEGAL_AGE", "type": "bool"},
            {"label": "OWNER_CONTACT", "type": "/me/contact", "required": False},
            {"label": "ADMIN_ACCOUNT", "type": "Nichandle"},
            {"label": "TECH_ACCOUNT", "type": "Nichandle", "required": True},
            {"label": "DNS", "type": "string", "required": False},
            {"label": "DNS_SERVERS", "type": "string", "required": True},
            {"label": "DNS_ZONE", "type": "boolean", "required": True},
            {"label": "Zone File", "type": "string"},
            {"label": "zoneRecords", "type": "json", "required": True},
            {"label": "OPTIONAL_CART_SETTING", "type": "string", "required": False},
            {"label": "SETTING_WITHOUT_REQUIRED_FLAG", "type": "string"},
        ]

    def unix_time(self):
        return WHEN

    def get(self, path, *, query=None, public=False):
        self.calls.append(("GET", path, query))
        if path == CART + "/domain":
            return [OFFER, {**OFFER, "action": "transfer"}]
        if path == CART + "/item/1/requiredConfiguration":
            return self.requirements
        if path == CART + "/checkout":
            return {
                "contracts": [{"name": "Terms", "url": "https://www.ovhcloud.com/"}],
                "prices": {"withTax": self.total},
                "details": [{"description": self.item}],
            }
        if path == "/me/payment/method":
            return [self.default]
        if path.startswith("/me/payment/method/"):
            return {"default": True, "label": "Card •••• 1234", "status": "VALID"}
        if path == "/me/order":
            return [12345]
        if path == "/me/order/12345":
            return {"priceWithTax": PRICE, "url": "https://www.ovh.com/cgi-bin/order/displayOrder.cgi"}
        if path == "/me/order/12345/details":
            return [4321]
        if path == "/me/order/12345/details/4321":
            return {"domain": "example.pl"}
        if path == "/me/order/12345/status":
            return "delivered"
        raise AssertionError(path)

    def post(self, path, data=None, *, public=False):
        self.calls.append(("POST", path, data))
        if path == "/order/cart":
            return {"cartId": "cart-123"}
        if path == CART + "/assign" or path.endswith("/configuration"):
            return None
        if path == CART + "/domain":
            return {"itemId": 1, "settings": {"domain": data["domain"]}}
        if path == CART + "/checkout":
            if isinstance(self.checkout_response, Exception):
                raise self.checkout_response
            return self.checkout_response
        raise AssertionError(path)


class DomainTests(unittest.TestCase):
    def test_international_name_round_trip(self):
        self.assertEqual(domains.names_for("Żółć", ".pl, com, .pl"), ["xn--kda4b0koi.pl", "xn--kda4b0koi.com"])
        self.assertEqual(domains.display_name(domains.names_for("faß.de", "")[0]), "faß.de")
        self.assertEqual(domains.names_for("example.co.uk.", ""), ["example.co.uk"])
        for invalid in ("https://example.pl", "example..pl", "fa ss.de", "_example.pl"):
            with self.subTest(invalid=invalid), self.assertRaises(api.ServiceError):
                domains.names_for(invalid, "pl")

    def test_a_transfer_or_unorderable_offer_cannot_be_bought(self):
        for offer in ({**OFFER, "action": "transfer"}, {**OFFER, "orderable": False}):
            result = domains._offer_from("example.pl", [offer])
            self.assertEqual(result.status, "unavailable")
            self.assertFalse(result.durations)
        self.assertEqual(domains._offer_from("example.pl", [OFFER]).durations, ("P1Y", "P2Y"))

    def test_order_links_are_restricted_and_registry_terms_can_be_read(self):
        self.assertEqual(api.ovh_url("http://www.ovh.com/order?a=b"), "https://www.ovh.com/order?a=b")
        for blocked in ("https://ovh.com.evil.example/order", "https://ovh.com@evil.example/", "file:///C:/Windows", "https://ovh.com:1444"):
            with self.subTest(blocked=blocked):
                self.assertEqual(api.ovh_url(blocked), "")
        self.assertEqual(api.terms_url("https://www.dns.pl/en/regulations"), "https://www.dns.pl/en/regulations")
        self.assertEqual(api.terms_url("file:///C:/Windows"), "")

    def test_request_signature_matches_method_url_body_and_time(self):
        credentials = api.Credentials("Application", "Secret", "Consumer")
        client = api.Client(credentials)
        with patch.object(client, "unix_time", return_value=WHEN), patch.object(client._opener, "open", return_value=BytesIO(b"{}")) as open_request:
            client.post(CART + "/domain", {"domain": "example.pl"})
        request = open_request.call_args.args[0]
        url = api.ROOT + CART + "/domain"
        body = '{"domain":"example.pl"}'
        material = f"Secret+Consumer+POST+{url}+{body}+{WHEN}"
        self.assertEqual(request.data, body.encode())
        self.assertEqual(request.get_header("X-ovh-signature"), "$1$" + hashlib.sha1(material.encode()).hexdigest())


class OrderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.store = Store(self.directory)
        self.client = FixtureClient()
        self.service = domains.Domains(ACCOUNT, "PL", self.store, self.client)
        offer = self.service.search(["example.pl"])[0]
        self.draft = self.service.prepare(offer, "P1Y")

    def quote(self):
        return self.service.review(self.draft, {"OWNER_LEGAL_AGE": "true"})

    def checkouts(self):
        return [data for method, path, data in self.client.calls if method == "POST" and path.endswith("/checkout")]

    def test_account_and_dns_settings_are_left_to_ovhcloud(self):
        self.client.requirements = [
            field for field in self.client.requirements if field["label"] != "OWNER_LEGAL_AGE"
        ]
        draft = self.service.prepare(self.draft.offer, "P1Y")
        self.assertEqual(draft.requirements, ())
        review = self.service.review(draft, {})
        self.assertEqual(review.holder, ACCOUNT["name"])
        self.assertIn(("GET", CART + "/checkout", None), self.client.calls)
        cart_writes = [(path, value) for method, path, value in self.client.calls if method == "POST"]
        path, item = cart_writes[-1]
        self.assertEqual(path, CART + "/domain")
        self.assertEqual(item, {
            "domain": "example.pl", "duration": "P1Y", "quantity": 1, "pricingMode": "create-default",
        })
        self.assertFalse(any(path.endswith("/configuration") for path, _ in cart_writes))

    def test_only_required_registry_inputs_are_posted(self):
        self.assertEqual(self.draft.requirements, (domains.Requirement("OWNER_LEGAL_AGE", "bool"),))
        review = self.service.review(self.draft, {
            "OWNER_LEGAL_AGE": "true", "ADMIN_ACCOUNT": "different-ovh",
            "OWNER_CONTACT": "123", "DNS": "custom.example", "zoneRecords": "[]",
        })
        self.assertEqual(review.holder, ACCOUNT["name"])
        configurations = [
            data for method, path, data in self.client.calls if method == "POST" and path.endswith("/configuration")
        ]
        self.assertEqual(configurations, [{"label": "OWNER_LEGAL_AGE", "value": "true"}])

    def test_requires_explicit_consent_and_an_unchanged_review(self):
        with self.assertRaisesRegex(api.ServiceError, "required_field"):
            self.service.review(self.draft, {})
        reviewed = self.quote()
        with self.assertRaisesRegex(api.ServiceError, "need_consent"):
            self.service.submit(reviewed, False, False, True)
        self.client.total = {**PRICE, "value": "30.00"}
        with self.assertRaisesRegex(api.ServiceError, "quote_changed"):
            self.service.submit(reviewed, False, True, True)
        self.client.total = PRICE
        self.client.item = "a different product for the same price"
        with self.assertRaisesRegex(api.ServiceError, "quote_changed"):
            self.service.submit(reviewed, False, True, True)
        self.assertEqual(self.checkouts(), [])
        self.assertEqual(self.store.read()["orders"], [])

    def test_default_payment_is_opt_in_and_checked_again(self):
        reviewed = self.quote()
        self.client.default = 22
        with self.assertRaisesRegex(api.ServiceError, "payment_changed"):
            self.service.submit(reviewed, True, True, True)
        self.assertEqual(self.checkouts(), [])
        self.client.default = 11
        order = self.service.submit(reviewed, True, True, True)
        self.assertEqual(order["order_id"], 12345)
        self.assertEqual(self.checkouts(), [{"autoPayWithPreferredPaymentMethod": True, "waiveRetractationPeriod": True}])

    def test_uncertain_checkout_is_recorded_and_recovered_without_retrying(self):
        reviewed = self.quote()
        self.client.checkout_response = api.ConnectionError()
        with self.assertRaisesRegex(api.ServiceError, "checkout_uncertain"):
            self.service.submit(reviewed, False, True, True)
        entry = self.store.read()["orders"][0]
        self.assertIsNone(entry["order_id"])
        with self.assertRaisesRegex(api.ServiceError, "existing_order"):
            self.service.submit(reviewed, False, True, True)
        recovered = self.service.refresh_order(entry)
        self.assertEqual(recovered["order_id"], 12345)
        self.assertEqual(recovered["status"], "delivered")
        self.assertEqual(self.checkouts(), [{"autoPayWithPreferredPaymentMethod": False, "waiveRetractationPeriod": True}])

    def test_two_instances_cannot_start_the_same_checkout(self):
        first = {"cart_id": "first", "account": "test-ovh", "domain": "example.pl", "status": "pending", "order_id": None}
        second = {**first, "cart_id": "second"}

        def reserve(entry):
            try:
                Store(self.directory).start_order(entry)
            except api.ServiceError as error:
                return error.reason
            return "started"

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, (first, second)))
        self.assertCountEqual(results, ["existing_order", "started"])
        self.assertEqual(len(self.store.read()["orders"]), 1)

    def test_account_and_order_data_are_encrypted_and_preserved_on_disconnect(self):
        self.store.save_account(ACCOUNT, "PL")
        self.assertEqual(self.store.read()["account"], ACCOUNT)
        encrypted = self.store.path.read_bytes()
        self.assertNotIn(b"ExampleSecret", encrypted)
        with self.assertRaises(UnicodeError):
            json.loads(encrypted)
        self.service.submit(self.quote(), False, True, True)
        self.store.save_account(None, "PL")
        self.assertIsNone(self.store.read()["account"])
        self.assertEqual(self.store.read()["orders"][0]["order_id"], 12345)


if __name__ == "__main__":
    unittest.main()
