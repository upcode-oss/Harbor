"""Signed-update selection, failure propagation, and archive safety tests."""

from __future__ import annotations

import importlib.util
from importlib.machinery import SourceFileLoader
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[3]


def _load_updater():
    path = ROOT / "deploy" / "upcode-harbor-updater"
    spec = importlib.util.spec_from_loader(
        "upcode_harbor_updater",
        SourceFileLoader("upcode_harbor_updater", str(path)),
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_archive_paths_and_links_fail_closed(tmp_path):
    updater = _load_updater()
    with pytest.raises(updater.UpdateError):
        updater._safe_destination(tmp_path, "../../etc/shadow")
    with pytest.raises(updater.UpdateError):
        updater._safe_destination(tmp_path, "/etc/shadow")

    archive_path = tmp_path / "release.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        link = tarfile.TarInfo("release/escape")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc"
        archive.addfile(link)
    destination = tmp_path / "destination"
    destination.mkdir()
    with pytest.raises(updater.UpdateError, match="links and special files"):
        updater._extract_release(archive_path, destination)


def test_incomplete_signed_release_is_rejected(tmp_path):
    updater = _load_updater()
    (tmp_path / "upcode-harbor").mkdir()
    (tmp_path / "upcode-harbor" / "package-lock.json").write_text("{}")
    with pytest.raises(updater.UpdateError, match="complete Upcode Harbor release"):
        updater._find_release_root(tmp_path)


def test_release_manifest_must_match_requested_version(tmp_path):
    updater = _load_updater()
    required = (
        tmp_path / "upcode-harbor/package-lock.json",
        tmp_path / "upcode-harbor-service/requirements.lock",
        tmp_path / "upcode-harbor-service/main.py",
        tmp_path / "upcode-harbor/public/novnc/vnc.html",
    )
    for path in required:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("content")
    (tmp_path / ".upcode-harbor-release.json").write_text(
        json.dumps({"format": 1, "version": "1.0.0"})
    )
    with pytest.raises(updater.UpdateError, match="does not match"):
        updater._find_release_root(tmp_path, "2.0.0")


def test_updated_release_is_readable_with_private_archive_and_build_modes(tmp_path):
    updater = _load_updater()
    release = tmp_path / "release"
    frontend = release / "upcode-harbor"
    frontend.mkdir(parents=True, mode=0o700)
    package = frontend / "package.json"
    package.write_text("{}")
    package.chmod(0o600)
    executable = frontend / "launcher"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o700)
    external = tmp_path / "outside-release"
    external.write_text("private")
    external.chmod(0o600)
    link = frontend / "external-link"
    link.symlink_to(external)

    with patch.object(updater.os, "chown") as chown:
        updater._secure_release_permissions(release)

    assert release.stat().st_mode & 0o7777 == 0o755
    assert frontend.stat().st_mode & 0o7777 == 0o755
    assert package.stat().st_mode & 0o7777 == 0o644
    assert executable.stat().st_mode & 0o7777 == 0o755
    assert external.stat().st_mode & 0o7777 == 0o600
    chown.assert_any_call(link, 0, 0, follow_symlinks=False)


class _Context:
    checkpoint = {"stage": "external-update-started"}

    def check_cancelled(self):
        return None

    def progress(self, *_args, **_kwargs):
        return None


def test_nonzero_external_updater_result_fails_the_job(tmp_path, monkeypatch):
    from handlers import job_tasks

    version = "2.0.0"
    (tmp_path / f"{version}.json").write_text(
        json.dumps({"status": "failed", "exit_code": 23, "error": "health check failed"})
    )
    monkeypatch.setenv("UPCODE_HARBOR_UPDATE_STATE_ROOT", str(tmp_path))
    with pytest.raises(RuntimeError, match="code 23.*health check failed"):
        job_tasks._system_update({"version": version}, _Context())


def test_failure_to_start_update_unit_fails_the_job(tmp_path, monkeypatch):
    from handlers import job_tasks

    monkeypatch.setenv("UPCODE_HARBOR_UPDATE_STATE_ROOT", str(tmp_path))
    context = _Context()
    context.checkpoint = {}
    result = SimpleNamespace(returncode=5, stdout="", stderr="unit refused")
    with patch.object(job_tasks, "run_privileged", return_value=result):
        with pytest.raises(RuntimeError, match="unit refused"):
            job_tasks._system_update({"version": "2.0.1"}, context)
