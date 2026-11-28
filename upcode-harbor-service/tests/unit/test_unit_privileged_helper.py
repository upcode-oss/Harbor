"""Negative policy coverage for the root-owned privilege boundary."""

from __future__ import annotations

import io
import importlib.util
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[3]


def _load_script(name: str):
    path = ROOT / "deploy" / name
    module_name = name.replace("-", "_")
    spec = importlib.util.spec_from_loader(
        module_name,
        SourceFileLoader(module_name, str(path)),
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def helper():
    return _load_script("upcode-harbor-privileged")


@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        ("apt-get", ["install", "--only-upgrade", "-y", "--", "openssl"]),
        ("systemctl", ["restart", "nginx.service"]),
        ("nft", ["add", "table", "inet", "upcode_harbor_filter"]),
        ("fail2ban-client", ["set", "sshd", "unbanip", "192.0.2.10"]),
        ("useradd", ["-m", "-s", "/bin/bash", "alice"]),
    ],
)
def test_expected_host_operations_are_allowlisted(helper, command, arguments):
    helper._validate_exec(command, arguments)


@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        ("apt-get", ["install", "--only-upgrade", "-y", "--", "openssl", "curl"]),
        ("systemctl", ["daemon-reload"]),
        ("systemctl", ["start", "../../evil.service"]),
        ("systemctl", ["start", "upcode-harbor-update@unsigned.service"]),
        ("nft", ["flush", "ruleset"]),
        ("ip", ["netns", "exec", "unsafe", "sh"]),
        ("mount", ["/dev/sdb1", "/etc"]),
        ("userdel", ["-r", "root"]),
        ("groupdel", ["docker"]),
        ("certbot", ["renew", "--deploy-hook", "sh -c id"]),
        ("bash", ["-c", "id"]),
    ],
)
def test_unsafe_or_out_of_scope_operations_are_denied(helper, command, arguments):
    with pytest.raises((helper.PolicyError, ValueError)):
        helper._validate_exec(command, arguments)


def test_update_versions_reject_unit_and_path_injection(helper):
    for value in ("../release", "release@evil", "release/name", "", "a" * 65):
        assert not helper.VERSION_RE.fullmatch(value)


@pytest.mark.parametrize("arguments", [
    ["certonly", "--config", "/tmp/attacker.ini"],
    ["renew", "--config=/tmp/attacker.ini"],
    ["certonly", "--manual-auth-hook", "id"],
    ["renew", "--deploy-hook", "id"],
])
def test_certbot_configuration_cannot_bypass_the_hook_policy(helper, arguments):
    with pytest.raises(helper.PolicyError):
        helper._validate_exec("certbot", arguments)


def test_certbot_supports_the_managed_webroot_request(helper):
    helper._validate_exec("certbot", ["certonly", "--webroot", "--webroot-path", "/var/www/html", "-d", "example.com", "--email", "admin@example.com", "--agree-tos", "--non-interactive"])


@pytest.mark.parametrize("directive", [
    "script-security 2\nup /tmp/script", "plugin /tmp/module.so", "config /tmp/other.ovpn",
    "ca /etc/shadow", "auth-user-pass /etc/shadow", "log /etc/passwd", "setenv PATH /tmp",
    "<ca>\n</ca> # hidden close\nup /tmp/script\n</ca>",
])
def test_openvpn_rejects_executable_directives_and_external_files(helper, tmp_path, directive):
    profile = tmp_path / "client.ovpn"
    profile.write_text("client\ndev tun\n" + directive + "\n")
    profile.chmod(0o600)
    with patch.object(helper.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=helper.os.getuid())), pytest.raises((helper.PolicyError, ValueError)):
        helper._validated_openvpn_profile(str(profile))


def test_openvpn_preserves_safe_inline_client_profiles(helper, tmp_path):
    profile = tmp_path / "client.ovpn"
    profile.write_text("# client profile\nclient\ndev tun\nremote vpn.example.com 1194\n<ca>\ncertificate-data\n</ca>\n")
    profile.chmod(0o600)
    with patch.object(helper.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=helper.os.getuid())):
        sanitized = helper._validated_openvpn_profile(str(profile))
    assert b"remote vpn.example.com 1194" in sanitized
    assert b"<ca>\ncertificate-data\n</ca>" in sanitized
    assert b"# client profile" not in sanitized


