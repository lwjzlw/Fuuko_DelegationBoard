from __future__ import annotations

from contextlib import asynccontextmanager, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from delegation_board.cli import main as cli_main
from delegation_board.config import LocalConfig
from delegation_board.mw_plugin import SPECS
from delegation_board.service import BoardService
from delegation_board.storage import BoardStore

BASE = "d" * 40
RESULT = "e" * 40
MCP_AVAILABLE = importlib.util.find_spec("mcp") is not None


@unittest.skipUnless(MCP_AVAILABLE, "需要可选 mcp>=2.3,<3 依赖")
class McpStdioTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        (ROOT / "work").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="delegation-mcp-中文-", dir=ROOT / "work")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.board = self.root / "MCP board"
        self.store = BoardStore(self.board)
        self.store.initialize("MCP 测试仓")
        setup = BoardService(self.store)
        self.owner = setup.register_person("MCP 发布人")["person_id"]
        self.worker = setup.register_person("MCP 接单人")["person_id"]
        self.repository = setup.register_repository("MCP 业务仓库")["repository_id"]
        self.config = LocalConfig(self.root / "config" / "config.json")
        self.config.update(board_path=str(self.board), person_id=self.owner)

    @asynccontextmanager
    async def session(self, person_id: str, *, allow_sync=False):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        argv = [
            "mcp-config", "--json", "--config", str(self.config.path),
            "--board", str(self.board), "--person", person_id,
        ]
        if allow_sync:
            argv.append("--allow-sync")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            result = cli_main(argv)
        self.assertEqual(result, 0, stdout.getvalue())
        server = json.loads(stdout.getvalue())["data"]["config"]["mcpServers"]["ai-delegation"]
        environment = {**os.environ, **server["env"]}
        environment["PYTHONPATH"] = str(SRC)
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        parameters = StdioServerParameters(
            command=server["command"],
            args=server["args"],
            env=environment,
            cwd=ROOT,
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=30) as session:
                await session.initialize()
                yield session

    async def call(self, session, name: str, arguments=None) -> dict:
        result = await session.call_tool(name, arguments or {})
        payload = result.model_dump(by_alias=True)
        structured = payload.get("structuredContent")
        self.assertIsInstance(structured, dict, payload)
        self.assertFalse(payload.get("isError", False), payload)
        return structured

    async def test_sync_opt_in_uses_generated_configuration(self):
        def git(*args):
            return subprocess.run(
                ["git", "-C", str(self.board), *args], capture_output=True, check=True, timeout=15
            )

        git("init", "--initial-branch=main")
        git("config", "user.name", "Delegation Test")
        git("config", "user.email", "delegation@example.invalid")
        async with self.session(self.owner) as session:
            blocked = await self.call(session, "delegation_sync")
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error"]["code"], "sync_disabled")
            self.assertEqual(git("branch", "--list").stdout, b"")
        async with self.session(self.owner, allow_sync=True) as session:
            result = await self.call(session, "delegation_sync", {"pull_only": True})
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "no_upstream")
            self.assertEqual(git("branch", "--list").stdout, b"")
            local = await self.call(session, "delegation_sync")
            self.assertTrue(local["data"]["committed"])
            self.assertFalse(local["data"]["pushed"])
            self.assertEqual(git("rev-parse", "HEAD").stdout.decode().strip(), local["data"]["commit"])

    async def test_real_stdio_discovery_lifecycle_and_cli_parity(self):
        async with self.session(self.owner) as owner:
            tools = await owner.list_tools()
            names = {tool.name for tool in tools.tools}
            self.assertEqual(names, {spec["name"] for spec in SPECS["delegation_board"]})
            status = (await self.call(owner, "delegation_status"))["data"]
            self.assertEqual(status["board_id"], self.store.load_board()["board_id"])
            self.assertEqual(status["person_id"], self.owner)
            self.assertFalse(status["sync_enabled"])
            templates = (await self.call(owner, "delegation_templates"))["data"]
            self.assertEqual(templates["delivery"]["checks"][0]["status"], "not_run")
            self.assertIn("delegation_publish", names)
            self.assertIn("delegation_extend", names)
            self.assertIn("delegation_claim", names)
            self.assertIn("delegation_sync", names)
            self.assertIn("delegation_list_people", names)
            self.assertIn("delegation_list_repositories", names)
            people = await self.call(owner, "delegation_list_people")
            repositories = await self.call(owner, "delegation_list_repositories")
            self.assertEqual(people["data"], {"people": self.store.list_people()})
            self.assertEqual(repositories["data"], {"repositories": self.store.list_repositories()})
            self.assertEqual((await self.call(owner, "delegation_list"))["data"]["count"], 0)
            published = await self.call(
                owner,
                "delegation_publish",
                {
                    "data": {
                        "title": "MCP 中文委托",
                        "repository_id": self.repository,
                        "base_revision": BASE,
                        "visibility": "directed",
                        "invitee_ids": [self.worker],
                        "spec": {
                            "goal": "验证真实 stdio", "acceptance_criteria": ["完整闭环通过"],
                            "timing": {"claim_by": "2099-01-01T00:00:00Z"},
                        },
                    }
                },
            )
            self.assertTrue(published["ok"])
            commission = published["data"]["commission"]
            commission_id = commission["commission_id"]
            extension = {"commission_id": commission_id, "claim_by": "2099-02-01T00:00:00Z"}
            extended = await self.call(owner, "delegation_extend", extension)
            self.assertEqual(extended["data"]["commission"]["revision"], 2)
            attention = await self.call(owner, "delegation_list", {"view": "attention"})
            self.assertEqual(attention["data"]["count"], 0)

        async with self.session(self.worker) as worker:
            details = await self.call(worker, "delegation_get", {"commission_id": commission_id})
            self.assertEqual(details["data"]["timing"]["claim_by"], extension["claim_by"])
            inbox = await self.call(worker, "delegation_inbox")
            self.assertEqual(inbox["data"]["count"], 1)
            self.assertEqual(inbox["data"]["items"][0]["action"], "invitation")
            marked = await self.call(worker, "delegation_mark_read", {"all_events": True})
            self.assertEqual(marked["data"]["marked"], 1)
            claimed = await self.call(worker, "delegation_claim", {"commission_id": commission_id})
            self.assertEqual(claimed["data"]["commission"]["status"], "in_progress")
            denied = await self.call(
                worker,
                "delegation_approve",
                {"commission_id": commission_id, "delivery_id": "dlv_" + "0" * 32},
            )
            self.assertFalse(denied["ok"])
            self.assertEqual(denied["error"]["code"], "not_requester")
            submitted = await self.call(
                worker,
                "delegation_submit",
                {
                    "commission_id": commission_id,
                    "data": {
                        "summary": "MCP 交付完成",
                        "result_revision": RESULT,
                        "artifacts": [{"uri": "tests/中文_result.txt"}],
                        "checks": [{"name": "协议测试", "status": "passed"}],
                    },
                },
            )
            delivery_id = submitted["data"]["commission"]["current_delivery_id"]

        async with self.session(self.owner) as owner:
            review = await self.call(owner, "delegation_list", {"view": "review"})
            self.assertEqual(review["data"]["count"], 1)
            approved = await self.call(
                owner,
                "delegation_approve",
                {"commission_id": commission_id, "delivery_id": delivery_id, "note": "MCP 验收"},
            )
            self.assertEqual(approved["data"]["commission"]["status"], "approved")
            fetched = await self.call(owner, "delegation_get", {"commission_id": commission_id})
            self.assertTrue((await self.call(owner, "delegation_validate"))["data"]["valid"])

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            exit_code = cli_main(
                [
                    "show",
                    commission_id,
                    "--config",
                    str(self.config.path),
                    "--board",
                    str(self.board),
                    "--person",
                    self.owner,
                    "--json",
                ]
            )
        self.assertEqual(exit_code, 0)
        cli_record = json.loads(stdout.getvalue())["data"]["commission"]
        self.assertEqual(cli_record, fetched["data"]["commission"])


if __name__ == "__main__":
    unittest.main()
