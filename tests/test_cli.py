from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from delegation_board.cli import load_json_input, main
from delegation_board.config import BOARD_ENV, CONFIG_ENV, PERSON_ENV

BASE = "a" * 40
RESULT = "b" * 40


class CliTestCase(unittest.TestCase):
    def setUp(self):
        (ROOT / "work").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="delegation-cli-中文-", dir=ROOT / "work")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.board = self.root / "共享 board"
        self.config = self.root / "本机配置" / "config.json"
        self.business = self.root / "业务仓库"
        self.business.mkdir()

    def invoke(self, *arguments, stdin="", expected=0, json_output=True):
        argv = list(arguments)
        if "--config" not in argv:
            argv.extend(["--config", str(self.config)])
        if json_output and "--json" not in argv:
            argv.append("--json")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(argv)
        self.assertEqual(code, expected, stdout.getvalue() + stderr.getvalue())
        if json_output:
            payload = json.loads(stdout.getvalue())
            self.assertEqual(payload["ok"], expected == 0)
            return payload
        return {"stdout": stdout.getvalue(), "stderr": stderr.getvalue()}

    def register(self, name):
        return self.invoke("person", "register", name)["data"]["person"]

    def publish_input(self, repository_id, worker_id):
        return {
            "title": "中文委托：修复解析器",
            "repository_id": repository_id,
            "base_revision": BASE,
            "visibility": "directed",
            "invitee_ids": [worker_id],
            "spec": {
                "goal": "修复指定输入的解析错误",
                "context": "多行上下文\n第二行",
                "acceptance_criteria": ["中文样例通过"],
                "validation_requirements": ["运行解析测试"],
            },
        }

    def test_full_cli_lifecycle_inbox_and_markdown(self):
        initialized = self.invoke("init", str(self.board), "--name", "测试协调仓")["data"]
        self.assertEqual(Path(initialized["config_path"]), self.config.resolve())
        owner = self.register("发布人")
        worker = self.register("接单人")
        other = self.register("另一位同学")
        repository = self.invoke("repo", "register", "业务仓库", "--url", "https://example.invalid/repo.git")[
            "data"
        ]["repository"]

        configured = self.invoke(
            "config",
            "set",
            "--person-id",
            owner["person_id"],
            "--repository",
            f"{repository['repository_id']}={self.business}",
        )["data"]["config"]
        self.assertEqual(configured["person_id"], owner["person_id"])
        self.assertEqual(configured["repository_paths"][repository["repository_id"]], str(self.business.resolve()))

        published = self.invoke(
            "publish",
            "-",
            "--person",
            owner["person_id"],
            stdin="\ufeff" + json.dumps(self.publish_input(repository["repository_id"], worker["person_id"]), ensure_ascii=False),
        )["data"]["commission"]
        commission_id = published["commission_id"]
        self.assertEqual(published["spec"]["context"], "多行上下文\n第二行")

        first_inbox = self.invoke("inbox", "--person", worker["person_id"])["data"]
        self.assertEqual(first_inbox["count"], 1)
        self.assertEqual(first_inbox["items"][0]["action"], "invitation")
        self.assertEqual(self.invoke("inbox", "--person", worker["person_id"])["data"]["count"], 1)
        marked = self.invoke("mark-read", "--all", "--person", worker["person_id"])["data"]
        self.assertEqual(marked, {"marked": 1, "total_seen": 1})
        self.assertEqual(self.invoke("inbox", "--person", worker["person_id"])["data"]["count"], 0)
        self.assertEqual(
            self.invoke("mark-read", "--all", "--person", worker["person_id"])["data"],
            {"marked": 0, "total_seen": 1},
        )

        self.invoke("claim", commission_id, "--person", worker["person_id"])
        duplicate = self.invoke("claim", commission_id, "--person", other["person_id"], expected=1)
        self.assertEqual(duplicate["error"]["code"], "already_claimed")
        self.invoke("progress", commission_id, "已经复现，开始修复", "--person", worker["person_id"])
        submitted = self.invoke(
            "submit",
            commission_id,
            "-",
            "--person",
            worker["person_id"],
            stdin=json.dumps(
                {
                    "summary": "修复完成",
                    "result_revision": RESULT,
                    "artifacts": [{"label": "回归用例", "uri": "tests/中文_case.json"}],
                    "checks": [{"name": "解析测试", "status": "passed", "details": "12 项通过"}],
                },
                ensure_ascii=False,
            ),
        )["data"]["commission"]
        delivery_id = submitted["current_delivery_id"]

        review = self.invoke("inbox", "--person", owner["person_id"])["data"]
        self.assertEqual([item["action"] for item in review["items"]], ["review"])
        approved = self.invoke("approve", commission_id, delivery_id, "--note", "验收通过")["data"]["commission"]
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["approved_delivery_id"], delivery_id)
        self.assertEqual(self.invoke("list", "published")["data"]["count"], 1)
        self.assertEqual(self.invoke("list", "mine", "--person", worker["person_id"])["data"]["count"], 1)
        shown = self.invoke("show", commission_id)["data"]["commission"]
        self.assertEqual(shown["deliveries"][0]["artifacts"][0]["uri"], "tests/中文_case.json")
        plain = self.invoke("show", commission_id, json_output=False)
        self.assertEqual(json.loads(plain["stdout"]), shown)

        output = self.root / "看板.md"
        self.invoke("render", "--output", str(output))
        self.assertIn("中文委托：修复解析器", output.read_text(encoding="utf-8"))
        self.assertTrue(self.invoke("validate")["data"]["valid"])

    def test_timing_views_and_extension(self):
        self.invoke("init", str(self.board), "--name", "续期测试")
        owner = self.register("发布人")["person_id"]
        worker = self.register("接单人")["person_id"]
        self.invoke("config", "set", "--person-id", owner)
        repo = self.invoke("repo", "register", "资料")["data"]["repository"]["repository_id"]
        form = self.publish_input(repo, worker)
        form["spec"]["timing"] = {
            "claim_by": "2099-01-01T00:00:00Z", "due_at": "2099-01-12T00:00:00Z", "idle_days": 3,
        }
        record = self.invoke("publish", "-", stdin=json.dumps(form))["data"]["commission"]
        cid = record["commission_id"]
        self.invoke("extend", cid, expected=1)
        due = "2099-02-01T00:00:00Z"
        denied = self.invoke("extend", cid, "--person", worker, "--due-at", due, expected=1)
        self.assertEqual(denied["error"]["code"], "not_requester")
        extended = self.invoke("extend", cid, "--claim-by", "2099-01-02T08:00:00+08:00", "--due-at", due)
        self.assertEqual(extended["data"]["commission"]["revision"], 2)
        shown = self.invoke("show", cid)["data"]
        self.assertEqual(shown["commission"]["spec"], record["spec"])
        timing = shown["timing"]
        self.assertEqual(timing["claim_by"], "2099-01-02T00:00:00Z")
        self.assertEqual(timing["due_at"], due)
        self.assertTrue(timing["label"])
        for args in (("list", "published"), ("show", cid)):
            self.assertIn(timing["label"], self.invoke(*args, json_output=False)["stdout"])
        self.assertEqual(self.invoke("list", "attention")["data"]["count"], 0)
        with patch("delegation_board.service.utc_now", return_value=timing["claim_by"]):
            reminders = self.invoke("inbox")["data"]["items"]
            self.assertEqual([item["action"] for item in reminders], ["claim_expired"])
            self.assertIn(reminders[0]["event"]["note"], self.invoke("inbox", json_output=False)["stdout"])
            self.invoke("mark-read", "--all")
            self.assertEqual(self.invoke("inbox")["data"]["count"], 0)
            self.assertEqual(self.invoke("list", "attention")["data"]["count"], 1)
            self.invoke("claim", cid, "--person", worker, expected=1)

    def test_environment_overrides_and_json_errors(self):
        self.invoke("init", str(self.board), "--name", "环境测试")
        owner = self.register("默认人员")
        worker = self.register("环境人员")
        alternate_board = self.root / "另一个协调仓"
        environment = {
            CONFIG_ENV: str(self.config),
            BOARD_ENV: str(alternate_board),
            PERSON_ENV: worker["person_id"],
        }
        with patch("os.environ", {**os.environ, **environment}):
            shown = self.invoke("config", "show")["data"]
        self.assertEqual(shown["effective"]["board_path"], str(alternate_board.resolve()))
        self.assertEqual(shown["effective"]["person_id"], worker["person_id"])
        self.assertNotEqual(shown["effective"]["person_id"], owner["person_id"])

        error = self.invoke("show", "not-an-id", expected=1)
        self.assertEqual(error["error"]["code"], "validation")
        missing = self.invoke("show", "com_" + "0" * 32, expected=1)
        self.assertEqual(missing["error"]["code"], "not_found")
        usage = self.invoke("not-a-command", expected=2)
        self.assertEqual(usage["error"]["code"], "usage")
        invalid = self.invoke("publish", "-", stdin="{broken", expected=1)
        self.assertEqual(invalid["error"]["code"], "invalid_json")
        plain = self.invoke("show", "not-an-id", expected=1, json_output=False)
        self.assertIn("错误 [validation]", plain["stderr"])

    def test_utf8_stdin_with_bom_ignores_host_codepage(self):
        data = {"title": "跨仓库委托"}
        raw = io.BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8-sig"))
        with io.TextIOWrapper(raw, encoding="ascii") as stream, patch("sys.stdin", stream):
            self.assertEqual(load_json_input("-"), data)

    def test_render_protects_board_and_local_state(self):
        self.invoke("init", str(self.board), "--name", "导出检查")
        for target in (
            self.board / "data" / "board.json",
            self.board / "README.md",
            self.board / ".git" / "config",
            self.board / "templates" / "delivery.json",
            self.config,
            self.config.with_name("seen.json"),
        ):
            with self.subTest(target=target):
                original = target.read_bytes() if target.exists() else None
                error = self.invoke("render", "--output", str(target), expected=1)
                self.assertEqual(error["error"]["code"], "unsafe_output")
                self.assertEqual(target.read_bytes() if target.exists() else None, original)
        output = self.board / "BOARD.md"
        self.invoke("render", "--output", str(output))
        self.assertIn("AI 协作委托看板", output.read_text(encoding="utf-8"))
        self.invoke("render", "--output", str(output))

    def test_render_replaces_hardlink_without_truncating_source(self):
        self.invoke("init", str(self.board), "--name", "硬链接检查")
        original = self.config.read_bytes()
        output = self.root / "外部导出.md"
        try:
            output.hardlink_to(self.config)
        except OSError as exc:
            self.skipTest(f"测试目录不支持硬链接：{exc}")
        self.invoke("render", "--output", str(output))
        self.assertEqual(self.config.read_bytes(), original)
        self.assertIn("AI 协作委托看板", output.read_text(encoding="utf-8"))

    def test_render_refuses_symlink(self):
        self.invoke("init", str(self.board), "--name", "符号链接检查")
        output = self.root / "链接.md"
        original = self.root / "外部内容.txt"
        original.write_text("保留", encoding="utf-8")
        try:
            output.symlink_to(original)
        except OSError as exc:
            self.skipTest(f"测试目录不支持符号链接：{exc}")
        error = self.invoke("render", "--output", str(output), expected=1)
        self.assertEqual(error["error"]["code"], "unsafe_output")
        self.assertEqual(original.read_text(encoding="utf-8"), "保留")

    def test_pull_only_is_explicit_and_does_not_commit_offline(self):
        self.invoke("init", str(self.board), "--name", "仅本机", "--git")
        self.invoke("sync", "--pull", expected=2)
        error = self.invoke("sync", "--pull-only", expected=1)
        self.assertEqual(error["error"]["code"], "no_upstream")
        self.assertFalse((self.board / ".git" / "index").exists())

    def test_mcp_config_is_copyable_and_does_not_edit_clients(self):
        self.invoke("init", str(self.board), "--name", "MCP 配置")
        owner = self.register("配置人员")
        self.invoke("config", "set", "--person-id", owner["person_id"])
        snippet = self.invoke("mcp-config")["data"]["config"]
        server = snippet["mcpServers"]["ai-delegation"]
        self.assertEqual(server["command"], str(Path(sys.executable).absolute()))
        self.assertIn(str(self.board.resolve()), server["args"])
        self.assertIn(owner["person_id"], server["args"])
        self.assertEqual(server["env"]["PYTHONUTF8"], "1")
        self.assertNotIn("--allow-sync", server["args"])
        enabled = self.invoke("mcp-config", "--allow-sync")["data"]["config"]
        self.assertEqual(enabled["mcpServers"]["ai-delegation"]["args"], server["args"] + ["--allow-sync"])
        self.invoke("mcp-config", "--allow", expected=2)
        plain = self.invoke("mcp-config", json_output=False)
        self.assertEqual(json.loads(plain["stdout"]), snippet)

    def test_mcp_config_keeps_venv_executable_path(self):
        self.invoke("init", str(self.board), "--name", "MCP 虚拟环境")
        executable = self.root / "venv" / "bin" / "python"
        real_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            if path == executable:
                return self.root / "system" / "python"
            return real_resolve(path, *args, **kwargs)

        with patch("sys.executable", str(executable)), patch.object(Path, "resolve", resolve):
            snippet = self.invoke("mcp-config")["data"]["config"]
        self.assertEqual(snippet["mcpServers"]["ai-delegation"]["command"], str(executable))

    def test_python_module_entrypoint(self):
        self.invoke("init", str(self.board), "--name", "入口测试")
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(SRC)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [sys.executable, "-m", "delegation_board", "validate", "--config", str(self.config), "--json"],
            cwd=ROOT,
            env=environment,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["valid"])


if __name__ == "__main__":
    unittest.main()
