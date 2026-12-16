"""Isolated end-to-end tests for scripts/update_pi.sh failure handling and exit codes."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
UPDATE_PI_SRC = REPO_ROOT / "scripts" / "update_pi.sh"
PIPELINE_NOTIFY_SRC = REPO_ROOT / "scripts" / "pipeline_notify.py"
LOOPBACK_HOST = "127.0.0.1"
HEALTH_PATH = "/api/v1/notify/health"


def loopback_url(port: str = "8000", path: str = HEALTH_PATH) -> str:
    return f"http://{LOOPBACK_HOST}:{port}{path}"


STUB_GIT = textwrap.dedent(
    """\
    import json
    import os
    from pathlib import Path
    import sys

    state_dir = Path(os.environ["FAKE_STATE_DIR"])
    config = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
    args = sys.argv[1:]
    with (state_dir / "calls.jsonl").open("a", encoding="utf-8") as fp:
        fp.write(json.dumps({"tool": "git", "argv": args}, ensure_ascii=False) + "\\n")

    if args == ["pull"]:
        sys.exit(int(config.get("git_pull_rc", 0)))
    if args == ["rev-parse", "--short", "HEAD"]:
        rev = config.get("git_rev", "abc1234")
        if rev is None:
            sys.exit(128)
        print(rev)
        sys.exit(0)
    print(f"Unexpected git invocation: {args}", file=sys.stderr)
    sys.exit(99)
    """
)

STUB_SUDO = textwrap.dedent(
    """\
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys

    state_dir = Path(os.environ["FAKE_STATE_DIR"])
    config = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
    args = sys.argv[1:]
    with (state_dir / "calls.jsonl").open("a", encoding="utf-8") as fp:
        fp.write(json.dumps({"tool": "sudo", "argv": args}, ensure_ascii=False) + "\\n")

    sudo_rc = int(config.get("sudo_rc", 0))
    if sudo_rc != 0:
        sys.exit(sudo_rc)
    if not args:
        sys.exit(99)
    cmd = Path(os.environ["FAKE_BIN_DIR"]) / args[0]
    if not cmd.exists():
        print(f"Blocked non-stub sudo target: {args[0]}", file=sys.stderr)
        sys.exit(98)
    completed = subprocess.run([str(cmd), *args[1:]], env=os.environ)
    sys.exit(completed.returncode)
    """
)

STUB_SYSTEMCTL = textwrap.dedent(
    """\
    import json
    import os
    from pathlib import Path
    import sys

    state_dir = Path(os.environ["FAKE_STATE_DIR"])
    config = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
    args = sys.argv[1:]
    with (state_dir / "calls.jsonl").open("a", encoding="utf-8") as fp:
        fp.write(json.dumps({"tool": "systemctl", "argv": args}, ensure_ascii=False) + "\\n")

    action = args[0] if args else ""
    rc_map = config.get("systemctl_rc", {})
    sys.exit(int(rc_map.get(action, 0)))
    """
)

STUB_PIP = textwrap.dedent(
    """\
    import json
    import os
    from pathlib import Path
    import sys

    state_dir = Path(os.environ["FAKE_STATE_DIR"])
    config = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
    args = sys.argv[1:]
    with (state_dir / "calls.jsonl").open("a", encoding="utf-8") as fp:
        fp.write(json.dumps({"tool": "pip", "argv": args}, ensure_ascii=False) + "\\n")
    sys.exit(int(config.get("pip_rc", 0)))
    """
)

STUB_PYTHON = textwrap.dedent(
    """\
    import http.client
    import io
    import json
    import os
    from pathlib import Path
    import runpy
    import shutil
    import stat
    import sys
    import time
    import urllib.request

    state_dir = Path(os.environ["FAKE_STATE_DIR"])
    repo_dir = Path(os.environ["FAKE_REPO_DIR"])
    fake_bin_dir = Path(os.environ["FAKE_BIN_DIR"])
    invoked_as = os.environ.get("FAKE_INVOKED_AS", "python3")
    config = json.loads((state_dir / "config.json").read_text(encoding="utf-8"))
    args = sys.argv[1:]

    def log_call(entry):
        with (state_dir / "calls.jsonl").open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\\n")

    def log_jsonl(name, entry):
        with (state_dir / name).open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\\n")

    if len(args) >= 3 and args[0] == "-m" and args[1] == "venv":
        log_call({"tool": "venv", "python": invoked_as, "argv": args})
        venv_rc = int(config.get("venv_rc", 0))
        if venv_rc != 0:
            sys.exit(venv_rc)
        venv_bin = repo_dir / args[2] / "bin"
        venv_bin.mkdir(parents=True, exist_ok=True)
        for name in ("python", "python3", "pip", "pip3"):
            dst = venv_bin / name
            if name.startswith("python"):
                dst.write_text(
                    "#!/bin/sh\\n"
                    f"FAKE_INVOKED_AS=.venv/bin/{name} exec '{sys.executable}' '{state_dir / '_stub_python.py'}' \\"$@\\"\\n",
                    encoding="utf-8",
                )
            else:
                shutil.copy2(fake_bin_dir / name, dst)
            dst.chmod(dst.stat().st_mode | stat.S_IXUSR)
        activate = venv_bin / "activate"
        activate.write_text(
            f'VIRTUAL_ENV="{repo_dir / args[2]}"\\n'
            'export VIRTUAL_ENV\\n'
            'PATH="$VIRTUAL_ENV/bin:$PATH"\\n'
            'export PATH\\n',
            encoding="utf-8",
        )
        sys.exit(0)

    if len(args) >= 2 and args[0] == "-m" and args[1] == "pip":
        log_call({"tool": "pip", "python": invoked_as, "argv": args})
        sys.exit(int(config.get("pip_rc", 0)))

    if args and args[0] == "backend/seed_data.py":
        log_call({"tool": "seed_data", "python": invoked_as, "argv": args})
        sys.exit(int(config.get("seed_rc", 0)))

    if args and args[0] == "scripts/pipeline_notify.py":
        log_call({"tool": "notify", "python": invoked_as, "argv": args})
        bark_mode = config.get("bark_mode", "ok")

        class FakeHTTPResponse:
            def __init__(self, status, body):
                self.status = status
                self._body = body

            def read(self, _limit=None):
                return self._body

        class FakeHTTPSConnection:
            def __init__(self, host, port=None, timeout=None):
                self.host = host
                self.port = port
                self.timeout = timeout

            def request(self, method, path, body=None, headers=None):
                payload = json.loads(body.decode("utf-8")) if body else None
                log_jsonl(
                    "bark_log.jsonl",
                    {
                        "host": self.host,
                        "port": self.port,
                        "timeout": self.timeout,
                        "method": method,
                        "path": path,
                        "payload": payload,
                    },
                )
                if bark_mode == "timeout":
                    raise TimeoutError(
                        f"Bark timeout for {payload.get('device_key', '') if isinstance(payload, dict) else ''}"
                    )

            def getresponse(self):
                if bark_mode == "http_error":
                    return FakeHTTPResponse(502, b'{"code":502}')
                return FakeHTTPResponse(200, b'{"code":200}')

            def close(self):
                return None

        orig_conn = http.client.HTTPSConnection
        orig_argv = sys.argv
        http.client.HTTPSConnection = FakeHTTPSConnection
        sys.argv = args
        try:
            runpy.run_path(str(repo_dir / "scripts/pipeline_notify.py"), run_name="__main__")
            rc = 0
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
        finally:
            http.client.HTTPSConnection = orig_conn
            sys.argv = orig_argv
        sys.exit(rc)

    if args == ["-"]:
        log_call({"tool": "healthcheck", "python": invoked_as, "argv": args})
        script_src = sys.stdin.read()
        responses = list(config.get("health_responses", [{"type": "response", "body": '{"channels": ["bark"]}'}]))
        attempt_idx = {"value": 0}

        class FakeUrlopenResponse(io.BytesIO):
            def __init__(self, url, body_bytes):
                super().__init__(body_bytes)
                self._url = url

            def geturl(self):
                return self._url

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self.close()
                return False

        def fake_urlopen(url, timeout=None):
            idx = attempt_idx["value"]
            attempt_idx["value"] += 1
            spec = responses[idx] if idx < len(responses) else responses[-1]
            log_jsonl(
                "health_log.jsonl",
                {"event": "urlopen", "attempt": idx + 1, "url": url, "timeout": timeout, "spec": spec},
            )
            if spec.get("type") == "error":
                raise OSError(spec.get("message", "connection refused"))
            resp_url = spec.get("url") or url
            body = spec.get("body", "")
            return FakeUrlopenResponse(resp_url, body.encode("utf-8"))

        def fake_sleep(seconds):
            log_jsonl("health_log.jsonl", {"event": "sleep", "seconds": seconds})

        orig_urlopen = urllib.request.urlopen
        orig_sleep = time.sleep
        urllib.request.urlopen = fake_urlopen
        time.sleep = fake_sleep
        try:
            exec(compile(script_src, "<update_pi_healthcheck>", "exec"), {"__name__": "__main__"})
        finally:
            urllib.request.urlopen = orig_urlopen
            time.sleep = orig_sleep
        sys.exit(0)

    log_call({"tool": "unexpected_python", "python": invoked_as, "argv": args})
    print(f"Unexpected python invocation: {args}", file=sys.stderr)
    sys.exit(99)
    """
)


class UpdatePiScriptTests(unittest.TestCase):
    def _write_exec(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def _read_jsonl(self, path: Path) -> list[dict]:
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def run_update_script(
        self,
        *,
        with_venv: bool = True,
        config: dict | None = None,
        bark_key: str | None = "dummy-bark-key",
        port: str | None = None,
    ) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            fake_bin = root / "fake_bin"
            state_dir = root / "state"
            (repo / "scripts").mkdir(parents=True)
            (repo / "backend").mkdir(parents=True)
            fake_bin.mkdir(parents=True)
            state_dir.mkdir(parents=True)

            shutil.copy2(UPDATE_PI_SRC, repo / "scripts" / "update_pi.sh")
            shutil.copy2(PIPELINE_NOTIFY_SRC, repo / "scripts" / "pipeline_notify.py")
            (repo / "backend" / "requirements.txt").write_text("# fake requirements\n", encoding="utf-8")
            (repo / "backend" / "seed_data.py").write_text(
                "raise RuntimeError('real seed_data.py must never execute')\n",
                encoding="utf-8",
            )

            stub_files = {
                "_stub_git.py": STUB_GIT,
                "_stub_sudo.py": STUB_SUDO,
                "_stub_systemctl.py": STUB_SYSTEMCTL,
                "_stub_pip.py": STUB_PIP,
                "_stub_python.py": STUB_PYTHON,
            }
            for filename, body in stub_files.items():
                (state_dir / filename).write_text(body, encoding="utf-8")

            for name, target in (
                ("git", "_stub_git.py"),
                ("sudo", "_stub_sudo.py"),
                ("systemctl", "_stub_systemctl.py"),
                ("pip", "_stub_pip.py"),
                ("pip3", "_stub_pip.py"),
            ):
                self._write_exec(
                    fake_bin / name,
                    f"#!/bin/sh\nexec '{sys.executable}' '{state_dir / target}' \"$@\"\n",
                )

            for name in ("python", "python3"):
                self._write_exec(
                    fake_bin / name,
                    "#!/bin/sh\n"
                    f"FAKE_INVOKED_AS={name} exec '{sys.executable}' '{state_dir / '_stub_python.py'}' \"$@\"\n",
                )

            if with_venv:
                venv_bin = repo / ".venv" / "bin"
                venv_bin.mkdir(parents=True)
                for name in ("python", "python3"):
                    self._write_exec(
                        venv_bin / name,
                        "#!/bin/sh\n"
                        f"FAKE_INVOKED_AS=.venv/bin/{name} exec '{sys.executable}' '{state_dir / '_stub_python.py'}' \"$@\"\n",
                    )
                for name in ("pip", "pip3"):
                    shutil.copy2(fake_bin / name, venv_bin / name)
                (venv_bin / "activate").write_text(
                    f'VIRTUAL_ENV="{repo / ".venv"}"\n'
                    "export VIRTUAL_ENV\n"
                    'PATH="$VIRTUAL_ENV/bin:$PATH"\n'
                    "export PATH\n",
                    encoding="utf-8",
                )

            (state_dir / "config.json").write_text(
                json.dumps(config or {}, ensure_ascii=False),
                encoding="utf-8",
            )

            env = {
                "PATH": f"{fake_bin}:/usr/bin:/bin",
                "HOME": str(root),
                "FAKE_STATE_DIR": str(state_dir),
                "FAKE_REPO_DIR": str(repo),
                "FAKE_BIN_DIR": str(fake_bin),
                "BARK_BASE_URL": "https://example.org",
            }
            if bark_key is not None:
                env["BARK_DEVICE_KEY"] = bark_key
            if port is not None:
                env["PORT"] = port

            completed = subprocess.run(
                ["/bin/bash", str(repo / "scripts" / "update_pi.sh")],
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            calls = self._read_jsonl(state_dir / "calls.jsonl")
            health_events = self._read_jsonl(state_dir / "health_log.jsonl")
            bark_requests = self._read_jsonl(state_dir / "bark_log.jsonl")
            return {
                "returncode": completed.returncode,
                "stdout": completed.stdout,
                "stderr": completed.stderr,
                "calls": calls,
                "health_events": health_events,
                "bark_requests": bark_requests,
            }

    def _notify_calls(self, result: dict) -> list[dict]:
        return [c for c in result["calls"] if c["tool"] == "notify"]

    def test_success_full_flow_with_existing_venv_and_custom_port(self):
        result = self.run_update_script(
            with_venv=True,
            config={
                "git_rev": "deadbee",
                "health_responses": [{"type": "response", "body": '{"channels": ["bark"]}'}],
            },
            port="8123",
        )

        self.assertEqual(result["returncode"], 0, result["stderr"])
        self.assertIn("本机 HTTP 健康检查通过", result["stdout"])

        sequence = [(c["tool"], c["argv"]) for c in result["calls"]]
        self.assertEqual(
            sequence[:-1],
            [
                ("git", ["pull"]),
                ("pip", ["-m", "pip", "install", "-q", "-r", "backend/requirements.txt"]),
                ("seed_data", ["backend/seed_data.py", "--revoke-demo-codes"]),
                ("sudo", ["systemctl", "daemon-reload"]),
                ("systemctl", ["daemon-reload"]),
                ("sudo", ["systemctl", "restart", "pi-dashboard"]),
                ("systemctl", ["restart", "pi-dashboard"]),
                ("sudo", ["systemctl", "status", "pi-dashboard", "--no-pager"]),
                ("systemctl", ["status", "pi-dashboard", "--no-pager"]),
                ("healthcheck", ["-"]),
                ("git", ["rev-parse", "--short", "HEAD"]),
            ],
        )

        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["python"], ".venv/bin/python")
        self.assertEqual(notifies[0]["argv"][:4], ["scripts/pipeline_notify.py", "deploy", "success", "deadbee"])
        self.assertRegex(notifies[0]["argv"][4], r"^本机 HTTP 健康检查通过 · \d+s$")

        url_events = [e for e in result["health_events"] if e["event"] == "urlopen"]
        self.assertEqual(len(url_events), 1)
        self.assertEqual(url_events[0]["url"], loopback_url("8123"))
        self.assertEqual(url_events[0]["timeout"], 2)

        self.assertEqual(len(result["bark_requests"]), 1)
        payload = result["bark_requests"][0]["payload"]
        self.assertEqual(payload["title"], "Pi Portal · 树莓派部署成功")
        self.assertEqual(payload["level"], "passive")
        self.assertEqual(payload["group"], "pi-deploy")
        self.assertIn("deadbee", payload["body"])
        self.assertIn("本机 HTTP 健康检查通过", payload["body"])

    def test_success_creates_missing_venv_before_pip_install(self):
        result = self.run_update_script(with_venv=False)

        self.assertEqual(result["returncode"], 0, result["stderr"])
        tools = [c["tool"] for c in result["calls"]]
        self.assertEqual(
            tools,
            [
                "git",
                "venv",
                "pip",
                "seed_data",
                "sudo",
                "systemctl",
                "sudo",
                "systemctl",
                "sudo",
                "systemctl",
                "healthcheck",
                "git",
                "notify",
            ],
        )
        self.assertEqual(result["calls"][1]["argv"], ["-m", "venv", ".venv"])
        self.assertEqual(result["calls"][2]["python"], ".venv/bin/python3")
        self.assertEqual(self._notify_calls(result)[0]["python"], ".venv/bin/python")
        url_events = [e for e in result["health_events"] if e["event"] == "urlopen"]
        self.assertEqual(url_events[0]["url"], loopback_url("8000"))

    def test_git_pull_failure_stops_immediately_and_preserves_exit_code(self):
        result = self.run_update_script(with_venv=False, config={"git_pull_rc": 128, "git_rev": "1112223"})

        self.assertEqual(result["returncode"], 128)
        self.assertEqual([c["tool"] for c in result["calls"]], ["git", "git", "notify"])
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["python"], "python3")
        self.assertEqual(notifies[0]["argv"][:4], ["scripts/pipeline_notify.py", "deploy", "failure", "1112223"])
        self.assertRegex(notifies[0]["argv"][4], r"^拉取代码 · \d+s$")
        self.assertEqual(len(result["bark_requests"]), 1)
        self.assertEqual(result["bark_requests"][0]["payload"]["level"], "timeSensitive")

    def test_venv_creation_failure_stops_immediately(self):
        result = self.run_update_script(with_venv=False, config={"venv_rc": 17})

        self.assertEqual(result["returncode"], 17)
        self.assertEqual([c["tool"] for c in result["calls"]], ["git", "venv", "git", "notify"])
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertRegex(notifies[0]["argv"][4], r"^安装依赖 · \d+s$")

    def test_pip_install_failure_stops_immediately(self):
        result = self.run_update_script(with_venv=True, config={"pip_rc": 23})

        self.assertEqual(result["returncode"], 23)
        self.assertEqual([c["tool"] for c in result["calls"]], ["git", "pip", "git", "notify"])
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["argv"][1:3], ["deploy", "failure"])
        self.assertRegex(notifies[0]["argv"][4], r"^安装依赖 · \d+s$")

    def test_seed_migration_failure_stops_immediately(self):
        result = self.run_update_script(with_venv=True, config={"seed_rc": 31})

        self.assertEqual(result["returncode"], 31)
        self.assertEqual([c["tool"] for c in result["calls"]], ["git", "pip", "seed_data", "git", "notify"])
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["argv"][1:3], ["deploy", "failure"])
        self.assertRegex(notifies[0]["argv"][4], r"^同步数据库 · \d+s$")

    def test_systemd_daemon_reload_failure_stops_immediately(self):
        result = self.run_update_script(with_venv=True, config={"systemctl_rc": {"daemon-reload": 41}})

        self.assertEqual(result["returncode"], 41)
        self.assertEqual(
            [(c["tool"], c["argv"]) for c in result["calls"][:-2]],
            [
                ("git", ["pull"]),
                ("pip", ["-m", "pip", "install", "-q", "-r", "backend/requirements.txt"]),
                ("seed_data", ["backend/seed_data.py", "--revoke-demo-codes"]),
                ("sudo", ["systemctl", "daemon-reload"]),
                ("systemctl", ["daemon-reload"]),
            ],
        )
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertRegex(notifies[0]["argv"][4], r"^重启服务 · \d+s$")

    def test_systemd_restart_failure_stops_immediately(self):
        result = self.run_update_script(with_venv=True, config={"systemctl_rc": {"restart": 42}})

        self.assertEqual(result["returncode"], 42)
        systemctl_actions = [c["argv"][0] for c in result["calls"] if c["tool"] == "systemctl"]
        self.assertEqual(systemctl_actions, ["daemon-reload", "restart"])
        self.assertNotIn("healthcheck", [c["tool"] for c in result["calls"]])
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertRegex(notifies[0]["argv"][4], r"^重启服务 · \d+s$")

    def test_systemd_status_failure_stops_immediately(self):
        result = self.run_update_script(with_venv=True, config={"systemctl_rc": {"status": 3}})

        self.assertEqual(result["returncode"], 3)
        systemctl_actions = [c["argv"][0] for c in result["calls"] if c["tool"] == "systemctl"]
        self.assertEqual(systemctl_actions, ["daemon-reload", "restart", "status"])
        self.assertNotIn("healthcheck", [c["tool"] for c in result["calls"]])
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertRegex(notifies[0]["argv"][4], r"^重启服务 · \d+s$")

    def test_healthcheck_invalid_json_fails_after_15_attempts(self):
        result = self.run_update_script(
            config={"health_responses": [{"type": "response", "body": "{not-valid-json"}]},
        )

        self.assertEqual(result["returncode"], 1)
        self.assertIn("Portal HTTP health check failed", result["stderr"])
        self.assertNotIn("本机 HTTP 健康检查通过", result["stdout"])
        url_events = [e for e in result["health_events"] if e["event"] == "urlopen"]
        self.assertEqual(len(url_events), 15)
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["argv"][1:3], ["deploy", "failure"])
        self.assertRegex(notifies[0]["argv"][4], r"^本机 HTTP 健康检查 · \d+s$")

    def test_healthcheck_rejects_wrong_structure_and_redirect(self):
        bad_responses = [
            {"type": "response", "body": '{"ok": true}'},
            {"type": "response", "body": '{"channels": "bark"}'},
            {"type": "response", "body": '["bark"]'},
            {
                "type": "response",
                "url": loopback_url("8000", "/login"),
                "body": '{"channels": ["bark"]}',
            },
        ]
        result = self.run_update_script(config={"health_responses": bad_responses})

        self.assertEqual(result["returncode"], 1)
        url_events = [e for e in result["health_events"] if e["event"] == "urlopen"]
        self.assertEqual(len(url_events), 15)
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["argv"][1:3], ["deploy", "failure"])
        self.assertRegex(notifies[0]["argv"][4], r"^本机 HTTP 健康检查 · \d+s$")

    def test_healthcheck_retries_then_succeeds(self):
        responses = [
            {"type": "error", "message": "connection refused"},
            {"type": "response", "body": "<html>502 Bad Gateway</html>"},
            {"type": "response", "body": '{"channels": null}'},
            {
                "type": "response",
                "url": loopback_url("8000", "/redirected"),
                "body": '{"channels": ["bark"]}',
            },
            {"type": "response", "body": '{"channels": ["bark", "wxpusher"]}'},
        ]
        result = self.run_update_script(config={"health_responses": responses})

        self.assertEqual(result["returncode"], 0, result["stderr"])
        url_events = [e for e in result["health_events"] if e["event"] == "urlopen"]
        sleep_events = [e for e in result["health_events"] if e["event"] == "sleep"]
        self.assertEqual(len(url_events), 5)
        self.assertEqual(len(sleep_events), 4)
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["argv"][1:3], ["deploy", "success"])
        self.assertRegex(notifies[0]["argv"][4], r"^本机 HTTP 健康检查通过 · \d+s$")

    def test_healthcheck_persistent_connection_failure(self):
        result = self.run_update_script(
            config={"health_responses": [{"type": "error", "message": "connection refused"}]},
        )

        self.assertEqual(result["returncode"], 1)
        self.assertIn("Portal HTTP health check failed", result["stderr"])
        url_events = [e for e in result["health_events"] if e["event"] == "urlopen"]
        sleep_events = [e for e in result["health_events"] if e["event"] == "sleep"]
        self.assertEqual(len(url_events), 15)
        self.assertEqual(len(sleep_events), 15)
        notifies = self._notify_calls(result)
        self.assertEqual(len(notifies), 1)
        self.assertEqual(notifies[0]["argv"][1:3], ["deploy", "failure"])
        self.assertRegex(notifies[0]["argv"][4], r"^本机 HTTP 健康检查 · \d+s$")

    def test_bark_timeout_does_not_override_exit_code_or_leak_key(self):
        ok_res = self.run_update_script(config={"bark_mode": "timeout"}, bark_key="secret-bark-token")
        self.assertEqual(ok_res["returncode"], 0)
        self.assertIn("⚠️ Bark 推送未确认", ok_res["stderr"])
        self.assertNotIn("secret-bark-token", ok_res["stdout"])
        self.assertNotIn("secret-bark-token", ok_res["stderr"])
        self.assertEqual(len(self._notify_calls(ok_res)), 1)
        self.assertEqual(len(ok_res["bark_requests"]), 1)

        fail_res = self.run_update_script(
            config={"seed_rc": 37, "bark_mode": "timeout"},
            bark_key="secret-bark-token",
        )
        self.assertEqual(fail_res["returncode"], 37)
        self.assertIn("⚠️ Bark 推送未确认", fail_res["stderr"])
        self.assertNotIn("secret-bark-token", fail_res["stdout"])
        self.assertNotIn("secret-bark-token", fail_res["stderr"])
        self.assertEqual(len(self._notify_calls(fail_res)), 1)
        self.assertEqual(len(fail_res["bark_requests"]), 1)

    def test_missing_bark_key_does_not_override_exit_code(self):
        ok_res = self.run_update_script(bark_key=None)
        self.assertEqual(ok_res["returncode"], 0)
        self.assertIn("BARK_DEVICE_KEY is missing", ok_res["stderr"])
        self.assertIn("⚠️ Bark 推送未确认", ok_res["stderr"])
        self.assertEqual(len(self._notify_calls(ok_res)), 1)
        self.assertEqual(len(ok_res["bark_requests"]), 0)

        fail_res = self.run_update_script(config={"git_pull_rc": 128}, bark_key="")
        self.assertEqual(fail_res["returncode"], 128)
        self.assertIn("BARK_DEVICE_KEY is missing", fail_res["stderr"])
        self.assertIn("⚠️ Bark 推送未确认", fail_res["stderr"])
        self.assertEqual(len(self._notify_calls(fail_res)), 1)
        self.assertEqual(len(fail_res["bark_requests"]), 0)


if __name__ == "__main__":
    unittest.main()
