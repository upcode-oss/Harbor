"""Validate machine names and storage locations before any side effects."""

from __future__ import annotations

import os
import re
from pathlib import Path

VM_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"


def validate_vm_name(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(VM_NAME_PATTERN, name):
        raise ValueError("VM names must contain only letters, digits, dots, underscores or hyphens")
    return name


def validate_storage_path(storage_path: str | None) -> str | None:
    if not storage_path:
        return None
    path = Path(storage_path)
    roots = [Path(value).resolve() for value in os.getenv("UPCODE_HARBOR_VM_STORAGE_ROOTS", "/mnt:/media").split(":") if value]
    resolved = path.resolve()
    if not path.is_absolute() or path.is_symlink() or not path.is_dir() or not any(resolved == root or root in resolved.parents for root in roots):
        raise ValueError("VM storage must be an existing directory under a managed storage root")
    # Do not follow links in a service-controlled storage hierarchy.
    if any(parent.is_symlink() for parent in path.parents):
        raise ValueError("VM storage must not contain symbolic links")
    return str(resolved)


def contained_path(root: str, *parts: str) -> str:
    if Path(root).is_symlink() or any(parent.is_symlink() for parent in Path(root).parents):
        raise ValueError("Managed storage root contains a symbolic link")
    base = Path(root).resolve()
    candidate = Path(root).joinpath(*parts)
    resolved = candidate.resolve()
    if resolved == base or base not in resolved.parents or candidate.is_symlink():
        raise ValueError("Path must remain inside its managed directory")
    if any(parent.is_symlink() for parent in candidate.parents if parent != base and base in parent.parents):
        raise ValueError("Managed path contains a symbolic link")
    return str(resolved)


def validated_iso_path(iso_dir: str, name: str) -> str | None:
    if not name:
        return None
    if os.path.basename(name) != name or not name.lower().endswith(".iso"):
        raise ValueError("Select an ISO filename from managed ISO storage")
    path = contained_path(iso_dir, name)
    if not os.path.isfile(path):
        raise ValueError("ISO not found")
    return path
