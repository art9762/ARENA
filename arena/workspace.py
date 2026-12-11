"""Run a participant's shell commands in a private, resource-limited Linux container."""

import asyncio
import json
import os
import re
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

IMAGE = "alpine:3.25.0@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc"
COMMAND_SECONDS = 10
OUTPUT_BYTES = 16 * 1024
PROFILE = "debate-workspace-v1"
PROXY_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")
EMPTY_PROXY_ENV = {name + "=" for key in PROXY_NAMES for name in (key, key.lower())}
ALLOWED_ENV = EMPTY_PROXY_ENV | {
    "HOME=/work", "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
}


class WorkspaceError(RuntimeError):
    pass


class _OutputLimit(Exception):
    def __init__(self, prefix: bytes):
        self.prefix = prefix


def _identity(agent_id: int, instance: str | None):
    if type(agent_id) is not int or not 1 <= agent_id < 2**63:
        raise ValueError("Invalid participant ID")
    instance = os.environ.get("ARENA_INSTANCE", "local") if instance is None else instance
    if not isinstance(instance, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", instance):
        raise ValueError("Invalid workspace instance name")
    labels = {"arena.instance": instance, "arena.agent": str(agent_id), "arena.profile": PROFILE}
    return f"arena-{instance}-agent-{agent_id}", labels


@contextmanager
def _exclusive(name):
    # Shared by MCP workers and the admin command under the service account.
    directory = Path.home() / ".cache" / "arena" / "locks"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / name).open("a+b") as lock:
        if os.name == "nt":
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise WorkspaceError("Another workspace operation is in progress") from None
        else:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WorkspaceError("Another workspace operation is in progress") from None
        yield


async def _docker(*args, limit=128 * 1024, seconds=15):
    try:
        process = await asyncio.create_subprocess_exec(
            "docker", *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        raise WorkspaceError("Docker CLI unavailable") from exc
    data = bytearray()
    try:
        async with asyncio.timeout(seconds):
            while chunk := await process.stdout.read(8192):
                if len(data) + len(chunk) > limit:
                    data.extend(chunk[:limit - len(data)])
                    raise _OutputLimit(bytes(data))
                data.extend(chunk)
            return await process.wait(), bytes(data)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            # Drain the killed client; wait() alone can hang on a full pipe.
            await process.communicate()


async def _management(*args):
    try:
        code, data = await _docker(*args)
    except (TimeoutError, _OutputLimit) as exc:
        raise WorkspaceError("Docker did not complete a workspace operation") from exc
    return code, data


async def _require(*args):
    code, _ = await _management(*args)
    if code:
        raise WorkspaceError(f"Docker {args[0]} failed. Check the daemon and the prepared image.")


def _create_args(name, labels):
    args = ["create", "--pull=never", "--name", name]
    for key, value in labels.items():
        args.extend(["--label", f"{key}={value}"])
    # Docker's client proxy configuration can contain credentials.
    for entry in sorted(EMPTY_PROXY_ENV):
        args.extend(["--env", entry])
    return [*args, "--user=0:0", "--network=none", "--ipc=private", "--cgroupns=private",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
            "--pids-limit=32", "--memory=64m", "--memory-swap=64m", "--cpus=0.25",
            "--log-driver=none", "--shm-size=4m", "--ulimit", "core=0:0",
            "--ulimit", "nofile=128:128", "--ulimit", "fsize=8388608:8388608",
            "--tmpfs", "/work:rw,nosuid,nodev,size=32m,mode=0700",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=8m,mode=1777",
            "--workdir=/work", "--env", "HOME=/work", "--init", IMAGE, "sleep", "infinity"]


async def _inspect(name, labels):
    code, data = await _management("container", "inspect", name)
    if code:
        if b"No such container:" in data or b"No such object:" in data:
            return None
        raise WorkspaceError("Cannot inspect workspace. Check Docker daemon access.")
    try:
        item, = json.loads(data)
        config = item["Config"]
        host = item["HostConfig"]
        owned = all(config["Labels"].get(key) == value for key, value in labels.items())
        expected = {
            "NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
            "CgroupnsMode": "private", "IpcMode": "private", "PidsLimit": 32,
            "NanoCpus": 250_000_000, "Memory": 64 * 1024**2, "MemorySwap": 64 * 1024**2,
            "ShmSize": 4 * 1024**2,
        }
        forbidden = ("Privileged", "CapAdd", "Binds", "VolumesFrom", "Devices", "PidMode")
        safe = (
            owned and config["Image"] == IMAGE and config["User"] == "0:0"
            and set(config["Env"]).issubset(ALLOWED_ENV)
            and all(host[key] == value for key, value in expected.items())
            and not any(host[key] for key in forbidden)
            and host["LogConfig"]["Type"] == "none"
            and set(host["Tmpfs"]) == {"/work", "/tmp"}
            and any(v in ("no-new-privileges", "no-new-privileges:true") for v in host["SecurityOpt"])
            and all(m["Type"] == "tmpfs" and m["Destination"] in host["Tmpfs"] for m in item["Mounts"])
            and re.fullmatch(r"[0-9a-f]{64}", item["Id"])
        )
        status = item["State"]["Status"]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise WorkspaceError("Cannot verify workspace ownership and configuration") from exc
    if not safe:
        raise WorkspaceError("Workspace name belongs to an unrecognized container")
    return item["Id"], status


async def remove_workspace(agent_id: int, *, instance: str | None = None) -> bool:
    name, labels = _identity(agent_id, instance)
    with _exclusive(name):
        workspace = await _inspect(name, labels)
        if workspace is None:
            return False
        await _require("rm", "--force", workspace[0])
        return True


def validate_command(command: str) -> None:
    if not isinstance(command, str) or not command.strip() or "\x00" in command or len(command.encode()) > 8192:
        raise ValueError("Command must be nonempty text of at most 8192 bytes without NUL")


async def run_workspace(agent_id: int, command: str, *, instance: str | None = None) -> dict:
    name, labels = _identity(agent_id, instance)
    validate_command(command)
    with _exclusive(name):
        workspace = await _inspect(name, labels)
        if workspace is None:
            await _require(*_create_args(name, labels))
            workspace = await _inspect(name, labels)
            if workspace is None:
                raise WorkspaceError("Workspace disappeared during creation")
        container, status = workspace
        if status == "paused":
            action = "unpause"
        elif status in ("created", "exited"):
            action = "start"
        else:
            # A server crash can leave a previously active shell running.
            if status != "running":
                raise WorkspaceError("Workspace is busy changing state. Try again shortly.")
            await _require("stop", "--time=0", container)
            action = "start"
        try:
            await _require(action, container)
            code, data = await _docker(
                "exec", "--user=0:0", "--workdir=/work", container, "/bin/sh", "-c", command,
                seconds=COMMAND_SECONDS, limit=OUTPUT_BYTES,
            )
            await _require("pause", container)
        except TimeoutError:
            await _require("rm", "--force", container)
            raise WorkspaceError("Command exceeded 10 seconds. Temporary workspace reset.") from None
        except _OutputLimit as exc:
            await _require("rm", "--force", container)
            return {"exit_code": None, "output": exc.prefix.decode(errors="replace"),
                    "truncated": True, "reset": True}
        except BaseException:
            # Killing the Docker client alone does not terminate container processes.
            await _require("rm", "--force", container)
            raise
        return {"exit_code": code, "output": data.decode(errors="replace"),
                "truncated": False, "reset": False}
