"""Explicit host-key trust shared by SSH backup and connection tests."""

from __future__ import annotations

import base64
import hashlib
import re
import socket

import paramiko

from lib.file_lock import InterProcessFileLock
from lib.secure_store import CONFIG_ROOT, secure_read_json, secure_write_json

TRUST_FILE = CONFIG_ROOT / "ssh-host-keys.json"
_trust_lock = InterProcessFileLock(CONFIG_ROOT / "ssh-host-keys.lock")


def host_key_name(host: str, port: int) -> str:
    if not host or len(host) > 253 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", host) or not 1 <= port <= 65535:
        raise ValueError("Invalid SSH host or port")
    return host if port == 22 else f"[{host}]:{port}"


def fingerprint(key) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def configure_host_key_verification(client) -> None:
    """Reject unknown/changed hosts before transmitting any credentials."""
    client.load_system_host_keys()
    trusted = secure_read_json(TRUST_FILE, missing={})
    if not isinstance(trusted, dict):
        raise ValueError("Invalid SSH host-key trust store")
    for name, values in trusted.items():
        for key_type, encoded in values.items():
            key = paramiko.PKey.from_type_string(key_type, base64.b64decode(encoded, validate=True))
            client.get_host_keys().add(name, key_type, key)
    client.set_missing_host_key_policy(paramiko.RejectPolicy())


def inspect_host_key(host: str, port: int = 22) -> dict:
    """Read an untrusted fingerprint without sending a login or accepting it."""
    host_key_name(host, port)
    connection = socket.create_connection((host, port), timeout=10)
    transport = paramiko.Transport(connection)
    try:
        transport.start_client(timeout=10)
        key = transport.get_remote_server_key()
        return {"host": host, "port": port, "key_type": key.get_name(), "public_key": key.get_base64(), "fingerprint": fingerprint(key)}
    finally:
        transport.close()
        connection.close()


def trust_host_key(host: str, port: int, key_type: str, public_key: str) -> dict:
    name = host_key_name(host, port)
    key = paramiko.PKey.from_type_string(key_type, base64.b64decode(public_key, validate=True))
    with _trust_lock:
        trusted = secure_read_json(TRUST_FILE, missing={})
        trusted[name] = {key.get_name(): key.get_base64()}
        secure_write_json(TRUST_FILE, trusted)
    return {"host": host, "port": port, "fingerprint": fingerprint(key)}
