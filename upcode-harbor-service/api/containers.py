"""
API routes for container management.
"""

from fastapi import APIRouter, HTTPException, WebSocket, File, UploadFile, Request, Query
from starlette.websockets import WebSocketDisconnect
from typing import Dict, List
import subprocess
import shutil
import asyncio
import pty
import os
import fcntl
import json
import struct
import termios
from datetime import datetime

from lib.models import ContainerCreate, Container, ImagePullRequest, DockerVolumeCreate, LXCStorageCreate, MachineTagsUpdate
from lib.machine_tags import container_tag_key, machine_tag_key, save_machine_tags, remove_machine_tags
from lib.archive_security import safe_extract_tar
from handlers.containers import (
    list_all_containers, get_docker_images, get_lxc_images,
    get_docker_image_details, get_lxc_image_details,
    find_container_type, create_api_container
)
from fastapi.responses import StreamingResponse
import tempfile
import tarfile
import shutil
from fastapi import File, UploadFile
import tempfile
import tarfile
import shutil
from handlers.compose_manager import compose_manager
from handlers.app_store import app_store
from pydantic import BaseModel, Field
from typing import Optional
from lib.logger import log_container, log_appstore
from handlers.notifications import notify

router = APIRouter(prefix="/containers")

# Compose Manager Models
class ComposeServiceCreate(BaseModel):
    name: str
    image: str
    ports: Optional[List[str]] = None
    volumes: Optional[List[str]] = None
    environment: Optional[dict] = None
    cpu: Optional[float] = None
    memory: Optional[int] = None
    restart: Optional[str] = "unless-stopped"

class ComposeProjectInfo(BaseModel):
    project_name: str

@router.get("")
def list_containers(include_compose: bool = False):
    """List all containers from all backends."""
    all_containers = list_all_containers(include_compose=include_compose)
    return [c.dict() for c in all_containers]


@router.put("/tags", response_model=MachineTagsUpdate)
def update_container_tags(
    payload: MachineTagsUpdate, name: str, container_type: str = Query(alias="type"),
    runtime_name: str | None = None,
):
    """Replace display tags; query parameters also support Compose names with '/'."""
    container = next((
        c for c in list_all_containers(include_compose=True)
        if c.name == name and c.type.lower() == container_type.lower()
        and (runtime_name is None or (c.runtime_name or c.name) == runtime_name)
    ), None)
    if container is None:
        raise HTTPException(status_code=404, detail="Container not found")
    tags = save_machine_tags(container_tag_key(container), payload.tags)
    return MachineTagsUpdate(tags=tags)


