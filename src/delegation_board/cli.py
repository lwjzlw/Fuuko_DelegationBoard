from __future__ import annotations

import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import sys
import tempfile

from . import __version__
from .clients import CLIENTS, export_clients, registration, render_registration
from .config import LocalConfig, parse_repository_path
from .git_sync import initialize_git, sync_board
from .models import DelegationError, STATUSES, require_dict
from .storage import BoardStore

VIEWS = ("all", "open", "invitations", "mine", "published", "review", "attention")
SUPPRESS = argparse.SUPPRESS


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def build_parser() -> Parser:
    common = Parser(add_help=False)
    common.add_argument("--config", default=SUPPRESS, help="本机配置文件路径")
    common.add_argument("--board", default=SUPPRESS, help="覆盖协调仓路径")
    common.add_argument("--person", default=SUPPRESS, help="覆盖当前人员 ID")
    common.add_argument("--json", action="store_true", default=SUPPRESS, help="输出稳定 JSON 信封")

    parser = Parser(prog="ai-delegate", description="独立、Git 支撑的跨仓库 AI 协作委托台", parents=[common])
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", parents=[common], help="初始化一个协调仓")
    init.add_argument("path")
    init.add_argument("--name", required=True, help="协调仓名称")
    init.add_argument("--git", action="store_true", help="同时执行 git init，但不自动提交或推送")

    config = commands.add_parser("config", parents=[common], help="查看或修改本机配置")
    config_commands = config.add_subparsers(dest="action", required=True)
    config_commands.add_parser("show", parents=[common], help="显示本机配置及环境覆盖后的值")
    config_set = config_commands.add_parser("set", parents=[common], help="保存本机配置")
    config_set.add_argument("--board-path")
    config_set.add_argument("--person-id")
    config_set.add_argument("--clear-person", action="store_true")
    config_set.add_argument("--repository", action="append", default=[], metavar="REPO_ID=PATH")
    config_set.add_argument("--remove-repository", action="append", default=[], metavar="REPO_ID")

    person = commands.add_parser("person", parents=[common], help="登记或列出人员")
    person_commands = person.add_subparsers(dest="action", required=True)
    person_register = person_commands.add_parser("register", parents=[common])
    person_register.add_argument("display_name")
    person_register.add_argument("--notes", default="")
    person_commands.add_parser("list", parents=[common])

    repository = commands.add_parser("repo", parents=[common], help="登记或列出业务仓库")
    repository_commands = repository.add_subparsers(dest="action", required=True)
    repository_register = repository_commands.add_parser("register", parents=[common])
    repository_register.add_argument("name")
    repository_register.add_argument("--url", default="")
    repository_register.add_argument("--description", default="")
    repository_commands.add_parser("list", parents=[common])

    publish = commands.add_parser(
        "publish", parents=[common], help="从 JSON 文件或标准输入发布委托",
        description="spec.timing 可选填接单截止 claim_by、交付截止 due_at（带时区的 ISO 8601 时间）和停滞提醒天数 idle_days。",
    )
    publish.add_argument("input", help="UTF-8 JSON 文件；- 表示标准输入")

    invite = commands.add_parser("invite", parents=[common], help="补发或改发定向邀请")
    invite.add_argument("commission_id")
    invite.add_argument("--invitee", action="append", required=True, dest="invitee_ids", metavar="PERSON_ID")
    invite.add_argument("--note", default="")

    claim = commands.add_parser("claim", parents=[common], help="本地登记接单，共享仓需同步成功后确认")
    claim.add_argument("commission_id")

    decline = commands.add_parser("decline", parents=[common], help="拒绝定向邀请")
    decline.add_argument("commission_id")
    decline.add_argument("--note", default="")

    progress = commands.add_parser("progress", parents=[common], help="记录不产生提醒的进展")
    progress.add_argument("commission_id")
    progress.add_argument("note")

    extend = commands.add_parser(
        "extend", parents=[common], help="发布人延长接单或交付期限",
        description="发布人延长接单或交付期限，至少提供一个新截止时间。",
    )
    extend.add_argument("commission_id")
    extend.add_argument("--claim-by", help="新接单截止时间，使用带时区的 ISO 8601 时间")
    extend.add_argument("--due-at", help="新交付截止时间，使用带时区的 ISO 8601 时间")

    submit = commands.add_parser("submit", parents=[common], help="从 JSON 文件或标准输入提交成果")
    submit.add_argument("commission_id")
    submit.add_argument("input", help="UTF-8 JSON 文件；- 表示标准输入")

    returned = commands.add_parser("return", parents=[common], help="退回当前交付版本")
    returned.add_argument("commission_id")
    returned.add_argument("delivery_id")
    returned.add_argument("--note", required=True)

    approve = commands.add_parser("approve", parents=[common], help="验收当前交付版本")
    approve.add_argument("commission_id")
    approve.add_argument("delivery_id")
    approve.add_argument("--note", default="")

    cancel = commands.add_parser("cancel", parents=[common], help="取消委托")
    cancel.add_argument("commission_id")
    cancel.add_argument("--note", default="")

    listing = commands.add_parser("list", parents=[common], help="查询委托")
    listing.add_argument(
        "view", nargs="?", default="all", choices=VIEWS,
        help="attention 列出本人仍需处理的时效提醒，含已读",
    )
    add_filters(listing)

    show = commands.add_parser("show", parents=[common], help="查看完整委托记录")
    show.add_argument("commission_id")

    commands.add_parser("inbox", parents=[common], help="列出当前人员的未读待办提醒")

    mark_read = commands.add_parser("mark-read", parents=[common], help="显式标记提醒为已读")
    mark_read.add_argument("event_ids", nargs="*")
    mark_read.add_argument("--all", action="store_true", dest="all_events")

    render = commands.add_parser("render", parents=[common], help="生成可重建的 Markdown 看板")
    add_filters(render)
    render.add_argument("--output", help="写入文件，协调仓内只允许根目录 BOARD.md，省略时输出到标准输出")

    commands.add_parser("validate", parents=[common], help="校验所有共享记录及引用")
    sync = commands.add_parser("sync", parents=[common], allow_abbrev=False, help="显式同步 Git 协调仓")
    sync.add_argument("--pull-only", action="store_true", help="只快进拉取和校验，不暂存、提交或推送")
    mcp_config = commands.add_parser(
        "mcp-config", parents=[common], allow_abbrev=False, help="生成通用 stdio MCP JSON 片段"
    )
    mcp_config.add_argument("--server-name", default="ai-delegation")
    mcp_config.add_argument("--client", choices=CLIENTS, default="generic", help="选择宿主原生配置格式")
    mcp_config.add_argument("--follow-config", action="store_true", help="每次调用均跟随本机配置中的协调仓和身份")
    mcp_config.add_argument("--allow-sync", action="store_true", help="为 MCP 服务启用 Git 同步，每次调用仍须用户明确授权")
    export = commands.add_parser("export-clients", parents=[common], allow_abbrev=False,
                                 help="在新目录生成 Codex、agy、DSH、通用 MCP 配置、技能及 MW 指引")
    export.add_argument("directory")
    export.add_argument("--allow-sync", action="store_true", help="在导出的 MCP 配置中启用同步，每次仍需授权")
    return parser


