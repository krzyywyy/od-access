"""Local settings and the order journal, protected with Windows DPAPI."""

import ctypes
import hashlib
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from .api import ServiceError


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(raw, encrypt):
    crypto = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.POINTER(_Blob)
    args = (pointer, ctypes.c_void_p, pointer, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, pointer)
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel.LocalFree.restype = ctypes.c_void_p
    change = crypto.CryptProtectData if encrypt else crypto.CryptUnprotectData
    change.argtypes = args
    change.restype = wintypes.BOOL
    buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
    incoming = _Blob(len(buffer), buffer)
    result = _Blob()
    if not change(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


class Store:
    def __init__(self, config_dir):
        self.path = Path(config_dir) / "od-access" / "data.bin"
        self._lock = threading.RLock()

    @contextmanager
    def _writing(self):
        # A reloaded plug-in or a second NVDA process must see the pending entry
        # saved by the first process before it starts a checkout.
        config_id = hashlib.sha256(str(self.path.resolve()).casefold().encode("utf-8")).hexdigest()
        name = "Global\\ODAccess-" + config_id
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        with self._lock:
            mutex = kernel.CreateMutexW(None, False, name)
            if not mutex:
                raise ServiceError("storage")
            try:
                if kernel.WaitForSingleObject(mutex, 2000) not in (0, 0x80):
                    raise ServiceError("storage")
                try:
                    yield
                finally:
                    kernel.ReleaseMutex(mutex)
            finally:
                kernel.CloseHandle(mutex)

    def _read(self):
        try:
            encrypted = self.path.read_bytes()
        except FileNotFoundError:
            return {"account": None, "region": "PL", "orders": []}
        except OSError:
            raise ServiceError("storage") from None
        try:
            data = json.loads(_dpapi(encrypted, False))
            if not isinstance(data, dict) or not isinstance(data.get("orders"), list):
                raise ValueError("Invalid local data")
            return data
        except (OSError, ValueError):
            raise ServiceError("storage") from None

    def read(self):
        with self._lock:
            return self._read()

    def _write(self, data):
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            encrypted = _dpapi(raw, True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix="data-", delete=False) as file:
                temporary = file.name
                file.write(encrypted)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        except (OSError, ValueError):
            raise ServiceError("storage") from None
        finally:
            if temporary and os.path.exists(temporary):
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def save_account(self, account, region):
        with self._writing():
            data = self._read()
            data["account"] = account
            data["region"] = region
            self._write(data)

    def start_order(self, entry):
        with self._writing():
            data = self._read()
            for existing in data["orders"]:
                if existing["account"] == entry["account"] and existing["domain"] == entry["domain"]:
                    if existing["status"] not in ("cancelled", "delivered"):
                        raise ServiceError("existing_order")
            data["orders"].insert(0, entry)
            self._write(data)

    def update_order(self, cart_id, **changes):
        with self._writing():
            data = self._read()
            for order in data["orders"]:
                if order["cart_id"] == cart_id:
                    order.update(changes)
                    self._write(data)
                    return order
            raise ServiceError("missing_order")

    def remove_unconfirmed_order(self, cart_id):
        with self._writing():
            data = self._read()
            data["orders"] = [
                order for order in data["orders"]
                if order["cart_id"] != cart_id or order["order_id"] is not None
            ]
            self._write(data)