@router.post("")
def create_container(payload: ContainerCreate):
    """Create a new container via Docker, LXC or Kubernetes if available."""
    typ = payload.type.lower()
    
    if typ == "docker":
        if shutil.which("docker") is None:
            raise HTTPException(status_code=404, detail="docker not installed")
        
        cmd = ["docker", "run", "-d", "--name", payload.name]
        for p in payload.ports:
            cmd.extend(["-p", p])
        for m in payload.mounts:
            cmd.extend(["-v", m])
        for e in payload.envs:
            cmd.extend(["-e", e])
        cmd.append(payload.image)
        
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            log_container(f"Failed to create Docker container [{payload.name}]: {result.stderr.strip()}", error=True)
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to create")
        
        log_container(f"Created Docker container [{payload.name}] from image [{payload.image}]")
        ports_str = ", ".join(payload.ports) if payload.ports else "none"
        mounts_str = ", ".join(payload.mounts) if payload.mounts else "none"
        notify("container_create", f"Docker container '{payload.name}' created | Image: {payload.image} | Ports: {ports_str} | Volumes: {mounts_str}")
        from handlers.containers import get_docker_containers
        container_list = [c for c in get_docker_containers() if c.name == payload.name]
        return container_list[0].dict() if container_list else {"detail": "created"}

    elif typ == "lxc":
        if shutil.which("lxc") is None:
            raise HTTPException(status_code=404, detail="lxc not installed")
        
        try:
            result = subprocess.run(["lxc", "launch", payload.image, payload.name], capture_output=True, text=True)
            if result.returncode != 0:
                raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to create")
        except HTTPException as exc:
            if "Failed getting root disk" in str(exc.detail):
                result = subprocess.run(["lxc", "init", payload.image, payload.name], capture_output=True, text=True)
                if result.returncode != 0:
                    raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to create")
            else:
                raise
        
        log_container(f"Created LXC container [{payload.name}] from image [{payload.image}]")
        notify("container_create", f"LXC container '{payload.name}' created | Image: {payload.image}")
        from handlers.containers import get_lxc_containers
        container_list = [c for c in get_lxc_containers() if c.name == payload.name]
        return container_list[0].dict() if container_list else {"detail": "created"}

    elif typ == "kubernetes":
        if shutil.which("kubectl") is None:
            raise HTTPException(status_code=404, detail="kubectl not installed")
        
        result = subprocess.run(["kubectl", "run", payload.name, "--image", payload.image, "--restart=Never"], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to create")
        
        from handlers.containers import get_k8s_pods
        pods = [c for c in get_k8s_pods() if c.name == payload.name]
        return pods[0].dict() if pods else {"detail": "created"}

    else:
        container = create_api_container(payload.dict())
        return container.dict()

@router.post("/{name}/start")
def start_container(name: str):
    """Start a container by name if possible."""
    ctype = find_container_type(name)
    
    if ctype == "docker":
        if shutil.which("docker") is None:
            raise HTTPException(status_code=404, detail="docker not installed")
        result = subprocess.run(["docker", "start", name], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to start")
    
    elif ctype == "lxc":
        if shutil.which("lxc") is None:
            raise HTTPException(status_code=404, detail="lxc not installed")
        result = subprocess.run(["lxc", "start", name], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to start")
    
    elif ctype == "k8s":
        if shutil.which("kubectl") is None:
            raise HTTPException(status_code=404, detail="kubectl not installed")
        result = subprocess.run(["kubectl", "scale", "--replicas=1", f"deployment/{name}"], capture_output=True, text=True)
        if result.returncode != 0:
            result = subprocess.run(["kubectl", "scale", "--replicas=1", f"statefulset/{name}"], capture_output=True, text=True)
            if result.returncode != 0:
                raise HTTPException(status_code=400, detail="failed to start")
    
    elif ctype == "api":
        from handlers.containers import containers
        for c in containers:
            if c.name == name:
                c.status = "running"
                break
    else:
        raise HTTPException(status_code=404, detail="container not found")
    
    log_container(f"Started container [{name}] (type: {ctype})")
    notify("container_start", f"Container '{name}' started | Type: {ctype.upper()}")
    return {"detail": "started"}

@router.post("/{name}/stop")
def stop_container(name: str):
    """Stop a container by name if possible."""
    ctype = find_container_type(name)
    
    if ctype == "docker":
        if shutil.which("docker") is None:
            raise HTTPException(status_code=404, detail="docker not installed")
        result = subprocess.run(["docker", "stop", name], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to stop")
    
    elif ctype == "lxc":
        if shutil.which("lxc") is None:
            raise HTTPException(status_code=404, detail="lxc not installed")
        result = subprocess.run(["lxc", "stop", name], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to stop")
    
    elif ctype == "k8s":
        if shutil.which("kubectl") is None:
            raise HTTPException(status_code=404, detail="kubectl not installed")
        result = subprocess.run(["kubectl", "scale", "--replicas=0", f"deployment/{name}"], capture_output=True, text=True)
        if result.returncode != 0:
            result = subprocess.run(["kubectl", "scale", "--replicas=0", f"statefulset/{name}"], capture_output=True, text=True)
            if result.returncode != 0:
                raise HTTPException(status_code=400, detail="failed to stop")
    
    elif ctype == "api":
        from handlers.containers import containers
        for c in containers:
            if c.name == name:
                c.status = "stopped"
                break
    else:
        raise HTTPException(status_code=404, detail="container not found")
    
    log_container(f"Stopped container [{name}] (type: {ctype})")
    notify("container_stop", f"Container '{name}' stopped | Type: {ctype.upper()}")
    return {"detail": "stopped"}


@router.post("/{name}/restart")
def restart_container(name: str):
    """Restart a container using its native backend."""
    ctype = find_container_type(name)
    if ctype == "docker":
        if shutil.which("docker") is None:
            raise HTTPException(status_code=404, detail="docker not installed")
        result = subprocess.run(["docker", "restart", name], capture_output=True, text=True)
    elif ctype == "lxc":
        if shutil.which("lxc") is None:
            raise HTTPException(status_code=404, detail="lxc not installed")
        result = subprocess.run(["lxc", "restart", name], capture_output=True, text=True)
    elif ctype == "k8s":
        if shutil.which("kubectl") is None:
            raise HTTPException(status_code=404, detail="kubectl not installed")
        result = subprocess.run(
            ["kubectl", "rollout", "restart", f"deployment/{name}"],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            result = subprocess.run(
                ["kubectl", "rollout", "restart", f"statefulset/{name}"],
                capture_output=True,
                text=True,
            )
    elif ctype == "api":
        from handlers.containers import containers
        result = None
        for container in containers:
            if container.name == name:
                container.status = "running"
                break
    else:
        raise HTTPException(status_code=404, detail="container not found")
    if result is not None and result.returncode != 0:
        raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to restart")
    log_container(f"Restarted container [{name}] (type: {ctype})")
    return {"detail": "restarted"}


@router.get("/{name}/logs")
def get_container_logs(name: str, lines: int = 100):
    """Get logs from a Docker container."""
    ctype = find_container_type(name)
    
    if ctype == "docker":
        if shutil.which("docker") is None:
            raise HTTPException(status_code=404, detail="docker not installed")
        result = subprocess.run(
            ["docker", "logs", "--tail", str(lines), name],
            capture_output=True,
            text=True
        )
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to get logs")
        
        logs = result.stdout + result.stderr
        return {"logs": logs}
    
    else:
        raise HTTPException(status_code=400, detail="logs only available for docker containers")

@router.delete("/{name}")
def delete_container(name: str):
    """Delete a container by name if possible."""
    ctype = find_container_type(name)
    tag_backend = {"docker": "docker", "lxc": "lxc", "k8s": "kubernetes"}.get(ctype)
    
    if ctype == "docker":
        if shutil.which("docker") is None:
            raise HTTPException(status_code=404, detail="docker not installed")
        result = subprocess.run(["docker", "rm", name], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to delete")
    
    elif ctype == "lxc":
        if shutil.which("lxc") is None:
            raise HTTPException(status_code=404, detail="lxc not installed")
        result = subprocess.run(["lxc", "delete", "--force", name], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to delete")
    
    elif ctype == "k8s":
        if shutil.which("kubectl") is None:
            raise HTTPException(status_code=404, detail="kubectl not installed")
        result = subprocess.run(["kubectl", "delete", "pod", name], capture_output=True, text=True)
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to delete")
    
    elif ctype == "api":
        from handlers.containers import containers
        tag_backend = next((c.type for c in containers if c.name == name), "api")
        containers[:] = [c for c in containers if c.name != name]
    else:
        raise HTTPException(status_code=404, detail="container not found")
    
    remove_machine_tags(machine_tag_key("container", name, tag_backend))
    log_container(f"Deleted container [{name}] (type: {ctype})")
    notify("container_delete", f"Container '{name}' deleted | Type: {ctype.upper()}")
    return {"detail": "deleted"}

@router.websocket("/{name}/terminal")
async def container_terminal(websocket: WebSocket, name: str):
    """Provide interactive shell access to a container via websocket."""
    # Authenticate before accepting — middleware bypasses all WS upgrades
    from lib.ws_tickets import consume_ticket
    from lib.api_tokens import verify_api_token
    from lib.permissions import check_api_token_capability, get_user_groups, has_container_access
    authenticated = False
    ticket = websocket.query_params.get("token")
    if ticket:
        username = consume_ticket(ticket, purpose="container", resource=name)
        authenticated = bool(username and has_container_access(username, get_user_groups(username)))
    authorization = websocket.headers.get("Authorization", "")
    if not authenticated and authorization.lower().startswith("bearer "):
        api_token = verify_api_token(authorization.split(" ", 1)[1].strip())
        if api_token and check_api_token_capability(
            api_token,
            "containers:write",
        ):
            authenticated = True
    if not authenticated:
        await websocket.accept()
        await websocket.close(code=4401)
        return

    await websocket.accept()
    ctype = find_container_type(name)
    
    if ctype == "docker":
        if shutil.which("docker") is None:
            await websocket.send_text("Docker not installed")
            await websocket.close()
            return
        cmd = [
            "docker", "exec", "-it", name, "/bin/sh", "-c",
            "if [ -x /bin/bash ]; then exec /bin/bash -i; else exec /bin/sh -i; fi",
        ]
    
    elif ctype == "lxc":
        if shutil.which("lxc") is None:
            await websocket.send_text("LXC not installed")
            await websocket.close()
            return
        cmd = [
            "lxc", "exec", name, "--mode", "interactive", "--", "/bin/sh", "-c",
            "if [ -x /bin/bash ]; then exec /bin/bash -i; else exec /bin/sh -i; fi",
        ]
    
    elif ctype == "k8s":
        if shutil.which("kubectl") is None:
            await websocket.send_text("kubectl not installed")
            await websocket.close()
            return
        cmd = [
            "kubectl", "exec", "-it", name, "--", "/bin/sh", "-c",
            "if [ -x /bin/bash ]; then exec /bin/bash -i; else exec /bin/sh -i; fi",
        ]
    else:
        await websocket.close()
        return

    env = dict(os.environ)
    env["PS1"] = r"\\u@\\h:\\w$ "
    env["TERM"] = "xterm"

    master_fd, slave_fd = pty.openpty()
    
    flags = fcntl.fcntl(master_fd, fcntl.F_GETFL)
    fcntl.fcntl(master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=env,
        preexec_fn=os.setsid,
    )
    os.close(slave_fd)

    async def read_output():
        try:
            while process.returncode is None:
                try:
                    data = os.read(master_fd, 1024)
                    if data:
                        await websocket.send_text(data.decode('utf-8', errors='ignore'))
                except (OSError, BlockingIOError):
                    await asyncio.sleep(0.01)
                except WebSocketDisconnect:
                    break
                except Exception:
                    break
        except Exception:
            pass
        finally:
            try:
                os.close(master_fd)
            except:
                pass

    async def read_input():
        try:
            while process.returncode is None:
                try:
                    data = await websocket.receive_text()
                    if data:
                        if data.startswith("{"):
                            try:
                                message = json.loads(data)
                                if message.get("type") == "resize":
                                    rows = max(1, int(message.get("rows", 24)))
                                    cols = max(1, int(message.get("cols", 80)))
                                    winsize = struct.pack("HHHH", rows, cols, 0, 0)
                                    fcntl.ioctl(master_fd, termios.TIOCSWINSZ, winsize)
                                    continue
                            except (AttributeError, TypeError, ValueError):
                                pass
                        os.write(master_fd, data.encode('utf-8'))
                except WebSocketDisconnect:
                    break
                except Exception:
                    break
        except Exception:
            pass
        finally:
            if process.returncode is None:
                try:
                    process.terminate()
                    await process.wait()
                except:
                    pass

    try:
        done, pending = await asyncio.wait(
            [asyncio.create_task(read_output()), asyncio.create_task(read_input())],
            return_when=asyncio.FIRST_COMPLETED
        )
        
        for task in pending:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
                
    except Exception:
        pass
    finally:
        if process.returncode is None:
            try:
                process.terminate()
                await asyncio.wait_for(process.wait(), timeout=5.0)
            except:
                try:
                    process.kill()
                    await process.wait()
                except:
                    pass

@router.post("/build")
def build_docker_image(request: Request, image: str, tag: str = "latest", dockerfile: UploadFile = File(None), context: UploadFile = File(None)):
    """Build a Docker image from an uploaded Dockerfile or a context tarball.

    - If `context` (tar.gz or tar) is provided, it will be extracted and used as build context.
    - If `dockerfile` is provided, it will be written to a temporary directory as `Dockerfile` and used as build context.
    Returns build logs on success or error details.
    """
    print("[containers.build] incoming request", request.method, request.url)
    try:
        print("[containers.build] request received")
    except Exception:
        pass

    if shutil.which("docker") is None:
        raise HTTPException(status_code=404, detail="docker not installed")

    if not dockerfile and not context:
        raise HTTPException(status_code=400, detail="dockerfile or context required")

    tempdir = tempfile.mkdtemp(prefix="docker_build_")
    try:
        if context:
            ctx_path = os.path.join(tempdir, "context.tar")
            with open(ctx_path, "wb") as f:
                f.write(context.file.read())
            try:
                with tarfile.open(ctx_path) as tar:
                    safe_extract_tar(tar, tempdir, max_bytes=8 * 1024**3)
            except tarfile.ReadError:
                pass
        if dockerfile:
            df_path = os.path.join(tempdir, "Dockerfile")
            with open(df_path, "wb") as f:
                f.write(dockerfile.file.read())

        tag_name = f"{image}:{tag}" if tag else image
        cmd = ["docker", "build", "-t", tag_name, tempdir]

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out_lines = []
        for line in proc.stdout:
            out_lines.append(line)
        proc.wait()
        logs = "".join(out_lines)
        if proc.returncode != 0:
            raise HTTPException(status_code=400, detail=logs or "build failed")

        return {"detail": "built", "image": tag_name, "logs": logs}
    finally:
        try:
            shutil.rmtree(tempdir)
        except Exception:
            pass

@router.post("/build/stream")
def build_docker_image_stream(request: Request, image: str, tag: str = "latest", dockerfile: UploadFile = File(None), context: UploadFile = File(None)):
    """Stream docker build logs as plain text (chunked) in the response body.
    The client can read the response body as a stream and append logs in real time.
    """
    print("[containers.build.stream] incoming request", request.method, request.url)
    try:
        print("[containers.build.stream] request received")
    except Exception:
        pass

    if shutil.which("docker") is None:
        raise HTTPException(status_code=404, detail="docker not installed")

    if not dockerfile and not context:
        raise HTTPException(status_code=400, detail="dockerfile or context required")

    tempdir = tempfile.mkdtemp(prefix="docker_build_")
    # Read uploaded files into memory here so they remain available inside the
    # streaming generator (UploadFile.file may be closed after request handling).
    dockerfile_bytes = None
    context_bytes = None
    try:
        if context:
            context.file.seek(0)
            context_bytes = context.file.read()
            try:
                context.file.close()
            except Exception:
                pass
        if dockerfile:
            dockerfile.file.seek(0)
            dockerfile_bytes = dockerfile.file.read()
            try:
                dockerfile.file.close()
            except Exception:
                pass
    except Exception:
        pass

    def generate():
        try:
            if context_bytes:
                ctx_path = os.path.join(tempdir, "context.tar")
                with open(ctx_path, "wb") as f:
                    f.write(context_bytes)
                try:
                    with tarfile.open(ctx_path) as tar:
                        safe_extract_tar(tar, tempdir, max_bytes=8 * 1024**3)
                except tarfile.ReadError:
                    pass
            if dockerfile_bytes:
                df_path = os.path.join(tempdir, "Dockerfile")
                with open(df_path, "wb") as f:
                    f.write(dockerfile_bytes)

            tag_name = f"{image}:{tag}" if tag else image
            cmd = ["docker", "build", "-t", tag_name, tempdir]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1, universal_newlines=True)
            try:
                for line in proc.stdout:
                    yield line
                proc.wait()
                if proc.returncode != 0:
                    yield f"\nBUILD FAILED with code {proc.returncode}\n"
                else:
                    yield f"\nBUILD FINISHED: {tag_name}\n"
            finally:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
        finally:
            try:
                shutil.rmtree(tempdir)
            except Exception:
                pass

    return StreamingResponse(generate(), media_type="text/plain; charset=utf-8")

# Docker Compose endpoints
@router.post("/compose")
async def create_compose_stack(
    project_name: str,
    compose_file: UploadFile = File(...)
):
    """Create a Docker Compose stack from an uploaded docker-compose.yml file."""
    if shutil.which("docker") is None:
        raise HTTPException(status_code=404, detail="docker not installed")
    
    temp_dir = tempfile.mkdtemp()
    compose_path = os.path.join(temp_dir, "docker-compose.yml")
    
    try:
        content = await compose_file.read()
        with open(compose_path, "wb") as f:
            f.write(content)
        
        result = subprocess.run(
            ["docker", "compose", "-f", compose_path, "-p", project_name, "up", "-d"],
            capture_output=True,
            text=True,
            cwd=temp_dir
        )
        
        if result.returncode != 0:
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to create compose stack")
        
        return {"detail": "Compose stack created", "project": project_name, "output": result.stdout}
    finally:
        try:
            shutil.rmtree(temp_dir)
        except:
            pass

@router.get("/compose/stacks")
def list_compose_stacks():
    """List all Docker Compose stacks (projects)."""
    if shutil.which("docker") is None:
        raise HTTPException(status_code=404, detail="docker not installed")
    
    try:
        output = subprocess.check_output(
            ["docker", "compose", "ls", "--format", "json"],
            text=True
        ).strip()
        
        if not output:
            return []
        
        stacks = json.loads(output)
        return stacks
    except subprocess.CalledProcessError:
        return []
    except json.JSONDecodeError:
        return []

@router.post("/compose/{project_name}/start")
def start_compose_stack(project_name: str):
    """Start all containers in a Docker Compose stack."""
    if shutil.which("docker") is None:
        raise HTTPException(status_code=404, detail="docker not installed")
    
    try:
        result = subprocess.run(
            ["docker", "compose", "-p", project_name, "start"],
            capture_output=True,
            text=True
        )
        
        if result.returncode != 0:
            log_container(f"Failed to start Compose stack [{project_name}]: {result.stderr.strip()}", error=True)
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to start compose stack")
        
        log_container(f"Started Compose stack [{project_name}]")
        return {"detail": "Compose stack started", "project": project_name}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.post("/compose/{project_name}/stop")
def stop_compose_stack(project_name: str):
    """Stop all containers in a Docker Compose stack."""
    if shutil.which("docker") is None:
        raise HTTPException(status_code=404, detail="docker not installed")
    
    try:
        result = subprocess.run(
            ["docker", "compose", "-p", project_name, "stop"],
            capture_output=True,
            text=True
        )
        
        if result.returncode != 0:
            log_container(f"Failed to stop Compose stack [{project_name}]: {result.stderr.strip()}", error=True)
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to stop compose stack")
        
        log_container(f"Stopped Compose stack [{project_name}]")
        return {"detail": "Compose stack stopped", "project": project_name}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.delete("/compose/{project_name}")
def delete_compose_stack(project_name: str):
    """Delete a Docker Compose stack (down with volumes)."""
    if shutil.which("docker") is None:
        raise HTTPException(status_code=404, detail="docker not installed")
    
    try:
        result = subprocess.run(
            ["docker", "compose", "-p", project_name, "down", "-v"],
            capture_output=True,
            text=True
        )
        
        if result.returncode != 0:
            log_container(f"Failed to delete Compose stack [{project_name}]: {result.stderr.strip()}", error=True)
            raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to delete compose stack")
        
        log_container(f"Deleted Compose stack [{project_name}]")
        return {"detail": "Compose stack deleted", "project": project_name}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

# Compose Manager endpoints
@router.get("/compose-projects")
def list_compose_projects():
    """List all compose projects."""
    return compose_manager.list_projects()

@router.post("/compose-projects")
def create_compose_project(project_info: ComposeProjectInfo):
    """Create a new compose project."""
    result = compose_manager.create_project(project_info.project_name)
    if result["success"]:
        return result
    raise HTTPException(status_code=400, detail=result["message"])

@router.post("/compose-projects/{project_name}/services")
def add_service_to_project(project_name: str, service: ComposeServiceCreate):
    """Add a service to a compose project."""
    service_config = service.dict()
    result = compose_manager.add_service_to_project(project_name, service_config)
    if result["success"]:
        return result
    raise HTTPException(status_code=400, detail=result["message"])

@router.delete("/compose-projects/{project_name}/services/{service_name}")
def remove_service_from_project(project_name: str, service_name: str):
    """Remove a service from a compose project."""
    result = compose_manager.remove_service_from_project(project_name, service_name)
    if result["success"]:
        return result
    raise HTTPException(status_code=400, detail=result["message"])

@router.get("/compose-projects/{project_name}/services/{service_name}")
def get_service_details(project_name: str, service_name: str):
    """Get detailed configuration of a specific service."""
    service = compose_manager.get_service_details(project_name, service_name)
    if service:
        return service
    raise HTTPException(status_code=404, detail="Service not found")

@router.put("/compose-projects/{project_name}/services/{service_name}")
def update_service_in_project(project_name: str, service_name: str, service: ComposeServiceCreate):
    """Update an existing service in a compose project."""
    service_config = service.dict()
    result = compose_manager.update_service_in_project(project_name, service_name, service_config)
    if result["success"]:
        return result
    raise HTTPException(status_code=400, detail=result["message"])

@router.get("/compose-projects/{project_name}/compose")
def get_project_compose(project_name: str):
    """Get the compose file content."""
    compose = compose_manager.get_project_compose(project_name)
    if compose:
        return compose
    raise HTTPException(status_code=404, detail="Project not found")

@router.put("/compose-projects/{project_name}/compose")
def update_project_compose(project_name: str, request: Request):
    """Update compose file content."""
    import asyncio
    compose_content = asyncio.run(request.body()).decode('utf-8')
    result = compose_manager.update_project_compose(project_name, compose_content)
    if result["success"]:
        return result
    raise HTTPException(status_code=400, detail=result["message"])

@router.post("/compose-projects/{project_name}/start")
def start_compose_project(project_name: str):
    """Start a compose project."""
    result = compose_manager.start_project(project_name)
    if result["success"]:
        log_container(f"Started Compose project [{project_name}]")
        return result
    log_container(f"Failed to start Compose project [{project_name}]: {result.get('message')}", error=True)
    raise HTTPException(status_code=400, detail=result["message"])

@router.post("/compose-projects/{project_name}/stop")
def stop_compose_project(project_name: str):
    """Stop a compose project."""
    result = compose_manager.stop_project(project_name)
    if result["success"]:
        log_container(f"Stopped Compose project [{project_name}]")
        return result
    log_container(f"Failed to stop Compose project [{project_name}]: {result.get('message')}", error=True)
    raise HTTPException(status_code=400, detail=result["message"])

@router.delete("/compose-projects/{project_name}")
def delete_compose_project_manager(project_name: str, remove_volumes: bool = True):
    """Delete a compose project."""
    result = compose_manager.delete_project(project_name, remove_volumes)
    if result["success"]:
        log_container(f"Deleted Compose project [{project_name}]")
        return result
    log_container(f"Failed to delete Compose project [{project_name}]: {result.get('message')}", error=True)
    raise HTTPException(status_code=400, detail=result["message"])

# App Store endpoints
@router.get("/app-store/apps")
def list_app_store_apps(category: Optional[str] = None, search: Optional[str] = None):
    """List all available apps in the store."""
    if search:
        return app_store.search_apps(search)
    
    apps = app_store.list_apps()
    
    if category:
        apps = [app for app in apps if app.get("category") == category]
    
    return apps

@router.get("/app-store/categories")
def get_app_categories():
    """Get all available app categories."""
    return app_store.get_categories()

@router.get("/app-store/apps/{app_id}")
def get_app_store_app_details(app_id: str):
    """Get detailed information about an app."""
    app = app_store.get_app_details(app_id)
    if app:
        return app
    raise HTTPException(status_code=404, detail="App not found")

@router.get("/app-store/apps/{app_id}/icon")
def get_app_icon(app_id: str):
    """Get the icon image for an app."""
    from fastapi.responses import FileResponse
    import mimetypes
    
    icon_path = app_store.get_app_icon(app_id)
    if icon_path:
        media_type = mimetypes.guess_type(icon_path)[0] or "image/png"
        return FileResponse(icon_path, media_type=media_type)
    raise HTTPException(status_code=404, detail="Icon not found")

class AppInstallRequest(BaseModel):
    custom_name: Optional[str] = None
    environment: Dict[str, str] = Field(default_factory=dict)

@router.post("/app-store/apps/{app_id}/install")
def install_app_from_store(app_id: str, request: AppInstallRequest):
    """Install an app from the store."""
    result = app_store.install_app(
        app_id, request.custom_name, request.environment
    )
    if result["success"]:
        display_name = request.custom_name or app_id
        log_appstore(f"Installed app [{display_name}] (template: {app_id})")
        return result
    log_appstore(f"Failed to install app [{app_id}]: {result.get('message')}", error=True)
    raise HTTPException(status_code=400, detail=result["message"])

@router.post("/app-store/apps/{project_name}/update")
def update_app_from_store(project_name: str):
    """Update a managed App Store installation using its pinned template."""
    result = app_store.update_app(project_name)
    if result["success"]:
        log_appstore(f"Updated App Store project [{project_name}]")
        return result
    log_appstore(
        f"Failed to update App Store project [{project_name}]: {result.get('message')}",
        error=True,
    )
    raise HTTPException(status_code=400, detail=result["message"])

@router.delete("/app-store/apps/{project_name}/uninstall")
def uninstall_app_from_store(project_name: str):
    """Uninstall an app."""
    result = app_store.uninstall_app(project_name)
    if result["success"]:
        log_appstore(f"Uninstalled app [{project_name}]")
        return result
    log_appstore(f"Failed to uninstall app [{project_name}]: {result.get('message')}", error=True)
    raise HTTPException(status_code=400, detail=result["message"])

@router.get("/volumes")
def list_docker_volumes():
    """List Docker volumes."""
    from handlers.containers import get_docker_volumes
    volumes = get_docker_volumes()
    return [v.dict() for v in volumes]

@router.get("/storages")
def list_lxc_storages():
    """List LXC storage pools."""
    from handlers.containers import get_lxc_storages
    storages = get_lxc_storages()
    return [s.dict() for s in storages]

@router.post("/storages")
def create_lxc_storage(payload: LXCStorageCreate):
    """Create a new LXC storage pool."""
    from handlers.containers import create_lxc_storage
    success, message = create_lxc_storage(payload.name, payload.driver, payload.source)
    if success:
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)

@router.post("/volumes")
def create_docker_volume(payload: DockerVolumeCreate):
    """Create a new Docker volume."""
    from handlers.containers import create_docker_volume
    success = create_docker_volume(payload.name)
    if success:
        return {"message": "Volume created successfully"}
    raise HTTPException(status_code=400, detail="Failed to create volume")

@router.delete("/volumes/{name}")
def delete_docker_volume(name: str):
    """Delete a Docker volume."""
    from handlers.containers import delete_docker_volume
    success = delete_docker_volume(name)
    if success:
        return {"message": "Volume deleted successfully"}
    raise HTTPException(status_code=400, detail="Failed to delete volume")

@router.delete("/storages/{name}")
def delete_lxc_storage(name: str):
    """Delete an LXC storage pool."""
    from handlers.containers import delete_lxc_storage
    success = delete_lxc_storage(name)
    if success:
        return {"message": "Storage pool deleted successfully"}
    raise HTTPException(status_code=400, detail="Failed to delete storage pool")


# Keep this one-segment dynamic route after all static GET routes so names such
# as ``volumes`` and ``compose-projects`` cannot shadow their API endpoints.
@router.get("/{name}")
def inspect_container(name: str):
    """Return backend-native inspection data for one container."""
    ctype = find_container_type(name)
    if ctype == "docker":
        if shutil.which("docker") is None:
            raise HTTPException(status_code=404, detail="docker not installed")
        result = subprocess.run(["docker", "inspect", name], capture_output=True, text=True)
        if result.returncode == 0:
            data = json.loads(result.stdout)
            return data[0] if data else {}
    elif ctype == "lxc":
        if shutil.which("lxc") is None:
            raise HTTPException(status_code=404, detail="lxc not installed")
        result = subprocess.run(
            ["lxc", "config", "show", name, "--expanded", "--format=json"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
    elif ctype == "k8s":
        if shutil.which("kubectl") is None:
            raise HTTPException(status_code=404, detail="kubectl not installed")
        result = subprocess.run(
            ["kubectl", "get", "pod", name, "-o", "json"],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
    elif ctype == "api":
        from handlers.containers import containers
        container = next((item for item in containers if item.name == name), None)
        if container:
            return container.dict()
        raise HTTPException(status_code=404, detail="container not found")
    else:
        raise HTTPException(status_code=404, detail="container not found")
    raise HTTPException(status_code=400, detail=result.stderr.strip() or "failed to inspect")
