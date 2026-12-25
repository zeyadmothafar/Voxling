"""Store Voxling API keys and connection tokens in macOS Keychain."""
from __future__ import annotations

from ..core.redact import remember_secret
from ..core.text import N_, join

_SERVICE = "Voxling"
_LEGACY_SERVICE = "Vayke"
_MAX_NAME = 200
_ACCESS_HINT = N_("Check that your Keychain is unlocked and Voxling has access.")


def _check_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("A secret needs a name.")
    if len(name) > _MAX_NAME or any(ord(char) < 32 for char in name):
        raise ValueError("That is not a usable secret name.")
    return name.strip()


def _security():
    try:
        import Security
    except Exception:
        pass
    else:
        return Security
    raise OSError("macOS Keychain access requires the Voxling macOS installation.")


def _query(security, name: str, service: str = _SERVICE) -> dict:
    return {
        security.kSecClass: security.kSecClassGenericPassword,
        security.kSecAttrService: service,
        security.kSecAttrAccount: name,
    }


class KeychainStore:
    """A SecretStore backed by generic passwords in the user's Keychain."""

    def get(self, name: str) -> str | None:
        name = _check_name(name)
        security = _security()
        try:
            query = _query(security, name)
            query[security.kSecReturnData] = True
            status, data = security.SecItemCopyMatching(query, None)
            if status == security.errSecItemNotFound:
                # Rename the item in Keychain without copying its secret or changing its access.
                # A concurrent write may already have supplied the current item.
                moved = security.SecItemUpdate(
                    _query(security, name, _LEGACY_SERVICE), {security.kSecAttrService: _SERVICE}
                )
                if moved in (security.errSecSuccess, security.errSecItemNotFound, security.errSecDuplicateItem):
                    status, data = security.SecItemCopyMatching(query, None)
                    if status == security.errSecItemNotFound:
                        return None
            if status == security.errSecSuccess:
                value = bytes(data).decode("utf-8")
                remember_secret(value)
                return value
        except Exception:
            # A bridge or decode error may contain the item contents.
            pass
        raise OSError(join(N_("Could not read the saved secret from macOS Keychain."), _ACCESS_HINT))

    def has(self, name: str) -> bool:
        """Something is saved under ``name``. The secret is not read, so macOS has nothing to ask the user about."""
        security = _security()
        try:
            status, _ = security.SecItemCopyMatching(_query(security, _check_name(name)), None)
        except Exception:
            status = None
        if status not in (security.errSecSuccess, security.errSecItemNotFound):
            raise OSError(join(N_("Could not read the saved secret from macOS Keychain."), _ACCESS_HINT))
        return status == security.errSecSuccess

    def set(self, name: str, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("A secret must be text.")
        if not value:
            self.delete(name)
            return
        name = _check_name(name)
        security = _security()
        remember_secret(value)
        try:
            from Foundation import NSData

            raw = value.encode("utf-8")
            attributes = {security.kSecValueData: NSData.dataWithBytes_length_(raw, len(raw))}
            query = _query(security, name)
            status, _ = security.SecItemAdd({**query, **attributes}, None)
            if status == security.errSecDuplicateItem:
                status = security.SecItemUpdate(query, attributes)
            if status == security.errSecSuccess:
                return
        except Exception:
            pass
        raise OSError(join(N_("Could not save the secret in macOS Keychain."), _ACCESS_HINT))

    def delete(self, name: str) -> None:
        name = _check_name(name)
        security = _security()
        try:
            # Remove the old service first. If that fails, keep the current item so a
            # later lookup cannot fall back to a surviving legacy value.
            for service in (_LEGACY_SERVICE, _SERVICE):
                status = security.SecItemDelete(_query(security, name, service))
                if status not in (security.errSecSuccess, security.errSecItemNotFound):
                    break
            else:
                return
        except Exception:
            pass
        raise OSError(join(N_("Could not remove the secret from macOS Keychain."), _ACCESS_HINT))
