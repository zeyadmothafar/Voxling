from __future__ import annotations

import sys
import traceback
from types import SimpleNamespace

import pytest

from voxling.core import redact
from voxling.core.types import SecretStore
from voxling.mac.credentials import KeychainStore


class FakeSecurity:
    kSecClass = "class"
    kSecClassGenericPassword = "password"
    kSecAttrService = "service"
    kSecAttrAccount = "account"
    kSecReturnData = "return_data"
    kSecValueData = "data"
    errSecSuccess = 0
    errSecItemNotFound = -25300
    errSecDuplicateItem = -25299

    def __init__(self):
        self.items: dict[tuple[str, str], bytes] = {}

    def _key(self, query):
        assert query[self.kSecClass] == self.kSecClassGenericPassword
        return query[self.kSecAttrService], query[self.kSecAttrAccount]

    def SecItemCopyMatching(self, query, result):
        assert query[self.kSecReturnData] is True and result is None
        data = self.items.get(self._key(query))
        return (self.errSecItemNotFound if data is None else self.errSecSuccess), data

    def SecItemAdd(self, query, result):
        assert result is None
        key = self._key(query)
        if key in self.items:
            return self.errSecDuplicateItem, None
        self.items[key] = query[self.kSecValueData]
        return self.errSecSuccess, None

    def SecItemUpdate(self, query, attributes):
        key = self._key(query)
        assert self.kSecValueData not in query
        if key not in self.items:
            return self.errSecItemNotFound
        if self.kSecAttrService in attributes:
            new_key = attributes[self.kSecAttrService], key[1]
            if new_key in self.items:
                return self.errSecDuplicateItem
            self.items[new_key] = self.items.pop(key)
        else:
            self.items[key] = attributes[self.kSecValueData]
        return self.errSecSuccess

    def SecItemDelete(self, query):
        data = self.items.pop(self._key(query), None)
        return self.errSecItemNotFound if data is None else self.errSecSuccess


@pytest.fixture
def keychain(monkeypatch):
    fake = FakeSecurity()
    monkeypatch.setitem(sys.modules, "Security", fake)
    nsdata = SimpleNamespace(dataWithBytes_length_=lambda data, size: data[:size])
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(NSData=nsdata))
    monkeypatch.setattr(redact, "_secrets", set())
    monkeypatch.setattr(redact, "_ordered", ())
    return fake


def test_construction_is_lazy_and_missing_bridge_is_friendly(monkeypatch):
    monkeypatch.setitem(sys.modules, "Security", None)
    store = KeychainStore()
    assert isinstance(store, SecretStore)
    with pytest.raises(OSError, match="Voxling macOS installation"):
        store.get("openai")


def test_round_trip_update_and_empty_delete(keychain):
    store = KeychainStore()
    assert store.get("openai") is None
    first = "saved-key-\u00e9-\U0001f511"
    store.set(" openai ", first)
    assert keychain.items["Voxling", "openai"] == first.encode("utf-8")
    assert KeychainStore().get("openai") == first
    store.set("openai", "replacement-key")
    assert store.get("openai") == "replacement-key"
    store.set("openai", "")
    assert store.get("openai") is None
    store.delete("openai")


def test_typed_provider_keys_can_be_saved_and_removed_independently(keychain):
    store = KeychainStore()
    store.set("openai", "openai-test-key")
    store.set("gemini", "gemini-test-key")
    assert store.get("openai") == "openai-test-key"
    assert store.get("gemini") == "gemini-test-key"
    store.delete("openai")
    assert store.get("openai") is None
    assert store.get("gemini") == "gemini-test-key"


def test_get_and_set_register_values_for_redaction(keychain):
    keychain.items["Voxling", "openai"] = b"existing-key"
    store = KeychainStore()
    assert store.get("openai") == "existing-key"
    store.set("anthropic", "just-written-key")
    assert redact.scrub("existing-key and just-written-key") == "[redacted] and [redacted]"


def test_failed_update_keeps_previous_value_and_hides_native_error(keychain, monkeypatch, caplog):
    secret = "never-echo-this-key"

    def fail(*args):
        raise RuntimeError(secret)

    store = KeychainStore()
    store.set("openai", "previous-key")
    monkeypatch.setattr(keychain, "SecItemUpdate", fail)
    with pytest.raises(OSError, match="Could not save the secret in macOS Keychain") as error:
        store.set("openai", secret)
    assert secret not in "".join(traceback.format_exception(error.value))
    assert secret not in caplog.text
    assert store.get("openai") == "previous-key"


