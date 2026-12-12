"""Offline DSH check. Pass --dsh /path/to/node_modules/@deepseek-ai/dsh."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work" / "20261212-clients"
PROFILE = "delegation-check"

# Run inside the real DSH tool registry after its MCP plugin has settled.
# The custom profile has no agent, model provider, shell, or telemetry bundle.
PROBE = """
export const name = 'delegation-check'
export const inject = ['tools', 'appReady', 'appExit']

async function check(ctx) {
    const prefix = 'mcp__ai-delegation__'
    const tools = ctx.tools.schemas().map(t => t.name).filter(n => n.startsWith(prefix))
    for (const raw of ['delegation_validate', 'delegation_status', 'delegation_claim', 'delegation_list']) {
        if (!tools.includes(prefix + raw)) throw new Error('Missing MCP tool ' + raw)
    }
    async function call(raw) {
        const result = await ctx.tools.execute({
            callId: 'probe-' + raw, name: prefix + raw, arguments: {}, signal: AbortSignal.timeout(15000)
        })
        const reply = result.value?.structuredContent
        if (result.isError || !reply?.ok) throw new Error(raw + ' did not return a successful result')
        return reply.data
    }
    const status = await call('delegation_status')
    const validation = await call('delegation_validate')
    if (status.sync_enabled !== false || status.board_id !== validation.board_id || validation.valid !== true) {
        throw new Error('Unexpected board, sync setting or validation result')
    }
    console.log('DSH_PROBE ' + JSON.stringify({
        count: tools.length, id: validation.board_id, version: status.version
    }))
}

export function apply(ctx) {
    const exit = ctx.get('appExit')
    ctx.get('appReady').onReady(() => {
        check(ctx).then(() => exit(0), error => { console.error(error.message); exit(1) })
    })
}
"""


def isolated_environment(folder: Path) -> dict[str, str]:
    home = folder / "home"
    paths = {
        "HOME": home, "USERPROFILE": home, "APPDATA": home / "roaming", "LOCALAPPDATA": home / "local",
        "XDG_CONFIG_HOME": home / ".config", "DSH_HOME": home / ".dsh", "DSH_AGENTS_HOME": home / ".agents",
        "TEMP": folder / "tmp", "TMP": folder / "tmp", "TMPDIR": folder / "tmp",
    }
    for directory in paths.values():
        directory.mkdir(exist_ok=True, parents=True)
    keep = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "LANG")
    return {
        **{key: os.environ[key] for key in keep if key in os.environ},
        **{key: str(value) for key, value in paths.items()},
        "DSH_TELEMETRY_DISABLED": "1", "NO_COLOR": "1", "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PYTHONPATH": str(ROOT / "src"),
    }


def verify(folder: Path, dsh: Path, node: str) -> dict:
    env = isolated_environment(folder)
    binary = dsh / "lib" / "bin.js" if dsh.is_dir() else dsh
    if not binary.is_file():
        raise FileNotFoundError("请用 --dsh 指定已安装的 @deepseek-ai/dsh 包或其 lib/bin.js")

    def run(*command) -> str:
        result = subprocess.run(
            command, cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=50, check=False,
        )
        if result.returncode:
            raise RuntimeError(f"{command[0]} 退出码 {result.returncode}：{result.stderr[-1400:]}")
        return result.stdout

    cli = (sys.executable, "-B", "-m", "delegation_board")
    config = folder / "config.json"
    board = json.loads(run(*cli, "init", folder / "测试 board", "--name", "测试", "--config", config, "--json"))
    board_id = board["data"]["board"]["board_id"]
    patch = folder / "delegation.patch.yml"
    patch.write_text(run(*cli, "mcp-config", "--client", "dsh", "--config", config), encoding="utf-8")
    dsh_cli = (node, binary)
    version = run(*dsh_cli, "--version").strip()
    dump = run(*dsh_cli, "--profile", "headless", "--patch", patch, "--dump-config")
    if not all(item in dump for item in ("mcp-ai-delegation", "@deepseek-ai/dsh-mcp-client", "delegation_board.mcp_server")):
        raise RuntimeError("DSH 未在 headless 配置中合成委托台插件")

    profile = Path(env["DSH_HOME"]) / "profiles" / PROFILE
    profile.mkdir(parents=True)
    (profile / "package.json").write_text(json.dumps({
        "name": PROFILE, "private": True, "dependencies": {}, "dsh": {"profile": {"bundles": []}},
    }), encoding="utf-8")
    probe = profile / "check.mjs"
    probe.write_text(PROBE, encoding="utf-8")
    (profile / "cordis.patch.yml").write_text(json.dumps([{"insert": [
        {"id": "system-prompt", "name": "@deepseek-ai/dsh-system-prompt"},
        {"id": "tools", "name": "@deepseek-ai/dsh-tools"},
        {"id": "probe", "name": probe.as_uri()},
    ]}]), encoding="utf-8")
    output = run(*dsh_cli, "--profile", PROFILE, "--patch", patch)
    reports = [json.loads(line[10:]) for line in output.splitlines() if line.startswith("DSH_PROBE ")]
    if len(reports) != 1 or reports[0]["id"] != board_id:
        raise RuntimeError("DSH 未返回唯一且匹配的临时协调仓验证结果")
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "client": "DeepSeek Harness", "version": version,
        "delegation_board_version": reports[0]["version"],
        "headless_dump_config": "passed", "runtime_profile": PROFILE, "registered_tools": reports[0]["count"],
        "native_tool_calls": ["delegation_status", "delegation_validate"],
        "board_id_matches": True, "sync_enabled": False, "model_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsh", required=True, type=Path, help="@deepseek-ai/dsh 包目录或 lib/bin.js")
    parser.add_argument("--node", default="node", help="Node.js 可执行文件")
    args = parser.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dsh-", dir=WORK) as temporary:
        summary = verify(Path(temporary), args.dsh.resolve(), args.node)
    report = json.dumps(summary, ensure_ascii=False, indent=2)
    (WORK / "dsh.json").write_text(report + "\n", encoding="utf-8")
    print(report)
