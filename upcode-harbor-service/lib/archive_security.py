"""Bounded extraction of untrusted archives, independent of Python defaults."""

from __future__ import annotations

import os
import shutil
import tarfile
from pathlib import Path, PurePosixPath


def safe_extract_tar(archive: tarfile.TarFile, destination: str, *, max_bytes: int = 512 * 1024**3, max_members: int = 100_000) -> None:
    root = Path(destination).absolute()
    if root.is_symlink() or any(parent.is_symlink() for parent in root.parents):
        raise ValueError("Archive destination must not be a symbolic link")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root = root.resolve()
    entries = []
    seen: dict[Path, bool] = {}
    total = 0
    for count, member in enumerate(archive, start=1):
        if count > max_members:
            raise ValueError("Archive contains too many entries")
        name = PurePosixPath(member.name)
        if name.is_absolute() or ".." in name.parts or "\\" in member.name:
            raise ValueError("Archive path escapes its destination")
        if not member.isdir() and not member.isfile():
            raise ValueError("Archive links and special files are not allowed")
        target = root.joinpath(*name.parts)
        if target == root and member.isdir():
            continue
        if target == root or target in seen:
            raise ValueError("Duplicate or invalid archive path")
        for component in (target, *target.parents):
            if component == root:
                break
            if component.is_symlink():
                raise ValueError("Archive path contains a symbolic link")
        if target.exists() and (not member.isdir() or not target.is_dir()):
            raise ValueError("Archive would overwrite an existing file")
        if member.size < 0:
            raise ValueError("Invalid archive entry size")
        total += member.size
        if total > max_bytes:
            raise ValueError("Archive exceeds its extracted size limit")
        seen[target] = member.isdir()
        entries.append((member, target))
    for target in seen:
        if any(parent in seen and not seen[parent] for parent in target.parents):
            raise ValueError("Archive file used as a directory")
    for member, target in entries:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if member.isdir():
            target.mkdir(exist_ok=True, mode=0o700)
            os.chmod(target, (member.mode & 0o755) | 0o700)
            continue
        source = archive.extractfile(member)
        if source is None:
            raise ValueError("Unreadable archive entry")
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with source, os.fdopen(descriptor, "wb") as output:
            shutil.copyfileobj(source, output, length=1024 * 1024)
        # Preserve executability for Docker build scripts, never special bits.
        os.chmod(target, (member.mode & 0o755) | 0o600)
