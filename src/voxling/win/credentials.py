"""Where API keys live: Windows Credential Manager.

``CredentialStore`` implements ``voxling.core.types.SecretStore`` with generic
credentials named ``Voxling:<name>``, kept for the current user on this PC (they
show up in Control Panel > Credential Manager > Windows Credentials, where the
user can inspect or remove them). ``MemorySecretStore`` is the same interface
on a dict, for tests and for importing on other systems.

Values are never logged and never appear in an error message.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading

log = logging.getLogger("voxling.credentials")

__all__ = ["CredentialStore", "MemorySecretStore", "TARGET_PREFIX"]

TARGET_PREFIX = "Voxling:"
# The app was called Vayke up to 0.4.0, and Amrak before that (newest first); keys saved then are found
# and moved on first use (and removed with the new entry, so a deleted key cannot come back from an old one).
LEGACY_PREFIXES: tuple[str, ...] = ("Vayke:", "Amrak:")

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2  # this user, this PC; not roamed to other machines
_ERROR_NOT_FOUND = 1168
_MAX_BLOB_BYTES = 5 * 512  # CRED_MAX_CREDENTIAL_BLOB_SIZE
_MAX_NAME = 200


def _check_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("A secret needs a name.")
    if len(name) > _MAX_NAME or any(ord(ch) < 32 for ch in name):
        raise ValueError("That is not a usable secret name.")
    return name.strip()


class MemorySecretStore:
    """A ``SecretStore`` that forgets everything when the process ends."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, str] = dict(initial or {})

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._items.get(_check_name(name))

    def set(self, name: str, value: str) -> None:
        name = _check_name(name)
        if not isinstance(value, str):
            raise TypeError("A secret must be text.")
        with self._lock:
            if value:
                self._items[name] = value
            else:
                self._items.pop(name, None)  # an empty secret is no secret

    def delete(self, name: str) -> None:
        with self._lock:
            self._items.pop(_check_name(name), None)

    def __repr__(self) -> str:  # never show what is stored
        return "<MemorySecretStore>"


class _Api:
    """advapi32's credential functions, with their types set."""

    def __init__(self) -> None:
        from ctypes import wintypes as wt

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wt.DWORD),
                ("Type", wt.DWORD),
                ("TargetName", wt.LPWSTR),
                ("Comment", wt.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wt.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wt.DWORD),
                ("AttributeCount", wt.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wt.LPWSTR),
                ("UserName", wt.LPWSTR),
            ]

        self.CREDENTIALW = CREDENTIALW
        self.PCREDENTIALW = ctypes.POINTER(CREDENTIALW)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self.CredWriteW = advapi32.CredWriteW
        self.CredWriteW.restype = wt.BOOL
        self.CredWriteW.argtypes = [self.PCREDENTIALW, wt.DWORD]
        self.CredReadW = advapi32.CredReadW
        self.CredReadW.restype = wt.BOOL
        self.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(self.PCREDENTIALW)]
        self.CredDeleteW = advapi32.CredDeleteW
        self.CredDeleteW.restype = wt.BOOL
        self.CredDeleteW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD]
        self.CredEnumerateW = advapi32.CredEnumerateW
        self.CredEnumerateW.restype = wt.BOOL
        self.CredEnumerateW.argtypes = [wt.LPCWSTR, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                        ctypes.POINTER(ctypes.POINTER(self.PCREDENTIALW))]
        self.CredFree = advapi32.CredFree
        self.CredFree.restype = None
        self.CredFree.argtypes = [ctypes.c_void_p]


_api: _Api | None = None
_api_lock = threading.Lock()


def _advapi() -> _Api:
    global _api
    if sys.platform != "win32":
        raise RuntimeError("Windows Credential Manager is only available on Windows.")
    with _api_lock:
        if _api is None:
            _api = _Api()
        return _api