def test_status_errors_do_not_look_like_missing_items(keychain, monkeypatch):
    monkeypatch.setattr(keychain, "SecItemCopyMatching", lambda *_: (-25308, None))
    monkeypatch.setattr(keychain, "SecItemDelete", lambda *_: -25308)
    store = KeychainStore()
    with pytest.raises(OSError, match="Could not read the saved secret"):
        store.get("openai")
    with pytest.raises(OSError, match="Could not remove the secret"):
        store.delete("openai")


def test_rejects_invalid_input_before_accessing_keychain(monkeypatch):
    monkeypatch.setitem(sys.modules, "Security", None)
    store = KeychainStore()
    with pytest.raises(ValueError, match="secret name"):
        store.get("bad\nname")
    with pytest.raises(TypeError, match="must be text"):
        store.set("openai", b"bytes")


def test_legacy_keychain_item_is_renamed_with_its_account_and_redacted(keychain):
    legacy_key = "saved-pr\u00e9f\u00e9rences"
    keychain.items["Vayke", "guide-preferences"] = legacy_key.encode("utf-8")

    assert KeychainStore().get("guide-preferences") == legacy_key
    assert keychain.items == {("Voxling", "guide-preferences"): legacy_key.encode("utf-8")}
    assert redact.scrub(legacy_key) == "[redacted]"


def test_current_key_wins_and_removing_it_clears_both_services(keychain):
    keychain.items["Voxling", "openai"] = b"current-key"
    keychain.items["Vayke", "openai"] = b"stale-key"
    store = KeychainStore()

    assert store.get("openai") == "current-key"
    store.delete("openai")
    assert keychain.items == {}
    assert KeychainStore().get("openai") is None


def test_concurrent_current_key_wins_during_migration(keychain, monkeypatch):
    keychain.items["Vayke", "openai"] = b"old-key"
    update = keychain.SecItemUpdate

    def add_current_before_update(query, attributes):
        keychain.items["Voxling", "openai"] = b"current-key"
        return update(query, attributes)

    monkeypatch.setattr(keychain, "SecItemUpdate", add_current_before_update)
    assert KeychainStore().get("openai") == "current-key"


def test_denied_legacy_migration_preserves_item_and_reports_safe_error(keychain, monkeypatch):
    keychain.items["Vayke", "openai"] = b"legacy-key"
    monkeypatch.setattr(keychain, "SecItemUpdate", lambda *_: -25308)

    with pytest.raises(OSError, match="Could not read the saved secret") as error:
        KeychainStore().get("openai")
    assert "legacy-key" not in "".join(traceback.format_exception(error.value))
    assert keychain.items == {("Vayke", "openai"): b"legacy-key"}


def test_failed_legacy_delete_keeps_current_key_authoritative(keychain, monkeypatch):
    keychain.items["Vayke", "openai"] = b"stale-key"
    keychain.items["Voxling", "openai"] = b"current-key"
    delete = keychain.SecItemDelete

    def deny_legacy(query):
        if keychain._key(query)[0] == "Vayke":
            return -25308
        return delete(query)

    monkeypatch.setattr(keychain, "SecItemDelete", deny_legacy)
    store = KeychainStore()
    with pytest.raises(OSError, match="Could not remove the secret"):
        store.set("openai", "")
    assert KeychainStore().get("openai") == "current-key"


def test_a_look_whether_a_key_is_saved_reads_no_secret(keychain, monkeypatch):
    store = KeychainStore()
    asked = []

    def look(query, result):
        asked.append(dict(query))
        found = (query["service"], query["account"]) in keychain.items
        return (keychain.errSecSuccess if found else keychain.errSecItemNotFound), None

    store.set("voxling", "vox_pretend")
    monkeypatch.setattr(keychain, "SecItemCopyMatching", look)
    assert store.has("voxling") and not store.has("gemini")
    assert all(keychain.kSecReturnData not in query for query in asked) and asked[0]["service"] == "Voxling"
    monkeypatch.setattr(keychain, "SecItemCopyMatching", lambda query, result: (-25308, None))
    with pytest.raises(OSError):
        store.has("voxling")
