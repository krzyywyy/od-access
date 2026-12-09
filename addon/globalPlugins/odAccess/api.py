"""Transport for the OVHcloud European v1 API."""

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = "https://api.eu.ovhcloud.com/1.0"
TOKEN_PAGE = "https://api.eu.ovhcloud.com/createToken/"
ORDER_PAGE = "https://console.eu.ovhcloud.com/#/billing/orders"
REQUIREMENTS_PAGE = "https://docs.ovhcloud.com/en/guides/web-cloud/domains/api-domain-order#configurations-management"
# Each rule corresponds to a route called by OD Access.
RIGHTS = (
    ("GET", "/me"),
    ("GET", "/me/contact/*"),
    ("GET", "/me/order"),
    ("GET", "/me/order/*"),
    ("GET", "/me/payment/method"),
    ("GET", "/me/payment/method/*"),
    ("GET", "/order/cart/*/domain"),
    ("GET", "/order/cart/*/item/*/requiredConfiguration"),
    ("GET", "/order/cart/*/checkout"),
    ("POST", "/order/cart/*/assign"),
    ("POST", "/order/cart/*/domain"),
    ("POST", "/order/cart/*/item/*/configuration"),
    ("POST", "/order/cart/*/checkout"),
)


def token_url():
    return TOKEN_PAGE + "?" + urlencode(RIGHTS)


@dataclass(frozen=True)
class Credentials:
    application_key: str
    application_secret: str
    consumer_key: str


class APIError(Exception):
    def __init__(self, status, code="", detail=""):
        super().__init__(f"OVHcloud HTTP {status}")
        self.status = status
        self.code = code
        self.detail = detail


class ConnectionError(Exception):
    pass


class ServiceError(Exception):
    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, credentials=None):
        self.credentials = credentials
        self._opener = build_opener(_NoRedirect())
        self._clock_lock = threading.Lock()
        self._clock_offset = None

    def get(self, path, *, query=None, public=False):
        return self._call("GET", path, query, None, public)

    def post(self, path, data=None, *, public=False):
        return self._call("POST", path, None, data, public)

    def unix_time(self):
        with self._clock_lock:
            if self._clock_offset is None:
                before = time.monotonic()
                remote = self.get("/auth/time", public=True)
                self._clock_offset = int(remote) - (before + time.monotonic()) / 2
            return int(self._clock_offset + time.monotonic())

    def _call(self, method, path, query, data, public):
        if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
            raise ValueError("Invalid API path")
        url = ROOT + path
        if query:
            url += "?" + urlencode(query)
        body = "" if data is None else json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        headers = {"Accept": "application/json", "User-Agent": "OD-Access/1.0.0"}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        if not public:
            if self.credentials is None:
                raise ServiceError("connect_first")
            keys = self.credentials
            timestamp = str(self.unix_time())
            signed = "+".join((keys.application_secret, keys.consumer_key, method, url, body, timestamp))
            headers.update({
                "X-Ovh-Application": keys.application_key,
                "X-Ovh-Consumer": keys.consumer_key,
                "X-Ovh-Timestamp": timestamp,
                "X-Ovh-Signature": "$1$" + hashlib.sha1(signed.encode("utf-8")).hexdigest(),
            })

        payload = body.encode("utf-8") if method == "POST" else None
        request = Request(url, data=payload, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=14) as response:
                raw = response.read()
                if not raw:
                    return None
                return json.loads(raw, parse_float=Decimal)
        except HTTPError as error:
            with error:
                raw = error.read(8192)
            try:
                response = json.loads(raw)
            except ValueError:
                response = {}
            if not isinstance(response, dict):
                response = {}
            detail = str(response.get("message", ""))[:480]
            if not public:
                for secret in (keys.application_key, keys.application_secret, keys.consumer_key):
                    if secret:
                        detail = detail.replace(secret, "[redacted]")
            # OVHcloud sometimes returns order links containing an order password.
            detail = re.sub(r"https?://\S+", "[URL]", detail).strip()
            code = str(response.get("errorCode") or response.get("class") or "")
            raise APIError(error.code, code, detail) from None
        except (URLError, OSError, HTTPException, ValueError):
            raise ConnectionError() from None


def _web_origin(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        origin = urlsplit(value)
        if not origin.hostname or origin.username is not None or origin.password is not None:
            return None
        if origin.scheme not in ("https", "http") or origin.port not in (None, 443):
            return None
    except ValueError:
        return None
    return origin


def terms_url(value):
    origin = _web_origin(value)
    return origin.geturl() if origin and origin.scheme == "https" else ovh_url(value)


def ovh_url(value):
    origin = _web_origin(value)
    if not origin:
        return ""
    hostname = origin.hostname
    domains = ("ovhcloud.com", "ovh.com", "ovh.net", "ovh.pl", "ovh.co.uk")
    if not any(hostname == domain or hostname.endswith("." + domain) for domain in domains):
        return ""
    return origin._replace(scheme="https").geturl()
