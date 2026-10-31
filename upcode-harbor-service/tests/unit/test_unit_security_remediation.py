"""Regression coverage for the independently reproduced security findings."""

import asyncio
import io
import socket
import tarfile
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import paramiko
import pytest

from lib.archive_security import safe_extract_tar
from lib import ws_tickets, public_download, ssh_trust
from lib.file_lock import InterProcessFileLock
from lib.vm_paths import validate_vm_name, validated_iso_path, validate_storage_path, contained_path


async def request(app, method, path, **kwargs):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.parametrize("method,path", [("GET", "/containers"), ("POST", "/settings/api-tokens")])
async def test_upgrade_header_never_skips_http_auth(app, method, path):
    response = await request(app, method, path, headers={"Upgrade": "websocket"}, json={})
    assert response.status_code == 401


@pytest.mark.parametrize("host", ["testserver/settings/customization?", "testserver#fragment", "user@testserver", "testserver\\evil"])
async def test_invalid_host_cannot_change_policy_target(app, host):
    response = await request(app, "GET", "/containers", headers={"Host": host})
    assert response.status_code == 400


async def test_foreign_ip_origin_is_not_trusted(app):
    response = await request(app, "OPTIONS", "/containers", headers={"Origin": "https://203.0.113.25", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in response.headers


def test_tickets_are_bound_to_purpose_resource_and_session():
    token = ws_tickets.create_ticket("alice", purpose="container", resource="web")
    assert ws_tickets.consume_ticket(token, purpose="vnc", resource="web") is None
    token = ws_tickets.create_ticket("alice", purpose="container", resource="web")
    assert ws_tickets.consume_ticket(token, purpose="container", resource="db") is None
    token = ws_tickets.create_ticket("alice", session_token="revoked")
    with patch("lib.ws_tickets.verify_session_token", return_value=None):
        assert ws_tickets.consume_ticket(token) is None
    token = ws_tickets.create_ticket("alice", purpose="vnc", resource="vm")
    assert ws_tickets.consume_ticket(token, purpose="vnc", resource="vm") == "alice"
    assert ws_tickets.consume_ticket(token, purpose="vnc", resource="vm") is None


async def test_container_ticket_does_not_grant_missing_user_permissions():
    from api.containers import container_terminal
    token = ws_tickets.create_ticket("alice", purpose="container", resource="web")
    websocket = SimpleNamespace(query_params={"token": token}, headers={}, accept=AsyncMock(), close=AsyncMock())
    with patch("lib.permissions.get_user_groups", return_value=set()), patch("api.containers.find_container_type") as lookup:
        await container_terminal(websocket, "web")
    lookup.assert_not_called()
    websocket.close.assert_awaited_once_with(code=4401)


async def test_vnc_requires_a_vm_specific_ticket():
    from api.vms import vm_console
    token = ws_tickets.create_ticket("alice", purpose="vnc", resource="other")
    websocket = SimpleNamespace(query_params={"token": token}, close=AsyncMock())
    with patch("api.vms.get_vnc_info") as display:
        await vm_console(websocket, "vm")
    display.assert_not_called()
    websocket.close.assert_awaited_once_with(code=4403)


async def test_vnc_rejects_remote_targets_before_connecting():
    from lib.vnc_proxy import relay_vnc
    websocket = SimpleNamespace(close=AsyncMock())
    with patch("lib.vnc_proxy.asyncio.open_connection", new_callable=AsyncMock) as connect:
        await relay_vnc(websocket, "203.0.113.20", 5900)
    connect.assert_not_called()
    websocket.close.assert_awaited_once_with(code=1011)


def archive(entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as output:
        for name, kind, content in entries:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            if kind in {tarfile.SYMTYPE, tarfile.LNKTYPE}:
                entry.linkname = content
                output.addfile(entry)
            elif kind == tarfile.REGTYPE:
                entry.size = len(content)
                output.addfile(entry, io.BytesIO(content))
            else:
                output.addfile(entry)
    stream.seek(0)
    return tarfile.open(fileobj=stream, mode="r")


@pytest.mark.parametrize("entries", [
    [("../escaped", tarfile.REGTYPE, b"x")],
    [("/absolute", tarfile.REGTYPE, b"x")],
    [("link", tarfile.SYMTYPE, "/tmp"), ("link/file", tarfile.REGTYPE, b"x")],
    [("link", tarfile.LNKTYPE, "../file")],
    [("device", tarfile.CHRTYPE, b"")],
    [("fifo", tarfile.FIFOTYPE, b"")],
    [("file", tarfile.REGTYPE, b"a"), ("file", tarfile.REGTYPE, b"b")],
    [("file", tarfile.REGTYPE, b"a"), ("file/child", tarfile.REGTYPE, b"b")],
])
def test_archive_rejects_unsafe_members_before_writing(tmp_path, entries):
    destination = tmp_path / "extract"
    with archive(entries) as uploaded, pytest.raises(ValueError):
        safe_extract_tar(uploaded, str(destination))
    assert list(destination.iterdir()) == []
    assert not (tmp_path / "escaped").exists()


def test_archive_limits_and_existing_links(tmp_path):
    destination = tmp_path / "extract"
    with archive([("file", tarfile.REGTYPE, b"large")]) as uploaded, pytest.raises(ValueError):
        safe_extract_tar(uploaded, str(destination), max_bytes=2)
    outside = tmp_path / "outside"
    outside.mkdir()
    (destination / "link").symlink_to(outside, target_is_directory=True)
    with archive([("link/file", tarfile.REGTYPE, b"x")]) as uploaded, pytest.raises(ValueError):
        safe_extract_tar(uploaded, str(destination))
    assert not (outside / "file").exists()


def test_archive_member_limit_also_counts_root_directory_entries(tmp_path):
    with archive([(".", tarfile.DIRTYPE, b"")] * 3) as uploaded, pytest.raises(ValueError):
        safe_extract_tar(uploaded, str(tmp_path), max_members=2)


def test_archive_preserves_valid_nested_files(tmp_path):
    with archive([("dir", tarfile.DIRTYPE, b""), ("dir/file", tarfile.REGTYPE, b"data")]) as uploaded:
        safe_extract_tar(uploaded, str(tmp_path))
    assert (tmp_path / "dir/file").read_bytes() == b"data"


@pytest.mark.parametrize("name", ["../bad", "/tmp/escape", "a/b", "-option", "", ".", ".."])
def test_vm_names_are_validated_before_external_commands(name):
    from handlers.vms import create_vm
    with patch("handlers.vms.subprocess.run") as command, pytest.raises(ValueError):
        create_vm(name, 1, 512, "", [], "/var/lib/libvirt/isos")
    command.assert_not_called()


def test_iso_and_storage_paths_cannot_escape_managed_roots(tmp_path, monkeypatch):
    root = tmp_path / "managed"
    root.mkdir()
    outside = tmp_path / "outside.iso"
    outside.write_text("data")
    (root / "link.iso").symlink_to(outside)
    for name in [str(outside), "../outside.iso", "link.iso"]:
        with pytest.raises(ValueError):
            validated_iso_path(str(root), name)
    monkeypatch.setenv("UPCODE_HARBOR_VM_STORAGE_ROOTS", str(root))
    with pytest.raises(ValueError):
        validate_storage_path(str(tmp_path))
    assert validate_storage_path(str(root)) == str(root)


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1", "fe80::1", "224.0.0.1"])
def test_public_download_blocks_all_non_public_resolved_addresses(address):
    with patch("lib.public_download.socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 80))]), pytest.raises(ValueError):
        public_download.public_destination("http://download.example/file.iso")


def test_download_pins_dns_and_validates_redirect_targets():
    response = MagicMock(status=302)
    response.getheader.side_effect = lambda name: "http://internal.example/file" if name == "Location" else None
    connection = MagicMock()
    connection.getresponse.return_value = response
    dns = [[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 80))], [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]]
    with patch("lib.public_download.socket.getaddrinfo", side_effect=dns), patch("lib.public_download.socket.create_connection") as connect, patch("lib.public_download.http.client.HTTPConnection", return_value=connection), pytest.raises(ValueError):
        public_download.download_public_url("http://public.example/file", io.BytesIO())
    connect.assert_called_once_with(("1.1.1.1", 80), timeout=30)


async def test_public_svg_is_served_with_script_and_origin_isolation(app, tmp_path):
    path = tmp_path / "logo.svg"
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
    with patch("api.customization._find_file", return_value=str(path)):
        response = await request(app, "GET", "/settings/customization/logo/file")
    assert response.status_code == 200
    assert "sandbox" in response.headers["content-security-policy"]
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_build_does_not_log_bearer_tokens_or_cookies(app, api_key_headers, capsys):
    with patch("api.containers.shutil.which", return_value=None):
        response = await request(app, "POST", "/containers/build?image=audit", headers={**api_key_headers, "Cookie": "auth=AUDIT-COOKIE"})
    assert response.status_code == 404
    printed = capsys.readouterr().out
    assert "test-api-key" not in printed
    assert "AUDIT-COOKIE" not in printed


def test_all_openapi_operations_have_explicit_authorization(app):
    from lib.permissions import has_route_policy
    for path, methods in app.openapi()["paths"].items():
        for method in methods:
            if method.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                assert has_route_policy(method, path), (method, path)


def test_unknown_ssh_hosts_are_rejected_and_explicit_trust_persists(tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_trust, "TRUST_FILE", tmp_path / "hosts.json")
    monkeypatch.setattr(ssh_trust, "_trust_lock", InterProcessFileLock(tmp_path / "hosts.lock"))
    client = paramiko.SSHClient()
    with patch.object(client, "load_system_host_keys"):
        ssh_trust.configure_host_key_verification(client)
    assert isinstance(client._policy, paramiko.RejectPolicy)
    key = paramiko.RSAKey.generate(2048)
    with patch.object(client, "_log"), pytest.raises(paramiko.SSHException):
        client._policy.missing_host_key(client, "backup", key)
    ssh_trust.trust_host_key("backup", 2222, key.get_name(), key.get_base64())
    with patch.object(client, "load_system_host_keys"):
        ssh_trust.configure_host_key_verification(client)
    assert client.get_host_keys().check("[backup]:2222", key)
    assert not client.get_host_keys().check("backup", key)
