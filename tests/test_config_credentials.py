"""Tests for credential helpers: key-format validation and keyring availability guards."""

import delegata.config as config_mod
import pytest


class _FakeKeyring:
    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, name):
        return self.store.get((service, name))

    def set_password(self, service, name, value):
        self.store[(service, name)] = value

    def delete_password(self, service, name):
        del self.store[(service, name)]


@pytest.fixture
def fake_keyring(monkeypatch):
    fake = _FakeKeyring()
    monkeypatch.setattr(config_mod, "_keyring", fake)
    monkeypatch.setattr(config_mod, "_keyring_available", True)
    return fake


def test_validate_key_format():
    assert config_mod.validate_key_format("OPENAI_API_KEY", "sk-abc") is True
    assert config_mod.validate_key_format("OPENAI_API_KEY", "nope") is False
    # Known key without a prefix rule, and unknown key: no validation possible.
    assert config_mod.validate_key_format("AWS_REGION", "us-west-2") is None
    assert config_mod.validate_key_format("NOT_A_KNOWN_KEY", "x") is None


def test_keyring_round_trip(fake_keyring):
    ok, err = config_mod.set_credential("OPENAI_API_KEY", "sk-test", use_keyring=True)
    assert (ok, err) == (True, None)
    assert config_mod.get_credential("OPENAI_API_KEY", required=False) == "sk-test"
    assert config_mod.get_credential_info("OPENAI_API_KEY").source == "keyring"
    assert config_mod.delete_credential("OPENAI_API_KEY")["keyring"] is True
    assert config_mod.get_credential("OPENAI_API_KEY", required=False) is None


def test_keyring_flagged_available_without_module_is_treated_as_unavailable(
    monkeypatch,
):
    monkeypatch.setattr(config_mod, "_keyring", None)
    monkeypatch.setattr(config_mod, "_keyring_available", True)
    ok, err = config_mod.set_credential("OPENAI_API_KEY", "sk-test", use_keyring=True)
    assert ok is False and err is not None and "not available" in err
    assert config_mod.get_credential("OPENAI_API_KEY", required=False) is None
    assert config_mod.delete_credential("OPENAI_API_KEY")["keyring"] is False
