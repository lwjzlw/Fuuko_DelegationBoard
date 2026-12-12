"""Check installed Codex's stdio registry and app-server tools without a model turn."""
from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Queue, Empty
import shutil
import subprocess
import sys
import tempfile
import time
from threading import Thread
import tomllib

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work" / "20261212-clients"
NAME = "ai-delegation"


def verify(base: Path):
    codex = shutil.which("codex")
    if not codex:
        raise RuntimeError("找不到 Codex CLI")
    home = base / "home"
    config_home = home / ".codex"
    config_home.mkdir(parents=True)
    skill = home / ".agents" / "skills" / NAME / "SKILL.md"
    skill.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "src/delegation_board/resources/skill/SKILL.md", skill)
    env = {k: os.environ[k] for k in ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG") if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(config_home), TEMP=str(base), TMP=str(base),
               APPDATA=str(home / "roaming"), LOCALAPPDATA=str(home / "local"), XDG_CONFIG_HOME=str(home / ".config"),
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(ROOT / "src"),
               OPENAI_BASE_URL="http://127.0.0.1:1/v1")

    def run(*cmd):
        r = subprocess.run(cmd, cwd=base, env=env, capture_output=True, encoding="utf-8", timeout=25)
        if r.returncode:
            raise RuntimeError(r.stderr[:800])
        return r.stdout

    config = base / "本机 config.json"
    cli = (sys.executable, "-B", "-m", "delegation_board", "--config", config)
    board_id = json.loads(run(*cli, "init", base / "测试 board", "--name", "Test", "--json"))["data"]["board"]["board_id"]
    fragment = run(*cli, "mcp-config", "--client", "codex")
    settings = tomllib.loads(fragment)["mcp_servers"][NAME]
    (config_home / "config.toml").write_text(
        'check_for_update_on_startup = false\n[analytics]\nenabled = false\n' + fragment, encoding="utf-8")
    server = json.loads(run(codex, "mcp", "get", NAME, "--json"))
    if server["transport"]["args"] != settings["args"] or not server["enabled"]:
        raise RuntimeError("Codex 注册项与配置片段不一致")

    proc = subprocess.Popen([codex, "app-server"], cwd=base, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8")
    messages = Queue()

    def receive():
        for line in proc.stdout:
            messages.put(json.loads(line))
        messages.put(None)

    Thread(target=receive, daemon=True).start()

    def request(method, params, request_id):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id:
            msg["id"] = request_id
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
        if not request_id:
            return
        while True:
            try:
                result = messages.get(timeout=25)
            except Empty:
                raise TimeoutError(method) from None
            if result is None:
                raise RuntimeError("Codex app-server 提前退出")
            if result.get("id") != request_id:
                continue
            if "error" in result:
                raise RuntimeError(f"{method} {result['error']}")
            return result["result"]

    try:
        request("initialize", {"clientInfo": {"name": "delegation-check", "version": "1"},
                               "capabilities": {"experimentalApi": True}}, 1)
        request("initialized", {}, None)
        thread = request("thread/start", {"ephemeral": True, "cwd": str(base), "sandbox": "read-only",
                                          "approvalPolicy": "on-request"}, 2)["thread"]["id"]
        servers = request("mcpServerStatus/list", {"threadId": thread, "serverName": NAME}, 3)["data"]
        tools = next(row["tools"] for row in servers if row["name"] == NAME)
        for idx, tool in enumerate(("delegation_status", "delegation_validate"), 4):
            if tool not in tools:
                raise RuntimeError(f"未发现 {tool}（共 {len(tools)} 项）")
            result = request("mcpServer/tool/call", {"threadId": thread, "server": NAME, "tool": tool, "arguments": {}}, idx)
            reply = result.get("structuredContent") or json.loads(result["content"][0]["text"])
            if not reply["ok"] or reply["data"]["board_id"] != board_id:
                raise RuntimeError(f"{tool} 未返回本轮协调仓")
            if tool == "delegation_status":
                version = reply["data"]["version"]
                assert not reply["data"]["sync_enabled"]
            else:
                assert reply["data"]["valid"]
        inventories = request("skills/list", {"cwds": [str(base)], "forceReload": True}, 6)
        found = any(item["name"] == NAME and item.get("enabled", True)
                    for row in inventories["data"] for item in row["skills"])
        return {"codex": run(codex, "--version").strip(), "delegation_board_version": version,
                "user_skill_discovered": found,
                "registration": True, "registered_tools": len(tools), "board_id_matches": True,
                "native_tool_calls": ["delegation_status", "delegation_validate"], "model_calls": 0}
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=6)
        # The app-server's child processes can briefly retain the home on Windows.
        if os.name == "nt":
            time.sleep(1.5)


if __name__ == "__main__":
    WORK.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=WORK, prefix="codex-") as temp:
        result = verify(Path(temp))
    report = json.dumps(result, ensure_ascii=False, indent=2)
    (WORK / "codex.json").write_text(report + "\n", encoding="utf-8")
    print(report)