def add_filters(parser: Parser) -> None:
    parser.add_argument("--query", default="")
    parser.add_argument("--repository-id")
    parser.add_argument("--status", choices=STATUSES)


def load_json_input(source: str) -> dict:
    try:
        if source == "-":
            stream = getattr(sys.stdin, "buffer", None)
            text = stream.read().decode("utf-8-sig") if stream is not None else sys.stdin.read().removeprefix("\ufeff")
        else:
            text = Path(source).read_text(encoding="utf-8-sig")
        value = json.loads(text)
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise DelegationError(f"输入不是有效 UTF-8 JSON：{exc}", "invalid_json") from None
    except OSError as exc:
        raise DelegationError(f"无法读取输入 {source}：{exc}", "io") from None
    return require_dict(value, "input")


def write_markdown(target: str, markdown: str, board: Path, local: LocalConfig) -> Path:
    path = Path(target).expanduser()
    temporary = None
    try:
        if path.is_symlink():
            raise DelegationError("看板输出不能是符号链接", "unsafe_output")
        output = path.resolve()
        for candidate in (Path(os.path.abspath(path)), output):
            if candidate.is_relative_to(board) and candidate != board / "BOARD.md":
                raise DelegationError("协调仓内只能写入根目录 BOARD.md", "unsafe_output")
        if output in (local.path, local.seen_path.resolve(), local.lock_path.resolve()):
            raise DelegationError("看板不能覆盖本机配置、已读记录或锁文件", "unsafe_output")
        output.parent.mkdir(parents=True, exist_ok=True)
        # 用新文件替换目录项，避免截断硬链接所指的原文件。
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=output.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(markdown)
        temporary.replace(path)
        temporary = None
        return output
    except OSError as exc:
        raise DelegationError(f"无法写入看板 {path}：{exc}", "io") from None
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def execute(args, local: LocalConfig):
    command = args.command
    board_override = getattr(args, "board", None)
    person_override = getattr(args, "person", None)

    if command == "init":
        store = BoardStore(args.path)
        board = store.initialize(args.name)
        local.update(board_path=str(store.root))
        result = {"board": board, "board_path": str(store.root), "config_path": str(local.path)}
        if args.git:
            result.update(initialize_git(store.root))
        return result
    if command == "config":
        if args.action == "show":
            return {
                "config_path": str(local.path),
                "seen_path": str(local.seen_path),
                "config": local.load(),
                "effective": local.effective(board_override, person_override),
            }
        repository_paths = dict(parse_repository_path(item) for item in args.repository)
        changed = any(
            (
                args.board_path is not None,
                args.person_id is not None,
                args.clear_person,
                repository_paths,
                args.remove_repository,
            )
        )
        if not changed:
            raise UsageError("config set 至少需要一项修改")
        record = local.update(
            board_path=args.board_path,
            person_id=args.person_id,
            clear_person=args.clear_person,
            repository_paths=repository_paths,
            remove_repositories=args.remove_repository,
        )
        return {"config_path": str(local.path), "config": record}

    if command == "export-clients":
        if board_override or person_override:
            raise UsageError("导出包跟随 --config，只为单个客户端固定身份请使用 mcp-config")
        return export_clients(local, args.directory, allow_sync=args.allow_sync)
    if command == "mcp-config":
        return registration(local, args.client, args.server_name, board=board_override, person=person_override,
                            allow_sync=args.allow_sync, follow_config=args.follow_config)
    service = local.service(board_override, person_override)
    if command == "person":
        if args.action == "register":
            return {"person": service.register_person(args.display_name, args.notes)}
        return {"people": service.store.list_people()}
    if command == "repo":
        if args.action == "register":
            return {"repository": service.register_repository(args.name, args.url, args.description)}
        return {"repositories": service.store.list_repositories()}
    if command == "publish":
        return {"commission": service.publish(load_json_input(args.input))}
    if command == "invite":
        return {"commission": service.invite(args.commission_id, args.invitee_ids, args.note)}
    if command == "claim":
        return {"commission": service.claim(args.commission_id)}
    if command == "decline":
        return {"commission": service.decline(args.commission_id, args.note)}
    if command == "progress":
        return {"commission": service.progress(args.commission_id, args.note)}
    if command == "extend":
        return {"commission": service.extend(args.commission_id, claim_by=args.claim_by, due_at=args.due_at)}
    if command == "submit":
        return {"commission": service.submit(args.commission_id, load_json_input(args.input))}
    if command == "return":
        return {"commission": service.return_delivery(args.commission_id, args.delivery_id, args.note)}
    if command == "approve":
        return {"commission": service.approve_delivery(args.commission_id, args.delivery_id, args.note)}
    if command == "cancel":
        return {"commission": service.cancel(args.commission_id, args.note)}
    if command == "list":
        records = service.list_commissions(
            args.view,
            query=args.query,
            repository_id=args.repository_id,
            status=args.status,
        )
        return {"commissions": records, "count": len(records)}
    if command == "show":
        return service.details(args.commission_id)
    if command == "inbox":
        items = service.inbox(local.load_seen(service))
        return {"items": items, "count": len(items)}
    if command == "mark-read":
        if args.all_events and args.event_ids:
            raise UsageError("mark-read 不能同时指定事件 ID 和 --all")
        if args.all_events:
            event_ids = [item["event"]["event_id"] for item in service.inbox(local.load_seen(service))]
        else:
            if not args.event_ids:
                raise UsageError("mark-read 需要事件 ID 或 --all")
            event_ids = args.event_ids
        return local.mark_seen(service, event_ids)
    if command == "render":
        records = service.list_commissions(
            query=args.query,
            repository_id=args.repository_id,
            status=args.status,
        )
        markdown = service.render_markdown(records)
        if args.output:
            output = write_markdown(args.output, markdown, service.store.root, local)
            return {"output": str(output), "count": len(records)}
        return {"markdown": markdown, "count": len(records)}
    if command == "validate":
        return service.validate_all()
    if command == "sync":
        return sync_board(service, pull_only=args.pull_only)
    raise UsageError(f"未知命令：{command}")


