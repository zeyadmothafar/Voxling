"""Secret stores: the in-memory one everywhere, Credential Manager on Windows."""
from __future__ import annotations

import logging
import os
import sys
import uuid

import pytest

from voxling.core.types import SecretStore
from voxling.win.credentials import TARGET_PREFIX, CredentialStore, MemorySecretStore

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")


def _throwaway() -> str:
    return "pytest-%s-%d" % (uuid.uuid4().hex[:12], os.getpid())


# --------------------------------------------------------------------------- memory


def test_memory_store_round_trip() -> None:
    store = MemorySecretStore()
    assert isinstance(store, SecretStore)
    assert store.get("openai") is None
    store.set("openai", "sk-test-123")
    assert store.get("openai") == "sk-test-123"
    store.set("openai", "sk-test-456")
    assert store.get("openai") == "sk-test-456"
    store.delete("openai")
    assert store.get("openai") is None
    store.delete("openai")  # quiet when missing


def test_memory_store_empty_value_removes_and_repr_hides() -> None:
    store = MemorySecretStore({"a": "secret-value"})
    assert "secret-value" not in repr(store)
    store.set("a", "")
    assert store.get("a") is None


@pytest.mark.parametrize("bad", ["", "   ", "line\nbreak", "x" * 500])
def test_names_are_checked(bad: str) -> None:
    store = MemorySecretStore()
    with pytest.raises(ValueError):
        store.set(bad, "v")
    with pytest.raises(ValueError):
        store.get(bad)


def test_credential_store_is_importable_everywhere() -> None:
    store = CredentialStore()
    assert isinstance(store, SecretStore)
    assert TARGET_PREFIX == "Voxling:"
    if sys.platform != "win32":
        with pytest.raises(RuntimeError):
            store.get("anything")


# --------------------------------------------------------------------------- Credential Manager


@pytest.fixture()
def cred() -> tuple[CredentialStore, str]:
    store = CredentialStore()
    name = _throwaway()
    try:
        yield store, name
    finally:
        store.delete(name)
        assert store.get(name) is None


@windows_only
def test_credential_manager_round_trip(cred: tuple[CredentialStore, str]) -> None:
    store, name = cred
    assert store.get(name) is None
    store.set(name, "sk-ant-test-value")
    assert store.get(name) == "sk-ant-test-value"
    # A second store object sees it: it lives in Windows, not in this object.
    assert CredentialStore().get(name) == "sk-ant-test-value"
    store.set(name, "replaced")
    assert store.get(name) == "replaced"
    store.delete(name)
    assert store.get(name) is None
    store.delete(name)  # quiet when missing


@windows_only
def test_credential_manager_keeps_unicode_exactly(cred: tuple[CredentialStore, str]) -> None:
    store, name = cred
    value = "kéy مفتاح \U0001f511 with spaces\tand tabs"
    store.set(name, value)
    assert store.get(name) == value


@windows_only
def test_credential_manager_empty_value_removes(cred: tuple[CredentialStore, str]) -> None:
    store, name = cred
    store.set(name, "something")
    store.set(name, "")
    assert store.get(name) is None


@windows_only
def test_credential_manager_refuses_oversize_without_echoing(cred: tuple[CredentialStore, str]) -> None:
    store, name = cred
    value = "Z9" * 1000  # 4000 bytes of UTF-16: over the 2560-byte limit
    with pytest.raises(ValueError) as info:
        store.set(name, value)
    assert "Z9Z9" not in str(info.value)
    assert store.get(name) is None


@windows_only
def test_credential_manager_target_name_and_no_logging(
    cred: tuple[CredentialStore, str], caplog: pytest.LogCaptureFixture
) -> None:
    store, name = cred
    secret = "never-log-me-%s" % uuid.uuid4().hex
    with caplog.at_level(logging.DEBUG):
        store.set(name, secret)
        assert store.get(name) == secret
        # A store with another prefix does not see it: the target really is "Voxling:<name>".
        assert CredentialStore(prefix="VoxlingTestOther:").get(name) is None
        store.delete(name)
    assert secret not in caplog.text
    assert secret not in repr(store)
