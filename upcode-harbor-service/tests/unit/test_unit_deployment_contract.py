"""Static regression tests for the supported installation contract."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_release_version_is_consistent_across_all_shipped_surfaces():
    version = (ROOT / "VERSION.md").read_text().strip()
    package = json.loads((ROOT / "upcode-harbor/package.json").read_text())
    package_lock = json.loads((ROOT / "upcode-harbor/package-lock.json").read_text())
    api = (ROOT / "upcode-harbor-service/main.py").read_text()
    cli = (ROOT / "upcode-harbor-cli/cli/main.py").read_text()
    sidebar = (ROOT / "upcode-harbor/components/sidebar.tsx").read_text()

    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
    assert package["version"] == version
    assert package_lock["version"] == version
    assert package_lock["packages"][""]["version"] == version
    assert f'version="{version}"' in api
    assert f'VERSION = "{version}"' in cli
    assert f">v{version}<" in sidebar
    assert (ROOT / f"releases/{version}.md").is_file()
    assert f"## [{version}]" in (ROOT / "CHANGELOG.md").read_text()
    assert f"Release v{version}" in (ROOT / "RELEASE.md").read_text()


def test_release_uses_upcode_harbor_as_its_only_product_name():
    package = json.loads((ROOT / "upcode-harbor/package.json").read_text())
    package_lock = json.loads((ROOT / "upcode-harbor/package-lock.json").read_text())
    api = (ROOT / "upcode-harbor-service/main.py").read_text()
    cli = (ROOT / "upcode-harbor-cli/cli/main.py").read_text()
    installer = (ROOT / "install.sh").read_text()
    layout = (ROOT / "upcode-harbor/app/layout.tsx").read_text()

    assert package["name"] == "upcode-harbor"
    assert package_lock["name"] == "upcode-harbor"
    assert package_lock["packages"][""]["name"] == "upcode-harbor"
    assert 'title="Upcode Harbor API"' in api
    assert 'version=f"Upcode Harbor {VERSION}"' in cli
    assert "Open Upcode Harbor: https://%s/" in installer
    assert 'title: "Upcode Harbor"' in layout
    assert (ROOT / "upcode-harbor").is_dir()
    assert (ROOT / "upcode-harbor-service").is_dir()
    assert (ROOT / "upcode-harbor-cli/upcode-harbor").is_file()
    assert (ROOT / "deploy/systemd/upcode-harbor.target").is_file()
    assert (ROOT / "deploy/upcode-harbor-updater").is_file()

    shipped_paths = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
    ).split(b"\0")
    forbidden_names = (
        b"Upserv" + b"X",
        b"UpServ" + b"X",
        b"up" + b"servx",
        b"UPS" + b"ERVX",
    )
    offenders = []
    for raw_path in shipped_paths:
        if not raw_path:
            continue
        path = ROOT / raw_path.decode()
        if not path.is_file():
            continue
        content = path.read_bytes()
        if any(name in content for name in forbidden_names):
            offenders.append(str(path.relative_to(ROOT)))

    assert not offenders, f"legacy product name remains in: {offenders}"


def test_installer_is_profile_based_and_does_not_patch_distribution_pam_or_pull_git():
    installer = (ROOT / "install.sh").read_text()
    assert "pam_lastlog" not in installer
    assert "git pull" not in installer
    assert "--profile containers" in installer
    assert "--with-postgresql" in installer
    assert "npm ci" in installer
    assert "requirements.lock" in installer
    assert "libpam-modules libpam-modules-bin libpam-runtime pamtester" in installer
    assert "NODESOURCE_KEY_SHA256" in installer
    assert "K3S_INSTALL_SHA256" in installer
    assert "DOCKER_GPG_SHA256" in installer


def test_linux_login_uses_a_dedicated_managed_pam_service():
    installer = (ROOT / "install.sh").read_text()
    auth = (ROOT / "upcode-harbor-service/api/auth.py").read_text()
    pam_client = (ROOT / "upcode-harbor-service/lib/pam_auth.py").read_text()
    privileged = (ROOT / "deploy/upcode-harbor-privileged").read_text()
    updater = (ROOT / "deploy/upcode-harbor-updater").read_text()
    pam_policy = (ROOT / "deploy/pam/upcode-harbor").read_text()

    assert (
        'install -o root -g root -m 0644 '
        '"$RELEASE_DIR/deploy/pam/upcode-harbor" /etc/pam.d/upcode-harbor'
    ) in installer
    assert "/etc/pam.d/upcode-harbor" in updater
    assert "from lib.pam_auth import PAM_SERVICE" in auth
    assert 'PAM_SERVICE = "upcode-harbor"' in pam_client
    assert "service=PAM_SERVICE" in auth
    assert 'run_privileged(\n                "pam-authenticate"' in pam_client
    assert '"authenticate",\n                "acct_mgmt",' in privileged
    assert "input=password_input" in privileged
    assert "@include common-auth" in pam_policy
    assert "@include common-account" in pam_policy


def test_installer_defaults_to_keyless_installation():
    installer = (ROOT / "install.sh").read_text()
    assert "UPDATES_ENABLED=0" in installer
    assert "UPDATE_PUBLIC_KEY=$2; UPDATES_ENABLED=1" in installer
    assert 'verify_optional_sha256 "${NODESOURCE_KEY_SHA256:-}"' in installer
    assert 'verify_optional_sha256 "${DOCKER_GPG_SHA256:-}"' in installer
    assert 'verify_optional_sha256 "${K3S_INSTALL_SHA256:-}"' in installer
    assert "if [[ -n ${KUBECTL_VERSION:-} ]]" in installer
    assert 'command -v kubectl' in installer


def test_installer_has_space_toggle_checklist_and_always_installs_ssh():
    installer = (ROOT / "install.sh").read_text()
    smoke = (ROOT / "deploy/upcode-harbor-post-install-smoke").read_text()

    assert "INSTALL_SELECTION_MADE=0" in installer
    assert "if [[ $INSTALL_SELECTION_MADE == 0 ]]; then\n  select_optional_components" in installer
    assert "apt-get install -y whiptail" in installer
    assert "--separate-output" in installer
    assert "--checklist" in installer
    assert "Arrow keys: Navigate | Space: Toggle | Tab: Select button" in installer
    assert "OpenSSH is always installed and cannot be deselected" in installer
    assert "docker 'Docker Container Runtime' OFF" in installer
    assert "k3s 'K3s Kubernetes' OFF" in installer
    assert "lxc 'LXC/LXD Systemcontainer' OFF" in installer
    assert "zfs 'ZFS Storage' OFF" in installer
    assert "--with-lxc|--with-lxd) WITH_LXD=1" in installer
    assert "Select components with --profile or --with-* options" in installer
    assert "openssh-client openssh-server" in installer
    assert "systemctl enable --now ssh.service" in installer
    assert "upcode-harbor-zfs.sources" in installer
    assert "Components: contrib" in installer
    assert "Docker service is active" in smoke
    assert "LXC client is installed" in smoke
    assert "K3s service is active" in smoke
    assert "ZFS CLI is installed" in smoke


def test_iso_listing_does_not_try_to_create_a_privileged_host_directory():
    handler = (ROOT / "upcode-harbor-service/handlers/isos.py").read_text()
    assert 'ISO_DIR = os.getenv("UPCODE_HARBOR_ISO_DIR", "/var/lib/libvirt/isos")' in handler
    assert "os.makedirs(iso_dir" not in handler
    assert "if not os.path.isdir(iso_dir):\n        return files" in handler


def test_installer_can_import_encryption_module_when_initializing_secrets():
    installer = (ROOT / "install.sh").read_text()
    assert 'PYTHONPATH="$RELEASE_DIR/upcode-harbor-service"' in installer
    assert "from lib.encryption import EncryptionManager" in installer
    assert "from lib.session_tokens import _get_secret" in installer
    assert "from lib.cluster_security import ensure_node_tls" in installer
    assert "EncryptionManager.ensure_key_exists(); _get_secret(); ensure_node_tls()" in installer


def test_installer_can_safely_resume_after_release_creation():
    installer = (ROOT / "install.sh").read_text()
    assert "--resume) RESUME_INSTALLATION=1" in installer
    assert "load_recorded_profile" in installer
    assert "stat -c '%U:%a'" in installer
    assert '[[ -L $APP_ROOT/current ]]' in installer
    assert 'RELEASE_DIR=$(readlink -f "$APP_ROOT/current")' in installer
    assert '[[ ${RELEASE_DIR%/*} == "$APP_ROOT/releases"' in installer
    assert "TOTAL_STEPS=8" in installer
    assert "run_step 'Repair release ownership and read permissions'" in installer
    assert "run_step 'Configure mutable state and update trust'" in installer
    assert "run_step 'Configure the local HTTPS reverse proxy'" in installer
    assert "run_step 'Generate application, session, and cluster keys'" in installer
    assert "Installation resumed successfully" in installer


def test_installer_can_recoverably_reinstall_a_broken_installation():
    installer = (ROOT / "install.sh").read_text()
    assert "--reinstall) REINSTALL=1" in installer
    assert "--resume and --reinstall cannot be used together" in installer
    assert 'REINSTALL_BACKUP_DIR="/var/backups/upcode-harbor/$backup_id"' in installer
    assert '"$APP_ROOT"\n    /etc/upcode-harbor\n    /var/lib/upcode-harbor' in installer
    assert "/usr/local/libexec/upcode-harbor-bin" in installer
    assert "/etc/systemd/system/upcode-harbor.target" in installer
    assert 'mv -- "$source" "$REINSTALL_BACKUP_DIR/${labels[$index]}"' in installer
    assert installer.index(
        "run_step 'Validate locked source and noVNC submodule'"
    ) < installer.index("if [[ $REINSTALL == 1 ]]; then\n  backup_broken_installation")
    assert "Previous installation backup" in installer


def test_installer_does_not_create_application_login_users():
    installer = (ROOT / "install.sh").read_text()
    assert "upcode-harbor-admin" not in installer
    assert "--reset-admin" not in installer
    assert "INITIAL_ADMIN_PASSWORD" not in installer
    assert "Login with an existing Linux/PAM" in installer
    assert "TOTAL_STEPS=14" in installer


def test_frontend_api_worker_and_update_have_separate_units():
    units = ROOT / "deploy" / "systemd"
    api = (units / "upcode-harbor-api.service").read_text()
    web = (units / "upcode-harbor-web.service").read_text()
    worker = (units / "upcode-harbor-worker.service").read_text()
    updater = (units / "upcode-harbor-update@.service").read_text()
    assert "User=upcode-harbor\n" in api
    assert "User=upcode-harbor-web\n" in web
    assert "User=upcode-harbor\n" in worker
    assert "User=root\n" in updater
    assert "upcode-harbor-updater apply %i" in updater
    assert "upcode-harbor-health-check wait-api" in api
    assert "upcode-harbor-health-check wait-web" in web


def test_public_access_uses_nginx_https_instead_of_internal_ports():
    installer = (ROOT / "install.sh").read_text()
    web = (ROOT / "deploy/systemd/upcode-harbor-web.service").read_text()
    nginx = (ROOT / "deploy/nginx/upcode-harbor.conf").read_text()
    assert "--hostname 127.0.0.1" in web
    assert "listen 443 ssl default_server" in nginx
    assert "proxy_pass http://127.0.0.1:9200" in nginx
    assert "Open Upcode Harbor: https://%s/" in installer
    assert "remote access uses nginx on HTTPS port 443" in installer


def test_python_lock_files_pin_every_distribution_exactly():
    for relative in (
        "upcode-harbor-service/requirements.lock",
        "upcode-harbor-cli/requirements.lock",
        "requirements-quality.lock",
    ):
        lines = [
            line.strip() for line in (ROOT / relative).read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
        assert lines
        assert all(re.fullmatch(r"[A-Za-z0-9_.-]+==[^=\s]+", line) for line in lines)
        names = [line.split("==", 1)[0].lower() for line in lines]
        assert len(names) == len(set(names))


def test_novnc_gitlink_has_an_explicit_official_mapping():
    mapping = (ROOT / ".gitmodules").read_text()
    assert "path = upcode-harbor/public/novnc" in mapping
    assert "url = https://github.com/novnc/noVNC.git" in mapping
    installer = (ROOT / "install.sh").read_text()
    assert "submodule update --init --checkout" in installer
    assert "--remote" not in installer


def _installer_function(name):
    installer = (ROOT / "install.sh").read_text()
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}", installer, re.M | re.S)
    assert match, name
    return match.group(0)


def test_release_build_and_resume_make_private_files_readable_to_services(tmp_path):
    for operation in ("build", "resume"):
        app = tmp_path / operation
        release = app / "releases/test"
        source = app / "releases/.staging" if operation == "build" else release
        for component in ("upcode-harbor", "upcode-harbor-service", "upcode-harbor-cli"):
            (source / component).mkdir(parents=True, mode=0o700)
        package = source / "upcode-harbor/package.json"
        package.write_text("{}")
        package.chmod(0o600)
        launcher = source / "upcode-harbor/launcher"
        launcher.write_text("#!/bin/sh\n")
        launcher.chmod(0o700)
        external = app / "outside-release"
        external.write_text("private")
        external.chmod(0o600)
        (source / "external-link").symlink_to(external)
        script = '''set -euo pipefail
APP_ROOT=$1
RELEASE_STAGING=$APP_ROOT/releases/.staging
RELEASE_DIR=$APP_ROOT/releases/test
umask 077
chown() { :; }
npm() {
  mkdir -p .next
  printf 'test-build' > .next/BUILD_ID
}
python3() {
  mkdir -p venv/bin
  printf '#!/bin/sh\\nexit 0\\n' > venv/bin/pip
  chmod 0700 venv/bin/pip
}
'''
        for name in ("secure_release_permissions", "step_build_release", "step_repair_release_permissions"):
            script += _installer_function(name).replace("/usr/bin/npm", "npm") + "\n"
        script += "step_build_release\n" if operation == "build" else "step_repair_release_permissions\n"
        subprocess.run(["bash", "-c", script, "installer-test", str(app)], check=True)
        assert (release / "upcode-harbor/package.json").stat().st_mode & 0o7777 == 0o644
        assert (release / "upcode-harbor/launcher").stat().st_mode & 0o7777 == 0o755
        assert external.stat().st_mode & 0o7777 == 0o600
        for directory in (release, release / "upcode-harbor"):
            assert directory.stat().st_mode & 0o7777 == 0o755
        if operation == "build":
            assert (app / "current").resolve() == release
            for relative in ("upcode-harbor/.env.local", "upcode-harbor/.next/BUILD_ID"):
                assert (release / relative).stat().st_mode & 0o7777 == 0o644
            assert (release / "upcode-harbor-service/venv/bin/pip").stat().st_mode & 0o7777 == 0o755


def test_installer_stops_at_the_first_failed_command_in_a_step(tmp_path):
    for index, command in enumerate((
        "failed_dependency", "(failed_dependency)", "printf input | failed_dependency",
    )):
        directory = tmp_path / str(index)
        directory.mkdir()
        script = '''set -euo pipefail
LOG_FILE=$1/install.log
LAST_STEP_LOG=$1/last.log
PUBLISHED=$1/published
CURRENT_STEP=0
TOTAL_STEPS=1
failed_dependency() { echo 'dependency installation failed' >&2; return 37; }
'''
        script += _installer_function("run_step") + "\n"
        script += "build_release() {\n" + command + '\n: > "$PUBLISHED"\n}\n'
        script += "run_step 'Build release' build_release\necho 'installation continued'\n"
        result = subprocess.run(
            ["bash", "-c", script, "installer-test", str(directory)],
            capture_output=True, text=True,
        )
        assert result.returncode == 37
        assert not (directory / "published").exists()
        assert "FAILED" in result.stderr
        assert "dependency installation failed" in result.stderr
        assert "OK" not in result.stdout
        assert "installation continued" not in result.stdout


def test_installer_continues_after_a_successful_step(tmp_path):
    script = '''set -euo pipefail
LOG_FILE=$1/install.log
LAST_STEP_LOG=$1/last.log
CURRENT_STEP=0
TOTAL_STEPS=1
build_release() { printf 'release built\\n'; }
'''
    script += _installer_function("run_step") + "\n"
    script += "run_step 'Build release' build_release\necho 'installation continued'\n"
    result = subprocess.run(
        ["bash", "-c", script, "installer-test", str(tmp_path)],
        capture_output=True, text=True, check=True,
    )
    assert "OK" in result.stdout
    assert "installation continued" in result.stdout
    assert "release built" in (tmp_path / "install.log").read_text()


def test_installer_detects_the_server_ip_with_a_hostname_fallback():
    for route, addresses, expected in (
        ("1.1.1.1 dev eth0 src 192.0.2.10 uid 0", "198.51.100.5", "192.0.2.10"),
        ("", "127.0.0.1 2001:db8::1 198.51.100.5 192.0.2.10", "198.51.100.5"),
        ("", "127.0.0.1 ::1", ""),
    ):
        script = '''set -euo pipefail
route=$1
addresses=$2
ip() { printf '%s\\n' "$route"; }
hostname() { printf '%s\\n' "$addresses"; }
'''
        script += _installer_function("primary_server_ip") + "\nprimary_server_ip\n"
        result = subprocess.run(
            ["bash", "-c", script, "installer-test", route, addresses],
            capture_output=True, text=True, check=True,
        )
        assert result.stdout.strip() == expected
        assert not result.stderr


def test_post_install_smoke_respects_the_recorded_nginx_selection(tmp_path):
    smoke = (ROOT / "deploy/upcode-harbor-post-install-smoke").read_text()
    # Stub host audits while executing the complete profile/check selection flow.
    smoke = re.sub(
        r"^check\(\) \{\n.*?^\}",
        lambda _: 'check() { printf "CHECK: %s\\n" "$1"; }',
        smoke, flags=re.M | re.S,
    ).replace("profile_file=/var/lib/upcode-harbor/install-profile", "profile_file=$1")
    stubs = '''find() { :; }
stat() { echo root:root; }
readlink() { echo /test-release; }
'''
    for skip in (None, 0, 1):
        profile = tmp_path / f"profile-{skip}"
        if skip is not None:
            profile.write_text(f"SKIP_NGINX={skip}\n")
        result = subprocess.run(
            ["bash", "-c", stubs + smoke, "smoke-test", str(profile)],
            capture_output=True, text=True, check=True,
        )
        assert "CHECK: API and frontend are ready" in result.stdout
        assert ("CHECK: HTTPS reverse proxy is ready" in result.stdout) == (skip != 1)


def test_skip_nginx_does_not_run_proxy_or_certificate_commands():
    script = "set -eu\nSKIP_NGINX=1\nRELEASE_DIR=/test-release\n"
    for command in ("install", "openssl", "chown", "chmod", "rm", "ln", "nginx", "systemctl"):
        script += f'{command}() {{ echo "Unexpected command: {command}" >&2; exit 99; }}\n'
    script += _installer_function("step_configure_https") + "\n"
    script += _installer_function("print_access_information") + "\n"
    script += "step_configure_https\nprint_access_information\n"
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
    assert "Nginx setup skipped" in result.stdout
    assert "http://127.0.0.1:9200" in result.stdout
    assert "Open Upcode Harbor: https://" not in result.stdout


def test_nginx_packages_are_optional_but_ssh_remains_enabled():
    installer = (ROOT / "install.sh").read_text()
    packages = re.search(r"^CORE_PACKAGES=\(.*?^\)", installer, re.M | re.S).group(0)
    for skip in (0, 1):
        script = f"set -eu\nSKIP_NGINX={skip}\n" + packages + "\n"
        for component in ("ZFS", "LXD", "LIBVIRT", "POSTGRESQL", "FTP", "OPENVPN"):
            script += f"WITH_{component}=0\n"
        script += 'apt-get() { printf "%s\\n" "$@"; }\n'
        script += 'systemctl() { printf "%s\\n" "$@"; }\n'
        script += _installer_function("step_install_core_packages") + "\nstep_install_core_packages\n"
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        arguments = result.stdout.splitlines()
        for package in ("nginx", "certbot", "python3-certbot", "python3-certbot-nginx"):
            assert (package in arguments) == (skip == 0)
        assert "openssh-server" in arguments
        assert "ssh.service" in arguments


def test_resume_restores_nginx_choice_and_respects_explicit_override(tmp_path):
    profile = tmp_path / "install-profile"
    function = _installer_function("load_recorded_profile").replace(
        "/var/lib/upcode-harbor/install-profile", str(profile)
    )
    for recorded, explicit, expected in (("1", 0, "1"), ("1", 1, "0"), ("0", 0, "0")):
        profile.write_text(f"SKIP_NGINX={recorded}\nWITH_DOCKER=1\n")
        script = f"set -eu\nSKIP_NGINX=0\nNGINX_SELECTION_MADE={explicit}\n"
        script += 'stat() { echo root:640; }\n' + function
        script += '\nload_recorded_profile\nprintf "%s" "$SKIP_NGINX"\n'
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
        assert result.stdout == expected



def test_installer_downloads_pinned_novnc_and_preserves_local_changes(tmp_path):
    env = dict(os.environ, GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_COUNT="1",
               GIT_CONFIG_KEY_0=f"url.{tmp_path}/novnc-origin.insteadOf",
               GIT_CONFIG_VALUE_0="https://github.com/novnc/noVNC.git")

    def git(directory, *args):
        return subprocess.check_output(
            ["git", "-C", str(directory), *args], env=env, text=True,
            stderr=subprocess.PIPE,
        ).strip()

    origin = tmp_path / "novnc-origin"
    origin.mkdir()
    git(origin, "init")
    git(origin, "config", "user.name", "Installer test")
    git(origin, "config", "user.email", "installer@example.invalid")
    (origin / "vnc.html").write_text("pinned version")
    git(origin, "add", ".")
    git(origin, "commit", "-m", "Pinned noVNC")
    pinned = git(origin, "rev-parse", "HEAD")

    source = tmp_path / "source"
    source.mkdir()
    git(source, "init")
    git(source, "config", "user.name", "Installer test")
    git(source, "config", "user.email", "installer@example.invalid")
    git(source, "submodule", "add", "https://github.com/novnc/noVNC.git",
        "upcode-harbor/public/novnc")
    (source / "upcode-harbor/package-lock.json").write_text("{}")
    (source / "upcode-harbor-service").mkdir()
    (source / "upcode-harbor-service/requirements.lock").write_text("")
    git(source, "add", ".")
    git(source, "commit", "-m", "Pin submodule")
    (origin / "vnc.html").write_text("new upstream version")
    git(origin, "commit", "-am", "New upstream")

    checkout = tmp_path / "checkout"
    git(tmp_path, "clone", str(source), str(checkout))
    novnc = checkout / "upcode-harbor/public/novnc"
    assert not (novnc / "vnc.html").exists()
    script = 'set -eu\nSCRIPT_DIR=$1\n' + _installer_function("step_validate_source")
    script += "\nstep_validate_source\n"

    def validate():
        return subprocess.run(["bash", "-c", script, "installer-test", str(checkout)],
                              env=env, capture_output=True, text=True)

    result = validate()
    assert result.returncode == 0, result.stderr
    assert git(novnc, "rev-parse", "HEAD") == pinned
    assert (novnc / "vnc.html").read_text() == "pinned version"
    assert validate().returncode == 0

    git(novnc, "checkout", "origin/HEAD")
    assert git(novnc, "rev-parse", "HEAD") != pinned
    assert validate().returncode == 0
    assert git(novnc, "rev-parse", "HEAD") == pinned

    (novnc / "vnc.html").write_text("local changes")
    assert validate().returncode != 0
    assert (novnc / "vnc.html").read_text() == "local changes"


def test_apt_candidate_check_rejects_missing_or_uninstallable_packages():
    for policy, expected in (("", 1), ("  Candidate: (none)", 1),
                             ("  Candidate: 2.3.9-0+deb13u1", 0)):
        # Supply policy output through an argument without shell interpolation.
        script = 'policy_text=$1\napt-cache() { printf "%s\\n" "$policy_text"; }\n'
        script += _installer_function("apt_has_candidate") + "\napt_has_candidate zfsutils-linux\n"
        result = subprocess.run(["bash", "-c", script, "test", policy], capture_output=True)
        assert result.returncode == expected


def test_zfs_repository_repair_requires_an_installable_candidate(tmp_path):
    sources = tmp_path / "sources"
    sources.mkdir()
    os_release = tmp_path / "os-release"
    os_release.write_text("ID=debian\nVERSION_CODENAME=trixie\n")
    function = _installer_function("step_install_core_packages").replace(
        "/etc/apt/sources.list.d", str(sources)
    ).replace("/etc/os-release", str(os_release))
    for repaired in (0, 1):
        script = '''set -eu
SKIP_NGINX=1
WITH_ZFS=1
WITH_LXD=0
WITH_LIBVIRT=0
WITH_POSTGRESQL=0
WITH_FTP=0
WITH_OPENVPN=0
CORE_PACKAGES=(core-test-package)
updates=0
apt-get() {
  if [[ $1 == update ]]; then updates=$((updates + 1)); fi
  printf '%s\\n' "$*"
}
apt-cache() {
  if [[ $updates -ge 2 && $repaired == 1 ]]; then
    echo '  Candidate: 2.3.9'
  else
    echo '  Candidate: (none)'
  fi
}
install() { :; }
systemctl() { :; }
'''
        script += f"repaired={repaired}\n" + _installer_function("apt_has_candidate") + "\n"
        script += function + "\nstep_install_core_packages\n"
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        assert (result.returncode == 0) == bool(repaired), result.stderr
        assert "Components: contrib" in (sources / "upcode-harbor-zfs.sources").read_text()
        if repaired:
            assert "install -y zfsutils-linux zfs-dkms linux-headers-" in result.stdout
        else:
            assert "No installable zfsutils-linux candidate" in result.stderr
            assert "install -y zfsutils-linux" not in result.stdout
