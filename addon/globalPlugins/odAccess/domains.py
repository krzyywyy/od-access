"""Domain lookup, cart review, and order recovery."""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import quote

from ._vendor import idna
from .api import APIError, Client, ConnectionError, Credentials, ServiceError, ovh_url, terms_url


REGIONS = ("PL", "CZ", "DE", "ES", "EU", "FI", "FR", "GB", "IE", "IT", "LT", "MA", "NL", "PT", "SN", "TN")
DEFAULT_EXTENSIONS = "pl, com, eu"
OPTIONAL_SETTINGS = {"OWNER_CONTACT", "ADMIN_ACCOUNT", "TECH_ACCOUNT", "DNS"}
YEAR = re.compile(r"P([1-9][0-9]*)Y\Z")
CONTACT = re.compile(r"(?:/(?:me|domain)/contact/)?([1-9][0-9]*)\Z")


def _ascii(name):
    try:
        return idna.encode(name.strip(), uts46=True, std3_rules=True).decode("ascii").removesuffix(".")
    except (UnicodeError, idna.IDNAError):
        raise ServiceError("invalid_name") from None


def display_name(name):
    try:
        unicode_name = idna.decode(name)
    except (UnicodeError, idna.IDNAError):
        return name
    return unicode_name


def names_for(query, extensions):
    name = _ascii(query)
    if "." in name:
        return [name]
    parts = (_ascii(suffix.strip().lstrip(".")) for suffix in re.split(r"[\s,;]+", extensions.strip()) if suffix)
    names = list(dict.fromkeys(_ascii(f"{name}.{part}") for part in parts))
    if not names:
        raise ServiceError("need_extensions")
    return names


