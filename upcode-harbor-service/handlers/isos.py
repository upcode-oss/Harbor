"""
ISO file management utilities.
"""

import os
import urllib.parse
import tempfile
import threading
from lib.public_download import download_public_url
from lib.vm_paths import contained_path
from datetime import datetime
from typing import List
from lib.models import ISOInfo
from lib.logger import log_iso


ISO_DIR = os.getenv("UPCODE_HARBOR_ISO_DIR", "/var/lib/libvirt/isos")
_download_slots = threading.BoundedSemaphore(2)


def _safe_iso_path(name: str, iso_dir: str) -> str:
    """Return a validated path that is guaranteed to be inside iso_dir."""
    if os.path.basename(name) != name or "\\" in name or name in {"", ".", ".."}:
        raise ValueError("Invalid ISO name")
    return contained_path(iso_dir, name)


def get_iso_dir() -> str:
    """Return the installer-managed ISO directory without mutating the host."""

    return ISO_DIR


def _get_writable_iso_dir() -> str:
    iso_dir = get_iso_dir()
    if not os.path.isdir(iso_dir) or not os.access(iso_dir, os.W_OK):
        raise RuntimeError(
            "ISO storage is unavailable; install the virtualization profile"
        )
    return iso_dir


def guess_iso_info(filename: str) -> tuple[str, str, str]:
    """Guess ISO information from filename."""
    lower = filename.lower()
    typ = "Windows" if "win" in lower or "windows" in lower else "Linux"
    arch = "arm64" if "arm64" in lower or "aarch64" in lower else "x86_64"
    version = filename.rsplit(".", 1)[0]
    return typ, version, arch


def get_iso_files() -> List[ISOInfo]:
    """Get list of available ISO files."""
    files: List[ISOInfo] = []
    iso_dir = get_iso_dir()
    
    if not os.path.isdir(iso_dir):
        return files
    
    for idx, name in enumerate(sorted(os.listdir(iso_dir)), start=1):
        if not name.lower().endswith(".iso"):
            continue
        
        path = os.path.join(iso_dir, name)
        try:
            stat = os.stat(path)
        except FileNotFoundError:
            continue
        
        size = round(stat.st_size / (1024 ** 3), 1)
        created = datetime.fromtimestamp(stat.st_mtime).date().isoformat()
        typ, version, arch = guess_iso_info(name)
        
        files.append(
            ISOInfo(
                id=idx,
                name=name,
                size=size,
                type=typ,
                version=version,
                architecture=arch,
                created=created,
                used=False,
                path=path,
            )
        )
    
    return files


def download_iso(url: str, name: str = None) -> ISOInfo:
    """Download an ISO file from a URL."""
    if not url:
        raise Exception("url required")
    
    parsed = urllib.parse.urlparse(url)
    
    filename = name or os.path.basename(parsed.path) or "download.iso"
    if not filename.lower().endswith(".iso"):
        filename += ".iso"
    
    iso_dir = _get_writable_iso_dir()
    dest = _safe_iso_path(filename, iso_dir)
    
    if not _download_slots.acquire(blocking=False):
        raise ValueError("Too many simultaneous downloads; try again shortly")
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".download-", dir=iso_dir)
        with os.fdopen(descriptor, "wb") as out:
            download_public_url(url, out)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, dest)
    except Exception as e:
        log_iso(f"Failed to download ISO [{filename}]: {e}", error=True)
        raise Exception(str(e))
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)
        _download_slots.release()
    
    stat = os.stat(dest)
    os.chmod(dest, 0o640)
    typ, version, arch = guess_iso_info(filename)
    log_iso(f"Downloaded ISO [{filename}] ({round(stat.st_size / (1024**3), 1)} GB)")
    
    return ISOInfo(
        id=0,
        name=filename,
        size=round(stat.st_size / (1024 ** 3), 1),
        type=typ,
        version=version,
        architecture=arch,
        created=datetime.fromtimestamp(stat.st_mtime).date().isoformat(),
        used=False,
        path=dest,
    )


def save_uploaded_iso(file_content: bytes, filename: str) -> ISOInfo:
    """Save uploaded ISO file content."""
    if not filename.lower().endswith(".iso"):
        raise Exception("invalid iso file")
    
    iso_dir = _get_writable_iso_dir()
    dest = _safe_iso_path(filename, iso_dir)
    
    with open(dest, "wb") as f:
        f.write(file_content)
    os.chmod(dest, 0o640)
    
    stat = os.stat(dest)
    typ, version, arch = guess_iso_info(filename)
    log_iso(f"Uploaded ISO [{filename}] ({round(stat.st_size / (1024**3), 1)} GB)")
    
    return ISOInfo(
        id=0,
        name=filename,
        size=round(stat.st_size / (1024 ** 3), 1),
        type=typ,
        version=version,
        architecture=arch,
        created=datetime.fromtimestamp(stat.st_mtime).date().isoformat(),
        used=False,
        path=dest,
    )


def delete_iso(name: str) -> None:
    """Delete an ISO file."""
    iso_dir = _get_writable_iso_dir()
    path = _safe_iso_path(name, iso_dir)
    
    if not os.path.isfile(path):
        raise Exception("iso not found")
    
    os.remove(path)
    log_iso(f"Deleted ISO [{name}]")


def get_iso_path(name: str) -> str:
    """Get the full path to an ISO file."""
    iso_dir = get_iso_dir()
    path = _safe_iso_path(name, iso_dir)
    
    if not os.path.isfile(path):
        raise Exception("iso not found")
    
    return path
