from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from delegation_board import __version__
from delegation_board.cli import main
from delegation_board.clients import registration, render_registration
from delegation_board.config import CONFIG_ENV, LocalConfig
from delegation_board.models import DelegationError
from delegation_board.mw_plugin import SPECS, call


class ClientTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "work").mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(prefix="委托 clients-", dir=ROOT / "work")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.local = LocalConfig(self.path / "配置 1.json")
        env = {k: v for k, v in os.environ.items() if not k.startswith("AI_DELEGATE_")}
        self.enterContext(patch("os.environ", env))

    def invoke(self, *args, code=0):
        buf = StringIO()
        with redirect_stdout(buf):
            result = main(["--config", str(self.local.path), *args])
        self.assertEqual(result, code, buf.getvalue())
        return buf.getvalue()

    def test_no_board_required_for_registration_and_all_hosts_share_one_launch_spec(self):
        entry = json.loads(self.invoke("mcp-config"))["mcpServers"]["ai-delegation"]
        self.assertNotIn("--board", entry["args"])
        self.assertNotIn("--allow-sync", entry["args"])
        self.assertIn(str(self.local.path), entry["args"])
        for name in ("agy", "generic"):
            obj = json.loads(self.invoke("mcp-config", "--client", name))
            self.assertEqual(obj["mcpServers"]["ai-delegation"], entry)
        codex = tomllib.loads(self.invoke("mcp-config", "--client", "codex"))
        self.assertEqual(codex["mcp_servers"]["ai-delegation"], entry)
        dsh = json.loads(self.invoke("mcp-config", "--client", "dsh"))[0]["insert"][0]
        self.assertEqual(dsh["name"], "@deepseek-ai/dsh-mcp-client")
        self.assertEqual(dsh["config"], {"serverName": "ai-delegation", "transport": "stdio", **entry})
        self.assertFalse(self.local.path.exists())

    def test_codex_toml_escaping_and_strict_server_names(self):
        result = registration(self.local, "codex", "my_name-1")
        entry = result["config"]["mcp_servers"]["my_name-1"]
        entry["args"].append('C:\\空 格\\文"件\t\x7f')
        self.assertEqual(tomllib.loads(render_registration(result)), result["config"])
        for name in ('bad.name', '\n[a]', '"', 'a b', ''):
            with self.assertRaises(DelegationError):
                registration(self.local, "codex", name)
        with self.assertRaises(DelegationError):
            registration(self.local, "dsh", "a" * 33)

    def test_pinned_and_following_profiles(self):
        board = self.path / "board"
        person = "per_" + "a" * 32
        self.local.update(board_path=str(board), person_id=person)
        pinned = json.loads(self.invoke("mcp-config", "--client", "codex", "--json"))["data"]
        args = pinned["config"]["mcp_servers"]["ai-delegation"]["args"]
        self.assertIn(person, args)
        self.assertIn(str(board), args)
        self.assertEqual(pinned["format"], "toml")
        raw = self.invoke("mcp-config", "--client", "dsh", "--follow-config", "--allow-sync")
        follow = json.loads(raw)[0]["insert"][0]["config"]["args"]
        self.assertNotIn(person, follow)
        self.assertNotIn(str(board), follow)
        self.assertIn("--allow-sync", follow)
        self.invoke("mcp-config", "--follow-config", "--person", person, "--json", code=1)

    def test_export_creates_portable_skill_preserves_existing_files_and_omits_identity(self):
        target = self.path / "全端"
        person = "per_" + "c" * 32
        self.local.update(board_path=str(self.path / "not-shared"), person_id=person)
        answer = json.loads(self.invoke("export-clients", str(target), "--json"))["data"]
        self.assertEqual(answer["version"], __version__)
        originals = {name: (target / name).read_bytes() for name in answer["files"]}
        self.assertTrue(all(person.encode() not in content for content in originals.values()))
        self.assertTrue(all(b"not-shared" not in content for content in originals.values()))
        self.assertEqual(originals["skills/ai-delegation/SKILL.md"], originals["agy/skills/ai-delegation/SKILL.md"])
        self.assertEqual(originals["generic/mcp.json"], originals["agy/mcp_config.json"])
        self.assertNotIn(b"--allow-sync", originals["codex/config.toml"])
        self.assertEqual(json.loads(originals["agy/plugin.json"])["version"], __version__)
        error = json.loads(self.invoke("export-clients", str(target), "--json", code=1))
        self.assertEqual(error["error"]["code"], "already_exists")
        for name, original in originals.items():
            self.assertEqual((target / name).read_bytes(), original)

    def test_mw_extension_and_current_deadline(self):
        self.invoke("init", str(self.path / "board"), "--name", "时效测试", "--json")
        setup = self.local.service()
        owner = setup.register_person("发布人")["person_id"]
        repo = setup.register_repository("资料")["repository_id"]
        self.local.update(person_id=owner)
        record = self.local.service().publish({
            "title": "审阅", "repository_id": repo, "base_revision": "a" * 40,
            "spec": {"goal": "审阅", "acceptance_criteria": ["列明问题"], "timing": {"due_at": "2099-01-01T00:00:00Z"}},
        })
        native = SimpleNamespace(mode="full")
        args = {"commission_id": record["commission_id"]}
        due = "2099-02-01T00:00:00Z"
        with patch.dict(os.environ, {CONFIG_ENV: str(self.local.path)}):
            result = call(native, "delegation_extend", {**args, "due_at": due})
            self.assertEqual(result["commission"]["revision"], 2)
            details = call(native, "delegation_get", args)
            self.assertEqual(details["timing"]["due_at"], due)
            self.assertEqual(call(native, "delegation_list", {"view": "attention"})["count"], 0)

    def test_mw_arguments_include_no_identity_or_config_override(self):
        tools = {spec["name"]: spec["parameters"] for spec in SPECS["delegation_board"]}
        self.assertIn("delegation_status", tools)
        self.assertEqual(tools["delegation_extend"]["required"], ["commission_id"])
        for key in ("claim_by", "due_at"):
            self.assertEqual(tools["delegation_extend"]["properties"][key], {"type": "string"})
        self.assertEqual(tools["delegation_return"]["required"], ["commission_id", "delivery_id", "note"])
        self.assertEqual(tools["delegation_mark_read"]["properties"]["event_ids"]["items"], {"type": "string"})
        self.assertEqual(tools["delegation_sync"]["properties"]["pull_only"]["type"], "boolean")
        for schema in tools.values():
            self.assertFalse(set(schema["properties"]) & {"board", "config", "person", "allow_sync", "command"})
            self.assertFalse(schema["additionalProperties"])


if __name__ == "__main__":
    unittest.main()