def utc_date(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Offer:
    domain: str
    status: str
    registration: str = ""
    renewal: str = ""
    durations: tuple = ()
    mode: str = ""
    issue: Exception | None = None


@dataclass(frozen=True)
class Requirement:
    label: str
    kind: str
    required: bool


@dataclass(frozen=True)
class Draft:
    cart_id: str
    item_id: int
    offer: Offer
    duration: str
    requirements: tuple

    @property
    def path(self):
        return "/order/cart/" + quote(self.cart_id, safe="")


@dataclass(frozen=True)
class Contract:
    name: str
    url: str
    content: str


@dataclass(frozen=True)
class Review:
    draft: Draft
    holder: str
    total: Decimal
    currency: str
    total_text: str
    contracts: tuple
    default_payment: tuple = ()
    items: str = ""


def years(duration):
    return int(YEAR.fullmatch(duration)[1])


def connect(credentials, expected_region):
    if not all(credentials.__dict__.values()):
        raise ServiceError("need_keys")
    if any(not value.isascii() or not value.isalnum() for value in credentials.__dict__.values()):
        raise ServiceError("invalid_keys")
    data = Client(credentials).get("/me")
    if not data.get("nichandle"):
        raise ServiceError("unexpected_reply")
    region = data.get("ovhSubsidiary") or expected_region
    if region not in REGIONS:
        raise ServiceError("unsupported_region", region)
    name = data.get("organisation") or " ".join(
        str(data.get(field) or "").strip() for field in ("firstname", "name")
    ).strip()
    return {
        "id": data["nichandle"],
        "name": name or data["nichandle"],
        "region": region,
        "credentials": credentials.__dict__,
    }


def _price_text(price):
    if not isinstance(price, dict) or price.get("value") is None:
        return ""
    return price.get("text") or f"{price['value']} {price.get('currencyCode', '')}".strip()


def _offer_from(domain, offers):
    if not isinstance(offers, list):
        raise ServiceError("unexpected_reply")
    for offer in offers:
        if offer.get("action") != "create" or offer.get("orderable") is not True:
            continue
        allowed = {duration for duration in offer.get("duration") or () if YEAR.fullmatch(duration)}
        if not allowed:
            continue
        prices = {item["label"]: _price_text(item.get("price")) for item in offer.get("prices") or ()}
        mode = offer.get("pricingMode") or ""
        status = "premium" if "premium" in mode.lower() else "available"
        return Offer(
            domain, status, prices.get("TOTAL") or prices.get("PRICE", ""),
            prices.get("RENEW", ""), tuple(sorted(allowed, key=years)), mode,
        )
    return Offer(domain, "unavailable")


def _numbered_path(path, value):
    if type(value) is not int or value < 1:
        raise ServiceError("unexpected_reply")
    return path + "/" + str(value)


class Domains:
    def __init__(self, account, region, store, client=None):
        self.account = account
        self.region = account["region"] if account else region
        self.store = store
        credentials = Credentials(**account["credentials"]) if account else None
        self.client = client if client is not None else Client(credentials)

    def _cart(self, assigned=False):
        data = {"ovhSubsidiary": self.region, "expire": utc_date(self.client.unix_time() + (3600 if assigned else 900))}
        cart = self.client.post("/order/cart", data, public=True)
        if not isinstance(cart, dict) or not re.fullmatch(r"[a-zA-Z0-9-]+", cart.get("cartId") or ""):
            raise ServiceError("unexpected_reply")
        cart_id = cart["cartId"]
        path = "/order/cart/" + quote(cart_id, safe="")
        if assigned:
            self.client.post(path + "/assign")
        return cart_id, path

    def search(self, domains):
        if not self.account:
            return self._catalogue(domains)
        _, path = self._cart()
        results = []
        for domain in domains:
            try:
                offer = self._lookup(path, domain)
            except APIError as error:
                if error.status in (401, 403, 429):
                    raise
                offer = Offer(domain, "lookup_failed", issue=error)
            except ConnectionError as error:
                if len(domains) == 1:
                    raise
                offer = Offer(domain, "lookup_failed", issue=error)
            results.append(offer)
        return results

    def _lookup(self, path, domain):
        return _offer_from(domain, self.client.get(path + "/domain", query={"domain": domain}))

    def _catalogue(self, domains):
        suffixes = list(dict.fromkeys(domain.split(".", 1)[1] for domain in domains))
        data = self.client.get("/order/catalog/formatted/domain", query={
            "ovhSubsidiary": self.region, "planCodes": ",".join(suffixes), "count": len(suffixes),
        }, public=True)
        by_extension = {
            entry["extension"].lstrip("."): entry.get("prices", {})
            for entry in data.get("extensions", []) if entry.get("extension")
        }
        results = []
        for domain in domains:
            suffix = domain.split(".", 1)[1]
            prices = by_extension.get(suffix)
            if prices is None:
                results.append(Offer(domain, "catalogue_missing"))
                continue
            results.append(Offer(
                domain, "catalogue",
                prices.get("creation", {}).get("formattedVat", ""),
                prices.get("renewal", {}).get("formattedVat", ""),
            ))
        return results

    def suggestions(self, domain):
        data = self.client.get("/order/catalog/formatted/domain/alternativeNames", query={
            "ovhSubsidiary": self.region, "label": domain,
        }, public=True)
        results = []
        for candidate in data.get("suggestions", []):
            try:
                name = _ascii(candidate.get("name", ""))
            except ServiceError:
                continue
            if "." in name and name != domain:
                results.append(Offer(name, "suggestion", candidate.get("price", {}).get("formattedVat", "")))
        return results

    def prepare(self, offer, duration):
        if not self.account:
            raise ServiceError("connect_first")
        cart_id, path = self._cart(assigned=True)
        current = self._lookup(path, offer.domain)
        if duration not in current.durations or current.mode != offer.mode:
            raise ServiceError("offer_changed")
        data = {"domain": current.domain, "duration": duration, "quantity": 1}
        if current.mode:
            data["pricingMode"] = current.mode
        item = self.client.post(path + "/domain", data)
        item_id = item.get("itemId")
        item_path = _numbered_path(path + "/item", item_id)
        configured_name = (item.get("settings") or {}).get("domain")
        if configured_name and _ascii(configured_name) != current.domain:
            raise ServiceError("unexpected_reply")
        fields = self.client.get(item_path + "/requiredConfiguration")
        requirements = tuple(
            Requirement(
                field["label"], (field.get("type") or "string").lower(),
                bool(field.get("required", True)) and field["label"] not in OPTIONAL_SETTINGS,
            )
            for field in fields
        )
        return Draft(cart_id, item_id, current, duration, requirements)

    def review(self, draft, values):
        holder = self.account["name"]
        configuration = _numbered_path(draft.path + "/item", draft.item_id) + "/configuration"
        prepared = []
        for requirement in draft.requirements:
            value = values.get(requirement.label, "").strip()
            if not value:
                if requirement.required:
                    raise ServiceError("required_field", requirement.label)
                continue
            if requirement.label == "OWNER_CONTACT":
                match = CONTACT.fullmatch(value)
                if not match:
                    raise ServiceError("invalid_contact")
                value = "/me/contact/" + match[1]
                contact = self.client.get(value)
                name = " ".join(filter(None, (contact.get("firstName"), contact.get("lastName"))))
                holder = contact.get("organisationName") or (name.strip() or match[1])
            if requirement.kind == "json":
                try:
                    value = json.dumps(json.loads(value), allow_nan=False, ensure_ascii=False, separators=(",", ":"))
                except ValueError:
                    raise ServiceError("invalid_json", requirement.label) from None
            prepared.append({"label": requirement.label, "value": value})
        for setting in prepared:
            self.client.post(configuration, setting)
        return self._quote(draft, holder, check_payment=True)

    def _quote(self, draft, holder, check_payment=False):
        data = self.client.get(draft.path + "/checkout")
        price = (data.get("prices") or {}).get("withTax") or {}
        currency = price.get("currencyCode")
        total_text = _price_text(price)
        if not total_text or not currency:
            raise ServiceError("unexpected_reply")
        total = Decimal(str(price["value"]))
        if not total.is_finite() or total < 0:
            raise ServiceError("unexpected_reply")
        contracts = tuple(
            Contract(c.get("name") or "", terms_url(c.get("url")), c.get("content") or "")
            for c in data.get("contracts") or ()
        )
        default = self._default_payment() if check_payment else ()
        items = json.dumps(data.get("details") or [], sort_keys=True, default=str)
        return Review(draft, holder, total, currency, total_text, contracts, default, items)

    def _default_payment(self):
        try:
            path = "/me/payment/method"
            numbers = self.client.get(path, query={"default": "true", "status": "VALID"})
            if not numbers:
                return ()
            method = self.client.get(_numbered_path(path, numbers[0]))
        except (APIError, ConnectionError, ServiceError):
            return ()
        if method.get("default") and method.get("status") == "VALID":
            label = method.get("label") or method.get("description") or method.get("paymentType")
            if label:
                return numbers[0], label
        return ()

    def submit(self, review, auto_pay, waiver, accepted):
        if not waiver or not accepted:
            raise ServiceError("need_consent")
        fresh = self._quote(review.draft, review.holder, check_payment=auto_pay)
        if (fresh.total, fresh.currency, fresh.contracts, fresh.items) != (
            review.total, review.currency, review.contracts, review.items,
        ):
            raise ServiceError("quote_changed")
        if auto_pay and (not review.default_payment or fresh.default_payment != review.default_payment):
            raise ServiceError("payment_changed")

        draft = review.draft
        entry = {
            "cart_id": draft.cart_id, "account": self.account["id"], "domain": draft.offer.domain,
            "timestamp": self.client.unix_time(), "order_id": None, "url": "", "status": "pending",
            "amount": str(review.total), "currency": review.currency, "amount_text": review.total_text,
            "auto_pay": auto_pay,
        }
        self.store.start_order(entry)
        # A failed response can follow a successful checkout. Search the order journal before any retry.
        try:
            result = self.client.post(draft.path + "/checkout", {
                "autoPayWithPreferredPaymentMethod": auto_pay,
                "waiveRetractationPeriod": waiver,
            })
            order_id = (result or {}).get("orderId")
            if type(order_id) is not int or order_id < 1:
                raise ServiceError("unexpected_reply")
            return self.store.update_order(
                draft.cart_id, order_id=order_id, status="submitted", url=ovh_url(result.get("url")),
            )
        except (APIError, ConnectionError, ServiceError) as error:
            raise ServiceError("checkout_uncertain", getattr(error, "detail", "")) from None

    def refresh_order(self, entry):
        order_id = entry["order_id"] or self._find_pending(entry)
        path = _numbered_path("/me/order", order_id)
        status = self.client.get(path + "/status")
        record = self.client.get(path) if not entry["url"] else {}
        return self.store.update_order(
            entry["cart_id"], order_id=order_id, status=status or "unknown",
            url=entry["url"] or ovh_url(record.get("url")),
        )

    def _find_pending(self, entry):
        now = self.client.unix_time()
        earlier = entry["timestamp"] - 30
        candidates = self.client.get("/me/order", query={
            "date.from": utc_date(earlier), "date.to": utc_date(min(now + 60, entry["timestamp"] + 900)),
        })
        matches = []
        for order_id in candidates:
            path = _numbered_path("/me/order", order_id)
            order = self.client.get(path)
            total = order.get("priceWithTax") or {}
            if str(total.get("currencyCode")) != entry["currency"] or total.get("value") is None:
                continue
            if Decimal(str(total["value"])) != Decimal(entry["amount"]):
                continue
            for detail_id in self.client.get(path + "/details"):
                item = self.client.get(_numbered_path(path + "/details", detail_id))
                domain = (item.get("domain") or "").lower().rstrip(".")
                if domain in (entry["domain"], display_name(entry["domain"]).casefold()):
                    matches.append(order_id)
                    break
        if len(matches) != 1:
            raise ServiceError("no_match")
        return matches[0]