class CredentialStore:
    """A ``SecretStore`` on Windows Credential Manager (generic credentials, ``Voxling:<name>``)."""

    def __init__(self, prefix: str = TARGET_PREFIX) -> None:
        self._prefix = prefix

    def _target(self, name: str) -> str:
        return self._prefix + _check_name(name)

    def get(self, name: str) -> str | None:
        """The stored value, or ``None`` when there is none.

        A key saved under the app's old name is moved to the new name the
        first time it is read (the old entry is removed once the copy is saved)."""
        value = self._read(self._target(name))
        if value is None and self._prefix == TARGET_PREFIX:
            for old in LEGACY_PREFIXES:
                value = self._read(old + _check_name(name))
                if value is not None:
                    try:
                        self.set(name, value)
                    except (OSError, ValueError):
                        log.warning("could not copy a saved key to the new app name")
                        break
                    try:
                        self._delete_target(old + _check_name(name))
                        log.info("moved a saved key from the old app name")
                    except OSError:
                        log.warning("copied a saved key to the new app name, but could not remove the old entry")
                    break
        return value

    def _read(self, target: str) -> str | None:
        api = _advapi()
        found = api.PCREDENTIALW()
        if not api.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
            code = ctypes.get_last_error()
            if code != _ERROR_NOT_FOUND:
                log.warning("could not read a credential (Windows error %d)", code)
            return None
        try:
            cred = found.contents
            size = int(cred.CredentialBlobSize)
            if size <= 0 or not cred.CredentialBlob:
                return ""
            raw = ctypes.string_at(cred.CredentialBlob, size)
        finally:
            api.CredFree(found)
        try:
            return raw.decode("utf-16-le")
        except UnicodeDecodeError:
            return raw.decode("utf-16-le", errors="replace")  # written by something else

    def set(self, name: str, value: str) -> None:
        """Store ``value``. An empty value removes the entry. Raises ``OSError`` if Windows refuses."""
        if not isinstance(value, str):
            raise TypeError("A secret must be text.")
        if not value:
            self.delete(name)
            return
        api = _advapi()
        target = self._target(name)
        blob = value.encode("utf-16-le")
        if len(blob) > _MAX_BLOB_BYTES:
            raise ValueError("That secret is too long for Windows Credential Manager (1280 characters at most).")
        buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = api.CREDENTIALW()
        cred.Type = _CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = "Voxling"
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "voxling"
        try:
            if not api.CredWriteW(ctypes.byref(cred), 0):
                code = ctypes.get_last_error()
                raise OSError(code, "Windows Credential Manager would not store the secret (error %d)." % code)
        finally:
            ctypes.memset(buffer, 0, len(blob))  # do not leave a copy lying in this buffer

    def delete(self, name: str) -> None:
        """Remove the entry, and any copy under the app's old name (else ``get`` would
        bring the deleted key back from it). Quiet when there is none."""
        self._delete_target(self._target(name))
        if self._prefix == TARGET_PREFIX:
            for old in LEGACY_PREFIXES:
                self._delete_target(old + _check_name(name))

    def _delete_target(self, target: str) -> None:
        api = _advapi()
        if not api.CredDeleteW(target, _CRED_TYPE_GENERIC, 0):
            code = ctypes.get_last_error()
            if code != _ERROR_NOT_FOUND:
                raise OSError(code, "Windows Credential Manager would not remove the secret (error %d)." % code)

    def targets(self) -> list[str]:
        """Every generic credential under this prefix, and the app's old prefixes (names only)."""
        from ctypes import wintypes as wt

        api = _advapi()
        prefixes = (self._prefix, *(LEGACY_PREFIXES if self._prefix == TARGET_PREFIX else ()))
        found: list[str] = []
        for prefix in prefixes:
            count = wt.DWORD(0)
            creds = ctypes.POINTER(api.PCREDENTIALW)()
            if not api.CredEnumerateW(prefix + "*", 0, ctypes.byref(count), ctypes.byref(creds)):
                continue  # ERROR_NOT_FOUND: none under this prefix
            try:
                for i in range(int(count.value)):
                    cred = creds[i].contents
                    if cred.Type == _CRED_TYPE_GENERIC and cred.TargetName and cred.TargetName.startswith(prefix):
                        found.append(str(cred.TargetName))
            finally:
                api.CredFree(creds)
        return found

    def delete_all(self) -> int:
        """Remove every key Voxling saved (uninstalling without keeping data). Returns how many."""
        removed = 0
        for target in self.targets():
            self._delete_target(target)
            removed += 1
        return removed

    def __repr__(self) -> str:
        return "<CredentialStore %s*>" % self._prefix