def print_human(command: str, data: dict) -> None:
    if command == "mcp-config":
        print(render_registration(data))
        return
    if "markdown" in data:
        sys.stdout.write(data["markdown"])
        return
    if command == "list":
        print(f"共 {data['count']} 项委托")
        for item in data["commissions"]:
            label = item["timing"]["label"]
            print(f"{item['commission_id']}  {item['status']}  {item['title']}" + (f"  {label}" if label else ""))
        return
    if command == "inbox":
        print(f"共 {data['count']} 条未读待办")
        for item in data["items"]:
            print(
                f"{item['event']['event_id']}  {item['action']}  "
                f"{item['commission']['commission_id']}  {item['commission']['title']}"
            )
            if item["action"] in {"claim_expired", "delivery_overdue", "idle", "deadline_extended"}:
                print(f"  {item['event']['note']}")
        return
    if "commission" in data:
        record = data["commission"]
        if command == "show":
            if data["timing"]["label"]:
                print(data["timing"]["label"])
            print(json.dumps(record, ensure_ascii=False, indent=2))
            return
        print(f"{record['commission_id']}  {record['status']}  {record['title']}")
        if command == "claim":
            print("已在本地接单。使用共享仓时，请同步成功并确认接单人后再开始工作。")
        if record.get("current_delivery_id"):
            print(f"当前交付：{record['current_delivery_id']}")
        return
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    json_output = "--json" in argv
    try:
        args = build_parser().parse_args(argv)
        json_output = getattr(args, "json", json_output)
        local = LocalConfig(getattr(args, "config", None))
        data = execute(args, local)
        if json_output:
            print(json.dumps({"ok": True, "command": args.command, "data": data}, ensure_ascii=False, indent=2))
        else:
            print_human(args.command, data)
        return 0
    except UsageError as exc:
        return emit_error(str(exc), "usage", 2, json_output)
    except DelegationError as exc:
        return emit_error(str(exc), exc.code, exc.exit_code, json_output)
    except BrokenPipeError:
        return 0
    except Exception as exc:
        return emit_error(f"未预期错误：{type(exc).__name__}: {exc}", "internal", 1, json_output)


def emit_error(message: str, code: str, exit_code: int, json_output: bool) -> int:
    if json_output:
        print(json.dumps({"ok": False, "error": {"code": code, "message": message}}, ensure_ascii=False, indent=2))
    else:
        print(f"错误 [{code}]：{message}", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
