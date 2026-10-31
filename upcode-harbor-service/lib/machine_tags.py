"""Persistent display tags shared by all machine backends."""

from __future__ import annotations

import json
from typing import Literal

from pydantic import ValidationError

from lib.file_lock import InterProcessFileLock
from lib.models import Container, MachineTag, MachineTagsUpdate
from lib.secure_store import (
    CONFIG_ROOT, SecureStoreError, secure_read_json, secure_write_json,
)

TAG_FILE = CONFIG_ROOT / "machine-tags.json"
_tag_lock = InterProcessFileLock(CONFIG_ROOT / "machine-tags.lock")


def machine_tag_key(kind: Literal["container", "vm"], name: str, backend: str = "") -> str:
    """Use stable names, never inventory IDs which change between polls."""
    return json.dumps([kind, backend.lower(), name], ensure_ascii=False)


def container_tag_key(container: Container) -> str:
    """Docker and its Compose alias refer to the same native container."""
    backend = container.type.lower()
    if backend == "docker-compose":
        backend = "docker"
    return machine_tag_key("container", container.runtime_name or container.name, backend)


def read_machine_tags() -> dict[str, list[MachineTag]]:
    data = secure_read_json(TAG_FILE, missing={})
    try:
        if not isinstance(data, dict):
            raise ValueError("Expected a tag mapping")
        return {key: MachineTagsUpdate(tags=tags).tags for key, tags in data.items()}
    except (ValidationError, ValueError, TypeError) as error:
        raise SecureStoreError("Invalid machine tag store") from error


def save_machine_tags(key: str, tags: list[MachineTag]) -> list[MachineTag]:
    """Atomically replace one machine's tags without losing concurrent edits."""
    tags = MachineTagsUpdate(tags=tags).tags
    with _tag_lock:
        stored = read_machine_tags()
        if tags:
            stored[key] = tags
        else:
            stored.pop(key, None)
        secure_write_json(TAG_FILE, {
            resource: [tag.model_dump() for tag in values]
            for resource, values in stored.items()
        })
    return tags


def remove_machine_tags(key: str) -> None:
    with _tag_lock:
        if key in read_machine_tags():
            save_machine_tags(key, [])
