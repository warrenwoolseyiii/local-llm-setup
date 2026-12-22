import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from ollama_gateway.config import GatewayState, Settings, load_settings

EXAMPLE = Path(__file__).resolve().parent.parent / "gateway.example.yaml"


def write(tmp_path, text):
    p = tmp_path / "gw.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_defaults():
    s = load_settings()
    assert s.server.host == "tailscale"
    assert s.server.port == 11434
    assert s.server.also_bind_loopback is False
    assert s.server.loopback_port == 11435
    assert s.server.bind_retry_s == 120
    assert s.upstream.base_url == "http://127.0.0.1:11434"
    assert s.upstream.connect_timeout_s == 5
    assert s.upstream.read_timeout_s == 600
    assert s.upstream.write_timeout_s == 30
    assert s.upstream.forward_auth is False
    assert s.security.allowlist == ["127.0.0.1/32", "::1/128"]
    assert s.security.admin_allowlist == []
    assert s.security.trusted_proxies == []
    assert s.security.api_keys == []
    assert s.security.unknown_routes.value == "proxy"
    assert s.busy.reject_status == 423
    assert s.busy.send_should_retry_false is True
    assert s.busy.sticky_hold_s == 30
    assert s.busy.inference_max_duration_s == 1800
    assert s.models.swap_policy.value == "allow"
    assert s.models.allowed == []
    assert s.status.poll_interval_s == 5
    assert s.status.poll_timeout_s == 1
    assert s.status.stale_after_s == 15
    assert s.status.cold_is_available is True
    assert s.status.available_states == [GatewayState.IDLE, GatewayState.COLD]
    assert s.clients == {}
    assert s.logging.level == "INFO"
    assert s.logging.format.value == "text"
    assert s.logging.file is None
    assert s.logging.access_log is True


def test_example_yaml_matches_defaults():
    s = load_settings(EXAMPLE)
    d = Settings()
    assert s.clients == {"100.101.102.103": "laptop-a"}
    for section in ("server", "upstream", "security", "busy", "models", "status", "logging"):
        assert getattr(s, section) == getattr(d, section), section


def test_yaml_loading(tmp_path):
    p = write(
        tmp_path,
        """
server: {host: 127.0.0.1, port: 9000}
security:
  allowlist: [100.64.0.0/10, 100.101.102.103]
busy: {reject_status: 409, sticky_hold_s: 0}
clients:
  100.101.102.103: laptop-a
""",
    )
    s = load_settings(p)
    assert s.server.host == "127.0.0.1"
    assert s.server.port == 9000
    assert s.security.allowlist == ["100.64.0.0/10", "100.101.102.103/32"]
    assert s.busy.sticky_hold_s == 0
    assert s.clients == {"100.101.102.103": "laptop-a"}
    assert s.upstream.read_timeout_s == 600  # untouched default


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_settings(tmp_path / "nope.yaml")


def test_unknown_key_rejected(tmp_path):
    p = write(tmp_path, "busy: {bogus: 1}\n")
    with pytest.raises(ValidationError):
        load_settings(p)


def test_env_overrides(tmp_path, monkeypatch):
    p = write(tmp_path, "busy: {reject_status: 423, sticky_hold_s: 10}\nserver: {port: 9000}\n")
    monkeypatch.setenv("OLLAMA_GW_BUSY__REJECT_STATUS", "418")
    monkeypatch.setenv("OLLAMA_GW_SERVER__PORT", "9100")
    monkeypatch.setenv("OLLAMA_GW_STATUS__COLD_IS_AVAILABLE", "false")
    monkeypatch.setenv("OLLAMA_GW_SECURITY__ALLOWLIST", "10.0.0.0/8, 192.168.1.5")
    s = load_settings(p)
    assert s.busy.reject_status == 418
    assert s.busy.sticky_hold_s == 10  # YAML value preserved (nested merge)
    assert s.server.port == 9100
    assert s.status.cold_is_available is False
    assert s.status.available_states == [GatewayState.IDLE]
    assert s.security.allowlist == ["10.0.0.0/8", "192.168.1.5/32"]


def test_env_without_yaml(monkeypatch):
    monkeypatch.setenv("OLLAMA_GW_BUSY__STICKY_HOLD_S", "0")
    assert load_settings().busy.sticky_hold_s == 0


def test_config_path_from_env(tmp_path, monkeypatch):
    p = write(tmp_path, "server: {port: 8123}\n")
    monkeypatch.setenv("OLLAMA_GW_CONFIG", str(p))
    assert load_settings().server.port == 8123


@pytest.mark.parametrize("bad", ["not-an-ip", "10.0.0.0/33", "300.1.1.1", "10.0.0.1/8", ""])
def test_invalid_allowlist_rejected(tmp_path, bad):
    p = write(tmp_path, f"security:\n  allowlist: ['{bad}']\n")
    with pytest.raises(ValidationError):
        load_settings(p)


def test_invalid_allowlist_via_env(monkeypatch):
    monkeypatch.setenv("OLLAMA_GW_SECURITY__ALLOWLIST", "127.0.0.1,garbage")
    with pytest.raises(ValidationError):
        load_settings()


def test_invalid_admin_allowlist_and_clients_rejected(tmp_path):
    with pytest.raises(ValidationError):
        load_settings(write(tmp_path, "security: {admin_allowlist: [nope]}\n"))
    with pytest.raises(ValidationError):
        load_settings(write(tmp_path, "clients: {notanip: x}\n"))


def test_invalid_host_rejected(tmp_path):
    with pytest.raises(ValidationError):
        load_settings(write(tmp_path, "server: {host: example.com}\n"))


@pytest.mark.parametrize("code", [409, 429, 503, 500])
def test_retryable_status_warns(code, monkeypatch, caplog):
    monkeypatch.setenv("OLLAMA_GW_BUSY__REJECT_STATUS", str(code))
    with caplog.at_level(logging.WARNING, logger="ollama_gateway.config"):
        s = load_settings()
    assert s.busy.reject_status == code
    assert any("reject_status" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


def test_default_status_does_not_warn(caplog):
    with caplog.at_level(logging.WARNING, logger="ollama_gateway.config"):
        load_settings()
    assert not caplog.records


def test_reject_status_must_be_error_code(monkeypatch):
    monkeypatch.setenv("OLLAMA_GW_BUSY__REJECT_STATUS", "200")
    with pytest.raises(ValidationError):
        load_settings()
