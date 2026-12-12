"""Check agy configuration and skill discovery offline, then verify stdio with the MCP SDK.

Run from the project checkout with agy on PATH and the project's MCP extra installed.
This does not install a plugin, start a model session, or modify the user's profile.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work" / "20261212-clients"
SKILL = ROOT / "src" / "delegation_board" / "resources" / "skill"
NAME = "ai-delegation"


def isolated_environment(folder: Path) -> dict[str, str]:
    home = folder / "home"
    paths = {
        "HOME": home,
        "USERPROFILE": home,
        "APPDATA": home / "AppData" / "Roaming",
        "LOCALAPPDATA": home / "AppData" / "Local",
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_DATA_HOME": home / ".local" / "share",
        "XDG_CACHE_HOME": home / ".cache",
        "TMPDIR": folder / "tmp",
        "TEMP": folder / "tmp",
        "TMP": folder / "tmp",
    }
    for directory in paths.values():
        directory.mkdir(parents=True, exist_ok=True)
    keep = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG")
    return {
        **{key: os.environ[key] for key in keep if key in os.environ},
        **{key: str(value) for key, value in paths.items()},
        "PYTHONPATH": str(ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "PYTHONNOUSERSITE": "1",
        "NO_COLOR": "1",
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
    }


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def check_stdio(server: dict, directory: Path, env: dict, board_id: str) -> dict:
    params = StdioServerParameters(
        command=server["command"], args=server["args"], env={**env, **server["env"]}, cwd=directory
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=20) as client:
            init = await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            calls = ("delegation_status", "delegation_templates", "delegation_validate")
            if not {"delegation_list", "delegation_claim", *calls} <= tools:
                raise RuntimeError("MCP 未返回委托台核心工具")

            async def read_tool(name: str) -> dict:
                result = await client.call_tool(name, {})
                raw = result.model_dump(by_alias=True)
                payload = raw.get("structuredContent") or {}
                if raw.get("isError") or not payload.get("ok"):
                    raise RuntimeError(f"{name} 未返回成功结果")
                return payload["data"]

            status = await read_tool("delegation_status")
            templates = await read_tool("delegation_templates")
            data = await read_tool("delegation_validate")
            if status["sync_enabled"] is not False or status["version"] != init.server_info.version:
                raise RuntimeError("MCP 同步默认设置或版本不符")
            if not data["valid"] or status["board_id"] != board_id or data["board_id"] != board_id:
                raise RuntimeError("MCP 未能校验本轮临时协调仓")
            if "spec" not in templates["commission"] or templates["delivery"]["checks"][0]["status"] != "not_run":
                raise RuntimeError("MCP 返回的委托或交付模板不符")
            return {
                "server_version": init.server_info.version,
                "tools_discovered": len(tools),
                "read_only_calls_passed": calls,
                "board_id_matches": True,
                "sync_enabled": False,
            }


def verify(folder: Path) -> dict:
    env = isolated_environment(folder)
    agy = shutil.which("agy")
    if not agy:
        raise RuntimeError("找不到 Antigravity CLI（agy）")

    def run(*args) -> str:
        result = subprocess.run(
            args, env=env, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=30, check=False,
        )
        if result.returncode:
            action = args[3] if args[0] == sys.executable else " ".join(args[1:3])
            raise RuntimeError(f"{Path(args[0]).name} {action} 失败 ({result.returncode})")
        return (result.stdout or result.stderr).strip()

    cli = (sys.executable, "-B", "-m", "delegation_board")
    config = folder / "config.json"
    board = folder / "临时协调仓"
    initialized = json.loads(run(*cli, "init", board, "--name", "agy 离线验证", "--config", config, "--json"))
    board_id = initialized["data"]["board"]["board_id"]
    snippet = json.loads(run(*cli, "mcp-config", "--client", "agy", "--config", config))
    server = snippet["mcpServers"][NAME]
    if set(snippet["mcpServers"]) != {NAME} or "--allow-sync" in server["args"]:
        raise RuntimeError("生成配置应只包含未启用 Git 同步的委托台服务")
    if Path(server["command"]) != Path(sys.executable) or str(config) not in server["args"]:
        raise RuntimeError("生成配置未使用当前解释器或隔离配置")
    version = run(agy, "--version")
    save_json(Path(env["HOME"]) / ".gemini" / "config" / "mcp_config.json", snippet)
    listing = run(agy, "mcp", "list")
    if not any(
        line.split()[:3] == [NAME, "stdio", "enabled"] and folder.name in line
        for line in listing.splitlines()
    ):
        raise RuntimeError("agy mcp list 未识别本轮 stdio 配置")

    export = folder / "export"
    run(*cli, "export-clients", export, "--config", config)
    plugin = export / "agy"
    report = json.loads(run(agy, "plugin", "validate", "--strict", "--json", plugin))
    components = report.get("components", {})
    if report.get("name") != NAME or components.get("skills") != 1 or components.get("mcpServers") != 1:
        raise RuntimeError("agy 未在临时插件中识别委托台技能及 MCP 服务")
    # Test the actual export in another isolated home, independent of direct registration.
    isolated = folder / "plugin-check"
    isolated.mkdir()
    plugin_env = isolated_environment(isolated)
    subprocess.run([agy, "plugin", "install", str(plugin)], cwd=isolated, env=plugin_env, capture_output=True,
                   check=True, stdin=subprocess.DEVNULL, timeout=30)
    installed = Path(plugin_env["HOME"]) / ".gemini/config/plugins" / NAME
    if not (installed / "plugin.json").is_file():
        raise RuntimeError("未找到隔离安装的 agy 插件")
    active = json.loads((installed / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"][NAME]
    mcp = asyncio.run(check_stdio(active, isolated, plugin_env, board_id))
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "client": "Antigravity CLI",
        "version": version,
        "delegation_board_version": mcp["server_version"],
        "isolated_mcp_list": "passed",
        "isolated_plugin_install": "passed",
        "plugin_validate_strict": {
            "result": "passed", "name": NAME,
            "skills": components["skills"], "mcpServers": components["mcpServers"],
            "skill_sha256": hashlib.sha256((plugin / "skills" / NAME / "SKILL.md").read_bytes()).hexdigest(),
        },
        "native_tool_call": "not_tested",
        "model_calls": 0,
        "mcp_python_client": mcp,
    }


if __name__ == "__main__":
    WORK.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="agy-", dir=WORK) as temporary:
        summary = verify(Path(temporary))
    save_json(WORK / "agy.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
