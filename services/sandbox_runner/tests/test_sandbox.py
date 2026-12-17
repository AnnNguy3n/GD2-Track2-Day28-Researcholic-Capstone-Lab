"""Xác thực, schema, cờ của container và việc dọn dẹp. Docker được thay bằng bản giả, phần chạy thật nằm ở tests/cp5."""
import unittest
from unittest.mock import MagicMock, patch

from day28_common.tests.support import METRICS

import requests
from docker.errors import APIError
from fastapi.testclient import TestClient

from sandbox_runner import main

client = TestClient(main.app)
GOOD = {"Authorization": f"Bearer {main.TOKEN}"}


def docker(status="exited", wait=None, logs=(b"ra", b"loi"), **state):
    fake, box = MagicMock(), MagicMock()
    fake.info.return_value = {"Runtimes": {"runc": {}}}
    fake.containers.create.return_value = box
    box.status, box.wait.side_effect = status, wait
    box.logs.side_effect = lambda stdout, stderr: logs[0] if stdout else logs[1]
    box.attrs = {"State": {"ExitCode": 0, "OOMKilled": False} | state, "HostConfig": {"Runtime": "runc"}}
    return fake, box


class Sandbox(unittest.TestCase):
    def post(self, fake=None, body=None, headers=GOOD):
        with patch.object(main, "connect", return_value=fake or docker()[0]):
            return client.post("/run", json={"code": "print(1)"} if body is None else body, headers=headers)

    def test_token(self):
        for headers in ({}, {"Authorization": "Bearer sai"}, {"Authorization": main.TOKEN}, {"Authorization": f"Bearer {METRICS}"}):
            fake, _ = docker()
            self.assertEqual(self.post(fake, headers=headers).status_code, 401)
            self.assertEqual(client.get("/probe", headers=headers).status_code, 401)
            fake.containers.create.assert_not_called()
        self.assertEqual((client.get("/metrics").status_code, client.get("/health").json()), (401, {"status": "ok"}))

    def test_caller_only_chooses_code(self):
        for body in ({}, {"code": ""}, {"code": "x" * 8001}, {"code": "a\x00b"}, {"code": 1}, {"code": "1", "image": "x"}, {"code": "1", "network": "host"}, {"code": "1", "timeout": 99}):
            self.assertEqual(self.post(body=body).status_code, 422, body)
        self.assertEqual(self.post(body={"code": "#" * 8000}).status_code, 200)

    def test_container_flags(self):
        fake, box = docker()
        self.assertEqual(set(self.post(fake).json()), {"exit_code", "timed_out", "stdout", "stderr", "oom_killed", "runtime", "seconds"})
        (image, command), flags = fake.containers.create.call_args
        self.assertEqual((image, command), (main.IMAGE, ["python", "-I", "-c", "print(1)"]))
        self.assertEqual((flags["network_mode"], flags["read_only"], flags["user"], flags["cap_drop"], flags["security_opt"]), ("none", True, "65534:65534", ["ALL"], ["no-new-privileges:true"]))
        self.assertEqual(flags["mem_limit"], flags["memswap_limit"])
        self.assertIn("noexec", flags["tmpfs"]["/tmp"])
        self.assertTrue(flags["pids_limit"] and flags["nano_cpus"])
        self.assertFalse({"volumes", "mounts", "environment", "privileged", "devices"} & set(flags))
        box.remove.assert_called_once_with(force=True, v=True)

    def test_runsc_is_preferred(self):
        fake, _ = docker()
        fake.info.return_value = {"Runtimes": {"runc": {}, "runsc": {}}}
        self.post(fake)
        self.assertEqual(fake.containers.create.call_args[1]["runtime"], "runsc")

    def test_timeout_kills_and_removes(self):
        for error in (requests.ReadTimeout, requests.ConnectionError):
            fake, box = docker("running", wait=[error(), None], ExitCode=0)
            result = self.post(fake).json()
            self.assertEqual((result["exit_code"], result["timed_out"]), (137, True))
            box.kill.assert_called_once()
            box.remove.assert_called_once()

    def test_oom_is_read_before_removal(self):
        fake, box = docker(ExitCode=137, OOMKilled=True)
        box.remove.side_effect = lambda **_: box.attrs["State"].update(OOMKilled=False)
        result = self.post(fake).json()
        self.assertEqual((result["oom_killed"], result["timed_out"], result["exit_code"]), (True, False, 137))

    def test_output_is_cut(self):
        result = self.post(docker(logs=(b"dau" + b"a" * 9000, "ệ".encode() * 9000 + b"ValueError: cuoi"))[0]).json()
        self.assertEqual((len(result["stdout"]), len(result["stderr"])), (4000, 2000))
        self.assertTrue(result["stdout"].startswith("dau") and result["stderr"].endswith("ValueError: cuoi"))

    def test_docker_failure_is_503_and_still_cleans(self):
        fake, box = docker()
        box.start.side_effect = APIError("http://dia-chi-noi-bo")
        response = self.post(fake)
        self.assertEqual((response.status_code, "noi-bo" in response.text), (503, False))
        box.remove.assert_called_once()
        for _ in range(main.PARALLEL + 1):  # chỗ chạy phải được trả lại sau mỗi lần lỗi
            self.assertEqual(self.post(docker()[0]).status_code, 200)


if __name__ == "__main__":
    unittest.main()
