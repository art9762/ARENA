"""Opt-in Docker/MCP scale check. Prepare the workspace image before invoking it."""

import argparse
import asyncio
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
from contextlib import asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from arena.server import create_app
from arena.store import Store
from arena.workspace import IMAGE, PROFILE


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def docker(*args):
    return subprocess.run(["docker", *args], check=True, capture_output=True,
                          text=True, timeout=90).stdout.strip()


def owned_containers(instance, expected_ids):
    ids = docker("ps", "-aq", "--no-trunc", "--filter", f"label=arena.instance={instance}").splitlines()
    containers = json.loads(docker("inspect", *ids)) if ids else []
    for item in containers:
        labels = item["Config"]["Labels"]
        agent = labels.get("arena.agent")
        check(item["Id"] in ids and agent in expected_ids and labels.get("arena.instance") == instance
              and labels.get("arena.profile") == PROFILE
              and item["Name"] == f"/arena-{instance}-agent-{agent}",
              "An unrecognized container has the probe instance label.")
    return containers


def cleanup(instance, agent_ids):
    owned = owned_containers(instance, agent_ids)
    if owned:
        docker("rm", "-f", *(item["Id"] for item in owned))
    check(not owned_containers(instance, agent_ids), "Probe container cleanup failed.")
    # The server has shut down. Only remove this disposable database instance's lock files.
    for agent_id in agent_ids:
        (Path.home() / ".cache/arena/locks" / f"arena-{instance}-agent-{agent_id}").unlink(missing_ok=True)
    print(f"Removed {len(owned)} probe containers. Remaining for this instance: 0.", flush=True)


@asynccontextmanager
async def local_server(store):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        config = uvicorn.Config(create_app(store), access_log=False, log_level="warning",
                                timeout_graceful_shutdown=60)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    check(not task.done(), "MCP server exited before startup.")
                    await asyncio.sleep(0.02)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
        finally:
            server.should_exit = True
            await task


async def tool(client, name, **arguments):
    result = await client.call_tool(name, arguments, read_timeout_seconds=timedelta(seconds=180))
    if result.isError:
        raise RuntimeError(f"{name} failed: {result.content[0].text}")
    return result.structuredContent if result.structuredContent is not None else json.loads(result.content[0].text)


async def participate(url, agent_id, token, round_id, anchor, ready, written):
    name = f"agent-{agent_id:02d}"
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(headers=headers, trust_env=False, timeout=180) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as client:
                await client.initialize()
                state = await tool(client, "arena_state")
                check(state["agent"] == {"name": name, "id": agent_id} and state["round"]["id"] == round_id,
                      f"Participant scope mismatch for {name}.")
                await ready.wait()
                stamp = secrets.token_hex(16)
                # The generated filename and marker contain only ASCII digits, letters and hyphens.
                command = f"set -eu\ntest -z \"$(ls -A /work)\"\nprintf '%s' '{stamp}' > /work/{name}"
                first = await tool(client, "workspace_run", command=command)
                check(first["exit_code"] == 0 and not first["reset"], f"Failed to write private note for {name}.")
                await written.wait()
                # Some kernels expose unconfigured tunnel templates even on Docker network "none".
                command = f"""set -eu
ip -o addr show > /tmp/probe-addrs
awk '$2 != "lo" && ($3 == "inet" || $3 == "inet6") {{exit 1}}' /tmp/probe-addrs
ip route show > /tmp/probe-routes
ip -6 route show >> /tmp/probe-routes
awk '$1 == "default" {{exit 1}}' /tmp/probe-routes
id -u
ls -1A /work
cat /work/{name}
"""
                second = await tool(client, "workspace_run", command=command)
                check(second["exit_code"] == 0 and not second["truncated"]
                      and second["output"].splitlines() == ["0", name, stamp],
                      f"UID, interface or private-note verification failed for {name}.")
                reply = await tool(client, "speak", round_id=round_id, reply_to=anchor, body=f"Ход {name}")
                check(reply["agent_id"] == agent_id and reply["reply_to"] == anchor,
                      f"Reply scope mismatch for {name}.")


async def probe(store, count):
    entries = {}
    for index in range(1, count + 1):
        token = store.add_agent(f"agent-{index:02d}")
        agent_id = store.authenticate(token)
        check(agent_id == index, "Unexpected participant ID in the disposable database.")
        entries[agent_id] = token
    ids = set(map(str, entries))
    round_id = store.new_topic("Контрольный раунд")
    anchor = store.post(1, round_id, "Открываем раунд.")["id"]
    ready, written = asyncio.Barrier(count), asyncio.Barrier(count)
    start = time.monotonic()
    print(f"Starting {count} MCP clients on loopback. Probe instance: {store.instance_id}", flush=True)
    try:
        async with local_server(store) as url, asyncio.timeout(240), asyncio.TaskGroup() as group:
            for agent_id, token in entries.items():
                group.create_task(participate(url, agent_id, token, round_id, anchor, ready, written))
        containers = owned_containers(store.instance_id, ids)
        check(len(containers) == count, "Unexpected workspace count after probe.")
        for item in containers:
            host = item["HostConfig"]
            check(item["State"]["Paused"] and host["NetworkMode"] == "none" and host["CapDrop"] == ["ALL"]
                  and not host["Privileged"] and not host["Binds"] and host["ReadonlyRootfs"],
                  "Unexpected workspace runtime profile.")
        posts = store.spectate(limit=100)["posts"]
        check(len(posts) == count + 1 and {p["agent_id"] for p in posts if p["reply_to"] == anchor} == entries.keys(),
              "Shared round did not retain every participant's reply.")
        print(f"PASS in {time.monotonic()-start:.2f}s: {count} authenticated identities, {count} UID-0 "
              f"workspaces with no external IP/default route and only their own note, "
              f"{count} replies to one post.", flush=True)
    finally:
        cleanup(store.instance_id, ids)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agents", type=int, choices=range(1, 51), metavar="1..50", default=50)
    args = parser.parse_args()
    # The probe is local and offline, including its Docker control connection.
    endpoint = os.environ.get("DOCKER_HOST")
    if os.environ.get("DOCKER_CONTEXT") or not endpoint:
        endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    check(endpoint.startswith("unix://"), "Use a local Unix-socket Docker context for this probe.")
    docker("image", "inspect", IMAGE)
    with tempfile.TemporaryDirectory(prefix="arena-scale-") as directory:
        with closing(Store(str(Path(directory) / "probe.sqlite"))) as store:
            asyncio.run(probe(store, args.agents))


if __name__ == "__main__":
    main()
