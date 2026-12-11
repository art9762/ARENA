import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from arena import workspace as ws


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(Path, "home", return_value=Path(root)))
        self.name, self.labels = ws._identity(2, "season-1")
        self.cid = "a" * 64

    async def test_shell_runs_only_after_selecting_owned_id(self):
        inspect = self.enterContext(patch.object(ws, "_inspect", new_callable=AsyncMock))
        inspect.side_effect = [None, (self.cid, "created")]
        require = self.enterContext(patch.object(ws, "_require", new_callable=AsyncMock))
        docker = self.enterContext(patch.object(ws, "_docker", new_callable=AsyncMock))
        docker.return_value = 7, b"one\ntwo\n"
        command = "printf '%s\\n' one two"
        result = await ws.run_workspace(2, command, instance="season-1")
        self.assertEqual(result, dict(exit_code=7, output="one\ntwo\n", truncated=False, reset=False))
        args = require.await_args_list[0].args
        for required in ("--network=none", "--cap-drop=ALL", "--read-only", "--user=0:0",
                         "--security-opt=no-new-privileges", "--pids-limit=32", "--memory=64m",
                         "--log-driver=none", ws.IMAGE):
            self.assertIn(required, args)
        self.assertNotIn(command, args)
        self.assertEqual(require.await_args_list[1].args, ("start", self.cid))
        self.assertEqual(docker.await_args.args, (
            "exec", "--user=0:0", "--workdir=/work", self.cid, "/bin/sh", "-c", command))
        self.assertEqual(require.await_args_list[-1].args, ("pause", self.cid))

    async def test_timeout_cancellation_and_excess_output_clean_up(self):
        self.enterContext(patch.object(ws, "_inspect", new_callable=AsyncMock, return_value=(self.cid, "paused")))
        require = self.enterContext(patch.object(ws, "_require", new_callable=AsyncMock))
        docker = self.enterContext(patch.object(ws, "_docker", new_callable=AsyncMock))
        for failure in (TimeoutError(), asyncio.CancelledError(), ws._OutputLimit(b"preview")):
            with self.subTest(type=type(failure).__name__):
                docker.side_effect = failure
                if isinstance(failure, ws._OutputLimit):
                    result = await ws.run_workspace(2, "pwd", instance="season-1")
                    self.assertTrue(result["reset"])
                    self.assertTrue(result["truncated"])
                    self.assertEqual(result["output"], "preview")
                else:
                    with self.assertRaises((ws.WorkspaceError, asyncio.CancelledError)):
                        await ws.run_workspace(2, "pwd", instance="season-1")
                require.assert_awaited_with("rm", "--force", self.cid)

    async def test_identity_and_command_validation_precede_engine(self):
        docker = self.enterContext(patch.object(ws, "_docker", new_callable=AsyncMock))
        for agent, instance, command in [
            (0, "local", "pwd"), (True, "local", "pwd"), (2, "../local", "pwd"),
            (2, "local", "\x00"), (2, "local", "Я" * 4097),
        ]:
            with self.assertRaises(ValueError):
                await ws.run_workspace(agent, command, instance=instance)
        docker.assert_not_awaited()

    async def test_lock_rejects_parallel_calls_for_same_agent_only(self):
        with ws._exclusive(self.name):
            with self.assertRaisesRegex(ws.WorkspaceError, "in progress"):
                await ws.run_workspace(2, "pwd", instance="season-1")
            with ws._exclusive(ws._identity(3, "season-1")[0]):
                pass
        with ws._exclusive(self.name):
            pass

    async def test_foreign_container_cannot_be_executed_or_deleted(self):
        payload = [{"Config": {"Labels": {}}, "HostConfig": {}, "State": {"Status": "paused"}}]
        docker = self.enterContext(patch.object(ws, "_docker", new_callable=AsyncMock))
        docker.return_value = 0, json.dumps(payload).encode()
        with self.assertRaises(ws.WorkspaceError):
            await ws.remove_workspace(2, instance="season-1")
        with self.assertRaises(ws.WorkspaceError):
            await ws.run_workspace(2, "pwd", instance="season-1")
        self.assertTrue(all(call.args == ("container", "inspect", self.name) for call in docker.await_args_list))

    async def test_unexpected_environment_or_weakened_limits_block_reuse(self):
        host = {
            "NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"], "CapAdd": [],
            "Privileged": False, "Binds": [], "VolumesFrom": [], "Devices": [], "PidMode": "",
            "IpcMode": "private", "Tmpfs": {"/work": "rw", "/tmp": "rw"},
            "CgroupnsMode": "private", "SecurityOpt": ["no-new-privileges"],
            "PidsLimit": 32, "NanoCpus": 250_000_000, "Memory": 64 * 1024**2,
            "MemorySwap": 64 * 1024**2, "ShmSize": 4 * 1024**2, "LogConfig": {"Type": "none"},
        }
        config = {"Labels": self.labels, "Image": ws.IMAGE, "User": "0:0", "Env": ["HOME=/work"]}
        item = {"HostConfig": host, "Config": config, "Id": self.cid,
                "Mounts": [], "State": {"Status": "paused"}}
        docker = self.enterContext(patch.object(ws, "_docker", new_callable=AsyncMock))
        docker.side_effect = lambda *args, **kwargs: (0, json.dumps([item]).encode())
        self.assertEqual(await ws._inspect(self.name, self.labels), (self.cid, "paused"))
        for location, change in [(config, {"Env": ["HTTP_PROXY=http://fixture"]}),
                                 (host, {"NanoCpus": 0}), (host, {"Binds": ["/fixture:/fixture"]})]:
            with patch.dict(location, change), self.assertRaises(ws.WorkspaceError):
                await ws._inspect(self.name, self.labels)

    async def test_output_reader_and_deadline_using_local_fixture(self):
        spawn = asyncio.create_subprocess_exec

        async def fixture(executable, *args, **kwargs):
            self.assertEqual(executable, "docker")
            source = ("import sys,time; time.sleep(float(sys.argv[1])); "
                      "sys.stdout.buffer.write(b'x' * int(sys.argv[2]) + b'\\n')")
            return await spawn(sys.executable, "-c", source, *args, **kwargs)

        self.enterContext(patch.object(asyncio, "create_subprocess_exec", fixture))
        self.assertEqual(await ws._docker("0", "1"), (0, b"x\n"))
        with self.assertRaises(ws._OutputLimit) as caught:
            await ws._docker("0", "1000000", limit=20)
        self.assertEqual(caught.exception.prefix, b"x" * 20)
        with self.assertRaises(TimeoutError):
            await ws._docker("10", "0", seconds=0.1)


if __name__ == "__main__":
    unittest.main()
