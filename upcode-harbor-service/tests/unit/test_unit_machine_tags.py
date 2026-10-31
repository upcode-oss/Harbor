"""Machine tag validation, persistence, identity, and HTTP behavior."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
import httpx
from fastapi import FastAPI
from pydantic import ValidationError

from lib import machine_tags
from lib.file_lock import InterProcessFileLock
from lib.models import Container, MachineTag, MachineTagsUpdate, VirtualMachine
from lib.secure_store import SecureStoreError


@pytest.fixture
def tag_store(tmp_path, monkeypatch):
    path = tmp_path / "machine-tags.json"
    monkeypatch.setattr(machine_tags, "TAG_FILE", path)
    monkeypatch.setattr(machine_tags, "_tag_lock", InterProcessFileLock(tmp_path / "tags.lock"))
    return path


def container(name="web", backend="Docker", **extra):
    return Container(id=1, name=name, type=backend, status="stopped", image="nginx",
                     cpu=1, memory=256, created="2026-10-31", **extra)


def vm(name="web"):
    return VirtualMachine(id=1, name=name, status="stopped", cpu=1, memory=1024,
                          iso="", disks=[], created="2026-10-31")


def test_tag_normalizes_text_and_color():
    tag = MachineTag(name="  Needs update  ", color="#AABBCC")
    assert tag.model_dump() == {"name": "Needs update", "color": "#aabbcc"}


@pytest.mark.parametrize("tag", [
    {"name": "   ", "color": "#123456"},
    {"name": "x" * 81, "color": "#123456"},
    {"name": "Production", "color": "red"},
    {"name": "Production", "color": "#123"},
    {"name": "Production", "color": "#123456;background:red"},
])
def test_invalid_tag_is_rejected(tag):
    with pytest.raises(ValidationError):
        MachineTag(**tag)


def test_duplicates_and_tag_limit_are_enforced():
    with pytest.raises(ValidationError):
        MachineTagsUpdate(tags=[
            {"name": "Production", "color": "#AABBCC"},
            {"name": " production ", "color": "#aabbcc"},
        ])
    with pytest.raises(ValidationError):
        MachineTagsUpdate(tags=[{"name": str(i), "color": "#123456"} for i in range(21)])
    assert MachineTagsUpdate(tags=[]).tags == []


def test_tags_survive_store_reopen_and_are_isolated(tag_store):
    docker = machine_tags.machine_tag_key("container", "web", "Docker")
    lxc = machine_tags.machine_tag_key("container", "web", "LXC")
    virtual = machine_tags.machine_tag_key("vm", "web")
    tag = MachineTag(name="Production", color="#22c55e")
    for key in (docker, lxc, virtual):
        machine_tags.save_machine_tags(key, [tag])
    # New lock and independent disk read simulate a new service instance.
    with patch.object(machine_tags, "_tag_lock", InterProcessFileLock(tag_store.with_suffix(".lock"))):
        machine_tags.save_machine_tags(docker, [])
    assert machine_tags.read_machine_tags() == {lxc: [tag], virtual: [tag]}
    assert tag_store.stat().st_mode & 0o777 == 0o600


def test_concurrent_updates_preserve_other_machines(tag_store):
    tag = MachineTag(name="Test", color="#123456")
    keys = [machine_tags.machine_tag_key("vm", f"vm-{i}") for i in range(12)]
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda key: machine_tags.save_machine_tags(key, [tag]), keys))
    assert set(machine_tags.read_machine_tags()) == set(keys)


def test_corrupt_store_is_not_overwritten(tag_store):
    tag_store.write_text('{"broken":')
    with pytest.raises(SecureStoreError):
        machine_tags.save_machine_tags("vm", [])
    assert tag_store.read_text() == '{"broken":'


def test_compose_and_docker_have_the_same_tag_identity():
    native = container("project-web-1")
    compose = container("project/web", "Docker-Compose", runtime_name="project-web-1")
    assert machine_tags.container_tag_key(native) == machine_tags.container_tag_key(compose)
    assert machine_tags.container_tag_key(native) != machine_tags.container_tag_key(container("project-web-1", "LXC"))


@pytest.fixture
async def tags_client(tag_store, monkeypatch):
    from api.containers import router as containers_router
    from api.vms import router as vms_router
    from handlers import containers, vms

    native = container("project-web-1")
    compose = container("project/web", "Docker-Compose", runtime_name="project-web-1")
    monkeypatch.setattr(containers, "get_docker_containers", lambda: [native])
    monkeypatch.setattr(containers, "get_docker_compose_stacks", lambda: [compose])
    monkeypatch.setattr(containers, "get_lxc_containers", lambda: [container("project-web-1", "LXC")])
    monkeypatch.setattr(containers, "get_k8s_pods", lambda: [])
    monkeypatch.setattr(containers, "containers", [])
    monkeypatch.setattr(vms, "load_vms", lambda: [vm()])
    monkeypatch.setattr("api.vms.load_vms", lambda: [vm()])
    monkeypatch.setattr(vms, "parse_virsh_list", lambda: {})
    app = FastAPI()
    app.include_router(containers_router)
    app.include_router(vms_router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        yield client


async def test_compose_update_is_visible_in_inventory_and_can_be_cleared(tags_client):
    params = {"name": "project/web", "type": "Docker-Compose"}
    tags = [{"name": "Production", "color": "#22c55e"}]
    response = await tags_client.put("/containers/tags", params=params, json={"tags": tags})
    assert response.status_code == 200
    assert response.json() == {"tags": tags}
    inventory = (await tags_client.get("/containers?include_compose=true")).json()
    assert [c["tags"] for c in inventory] == [tags, tags, []]
    assert (await tags_client.put("/containers/tags", params=params, json={"tags": []})).status_code == 200
    assert all(not c["tags"] for c in (await tags_client.get("/containers")).json())


async def test_vm_update_is_visible_without_reconfiguring_vm(tags_client):
    tags = [{"name": "Needs update", "color": "#ef4444"}]
    with patch("api.vms.update_vm") as update_vm:
        assert (await tags_client.put("/vms/web/tags", json={"tags": tags})).status_code == 200
    update_vm.assert_not_called()
    assert (await tags_client.get("/vms")).json()[0]["tags"] == tags
    assert (await tags_client.put("/vms/web/tags", json={"tags": []})).status_code == 200
    assert (await tags_client.get("/vms")).json()[0]["tags"] == []


async def test_compose_replicas_can_be_tagged_independently(tags_client, monkeypatch):
    from handlers import containers

    replicas = [container("project/web", "Docker-Compose", runtime_name=f"project-web-{i}") for i in (1, 2)]
    monkeypatch.setattr(containers, "get_docker_compose_stacks", lambda: replicas)
    tags = [{"name": "Needs update", "color": "#ef4444"}]
    response = await tags_client.put("/containers/tags", params={
        "name": "project/web", "type": "Docker-Compose", "runtime_name": "project-web-2",
    }, json={"tags": tags})
    assert response.status_code == 200
    inventory = (await tags_client.get("/containers?include_compose=true")).json()
    assert [c["tags"] for c in inventory if c["type"] == "Docker-Compose"] == [[], tags]


@pytest.mark.parametrize("path,params", [
    ("/containers/tags", {"name": "missing", "type": "Docker"}),
    ("/containers/tags", {"name": "project/web", "type": "LXC"}),
    ("/vms/missing/tags", {}),
])
async def test_unknown_machine_cannot_get_tags(tags_client, path, params):
    response = await tags_client.put(path, params=params, json={"tags": [{"name": "Test", "color": "#123456"}]})
    assert response.status_code == 404
    assert machine_tags.read_machine_tags() == {}


@pytest.mark.parametrize("path,params", [
    ("/containers/tags", {"name": "project/web", "type": "Docker-Compose"}),
    ("/vms/web/tags", {}),
])
async def test_http_validation_does_not_change_tags(tags_client, path, params):
    response = await tags_client.put(path, params=params, json={"tags": [{"name": " ", "color": "red"}]})
    assert response.status_code == 422
    assert machine_tags.read_machine_tags() == {}


async def test_deleting_container_removes_only_its_tags(tags_client):
    tags = [{"name": "Test", "color": "#123456"}]
    await tags_client.put("/containers/tags", params={"name": "project-web-1", "type": "Docker"}, json={"tags": tags})
    await tags_client.put("/vms/web/tags", json={"tags": tags})
    with (
        patch("api.containers.subprocess.run") as run,
        patch("api.containers.shutil.which", return_value="/usr/bin/docker"),
        patch("api.containers.notify"),
    ):
        run.return_value.returncode = 0
        assert (await tags_client.delete("/containers/project-web-1")).status_code == 200
    assert list(machine_tags.read_machine_tags()) == [machine_tags.machine_tag_key("vm", "web")]
