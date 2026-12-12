"""Render host-specific stdio registrations without touching live client settings."""
from __future__ import annotations

from importlib.resources import files
import json
from pathlib import Path
import re
import sys

from . import __version__
from .config import LocalConfig
from .models import DelegationError

CLIENTS = ("generic", "codex", "agy", "dsh")


def registration(local: LocalConfig, client="generic", name="ai-delegation", *,
                 board=None, person=None, allow_sync=False, follow_config=False) -> dict:
    if client not in CLIENTS or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
        raise DelegationError("客户端或服务名无效，服务名限英文字母、数字、下划线和连字符", "config")
    if client == "dsh" and len(name) > 32:
        raise DelegationError("DSH 服务名最长 32 个字符", "config")
    args = ["-P", "-m", "delegation_board.mcp_server", "--config", str(local.path)]
    if follow_config and (board or person):
        raise DelegationError("跟随本机配置时不能同时指定 --board 或 --person", "config")
    if not follow_config:
        effective = local.effective(board, person)
        if effective["board_path"]:
            args.extend(["--board", effective["board_path"]])
        if effective["person_id"]:
            args.extend(["--person", effective["person_id"]])
    if allow_sync:
        args.append("--allow-sync")
    entry = {"command": str(Path(sys.executable).absolute()), "args": args,
             "env": {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}}
    if client == "codex":
        config = {"mcp_servers": {name: entry}}
    elif client == "dsh":
        config = [{"insert": [{
            "id": "mcp-" + name, "name": "@deepseek-ai/dsh-mcp-client",
            "config": {"serverName": name, "transport": "stdio", **entry},
        }]}]
    else:
        config = {"mcpServers": {name: entry}}
    return {"client": client, "format": "toml" if client == "codex" else "json", "config": config}


def render_registration(result: dict) -> str:
    if result["format"] == "json":
        return json.dumps(result["config"], ensure_ascii=False, indent=2)
    (name, entry), = result["config"]["mcp_servers"].items()
    # JSON-quoted strings and arrays of strings are valid TOML basic strings and arrays.
    def literal(value):
        return json.dumps(value, ensure_ascii=False).replace(chr(127), r"\u007f")
    return "\n".join([
        f"[mcp_servers.{name}]", "command = " + literal(entry["command"]),
        "args = " + literal(entry["args"]), "", f"[mcp_servers.{name}.env]",
        *(key + " = " + literal(value) for key, value in entry["env"].items()),
    ])


def export_clients(local: LocalConfig, destination, *, allow_sync=False) -> dict:
    """Create a new local integration kit. Never merge over existing settings."""
    target = Path(destination).expanduser().absolute()
    skill = files(__package__).joinpath("resources", "skill", "SKILL.md").read_text(encoding="utf-8")
    guide = files(__package__).joinpath("resources", "CLIENTS.md").read_text(encoding="utf-8")
    contents = {
        "README.md": guide,
        "skills/ai-delegation/SKILL.md": skill,
        "agy/skills/ai-delegation/SKILL.md": skill,
        "agy/plugin.json": json.dumps({"name": "ai-delegation", "version": __version__,
                                      "description": "Git-backed AI delegation board"}, indent=2),
    }
    for client, path in (
        ("codex", "codex/config.toml"), ("agy", "agy/mcp_config.json"),
        ("dsh", "dsh/cordis.patch.yml"), ("generic", "generic/mcp.json"),
    ):
        item = registration(local, client, allow_sync=allow_sync, follow_config=True)
        contents[path] = render_registration(item)
    try:
        target.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        raise DelegationError("目标已存在，请指定新的导出目录，避免覆盖配置", "already_exists") from None
    except OSError as exc:
        raise DelegationError(f"无法创建导出目录：{exc}", "io") from None
    try:
        for path, text in contents.items():
            output = target / path
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(text.rstrip() + "\n")
    except OSError as exc:
        raise DelegationError(f"导出未完成，请保留现场并换用新目录：{exc}", "io") from None
    return {"directory": str(target), "files": sorted(contents), "sync_enabled": allow_sync,
            "version": __version__, "mw": "mw tool call delegation_status --json"}