def test_pam_broker_passes_password_only_via_stdin(helper, monkeypatch):
    password = b"correct horse battery staple\n"
    stdin = io.TextIOWrapper(io.BytesIO(password), encoding="utf-8")
    monkeypatch.setattr(helper.sys, "stdin", stdin)
    completed = SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    with (
        patch.object(helper, "_absolute_command", return_value="/usr/bin/pamtester"),
        patch.object(helper.subprocess, "run", return_value=completed) as run,
    ):
        assert helper.authenticate_pam_user("alice") == 0

    command = run.call_args.args[0]
    assert command == [
        "/usr/bin/pamtester",
        "upcode-harbor",
        "alice",
        "authenticate",
        "acct_mgmt",
    ]
    assert password.decode().strip() not in command
    assert run.call_args.kwargs["input"] == password
    assert run.call_args.kwargs["capture_output"] is True


@pytest.mark.parametrize("password", [b"", b"unterminated", b"two\nlines\n", b"nul\x00byte\n"])
def test_pam_broker_rejects_malformed_password_input(helper, monkeypatch, password):
    stdin = io.TextIOWrapper(io.BytesIO(password), encoding="utf-8")
    monkeypatch.setattr(helper.sys, "stdin", stdin)
    with pytest.raises(helper.PolicyError, match="invalid PAM password input"):
        helper.authenticate_pam_user("alice")


def _prepare_managed_nginx_site(helper, monkeypatch, tmp_path):
    available_dir = tmp_path / "sites-available"
    enabled_dir = tmp_path / "sites-enabled"
    available_dir.mkdir()
    enabled_dir.mkdir()
    monkeypatch.setattr(helper, "NGINX_SITES_AVAILABLE", available_dir)
    monkeypatch.setattr(helper, "NGINX_SITES_ENABLED", enabled_dir)
    monkeypatch.setattr(
        helper.pwd,
        "getpwnam",
        lambda _name: SimpleNamespace(pw_uid=helper.os.getuid()),
    )
    available = available_dir / "upcode_harbor_example_com"
    available.write_text("server { listen 80; }\n")
    (enabled_dir / available.name).symlink_to(available)
    staged = tmp_path / "staged.conf"
    staged.write_text("server { listen 8080; }\n")
    staged.chmod(0o600)
    return available, staged


def test_advanced_nginx_config_is_validated_and_reloaded(helper, monkeypatch, tmp_path):
    available, staged = _prepare_managed_nginx_site(helper, monkeypatch, tmp_path)
    completed = SimpleNamespace(returncode=0, stdout="", stderr="")

    with (
        patch.object(helper, "_absolute_command", side_effect=lambda name: f"/usr/sbin/{name}"),
        patch.object(helper.subprocess, "run", return_value=completed) as run,
    ):
        assert helper.replace_nginx_config("example.com", str(staged)) == 0

    assert available.read_text() == "server { listen 8080; }\n"
    assert run.call_args_list[0].args[0][-1] == "-t"
    assert run.call_args_list[1].args[0][-2:] == ["reload", "nginx.service"]


def test_invalid_advanced_nginx_config_restores_previous_file(helper, monkeypatch, tmp_path):
    available, staged = _prepare_managed_nginx_site(helper, monkeypatch, tmp_path)
    invalid = SimpleNamespace(returncode=1, stdout="", stderr="syntax error")

    with (
        patch.object(helper, "_absolute_command", return_value="/usr/sbin/nginx"),
        patch.object(helper.subprocess, "run", return_value=invalid),
        pytest.raises(helper.PolicyError, match="configuration test failed"),
    ):
        helper.replace_nginx_config("example.com", str(staged))

    assert available.read_text() == "server { listen 80; }\n"


def test_generated_schedules_pass_installed_cron_policy(helper, monkeypatch):
    from lib.crontab_manager import CrontabManager
    import lib.crontab_manager as cron_module

    monkeypatch.setattr(
        cron_module, "__file__",
        "/opt/upcode-harbor/releases/0.7.0/upcode-harbor-service/lib/crontab_manager.py",
    )
    manager = CrontabManager()
    data = (
        manager.get_backup_job_cron_entry(7, "0 2 * * *", "nightly")
        + manager.get_replication_job_cron_entry("rule-id", "30 2 * * *", "replica")
    ).encode()
    monkeypatch.setattr(helper, "_read_service_file", lambda *args: data)
    writes = []
    monkeypatch.setattr(helper, "_atomic_write", lambda *args: writes.append(args))

    assert helper.install_cron("/unused/staged.crontab") == 0
    assert writes == [(Path("/etc/cron.d/upcode-harbor"), data, 0o644)]
