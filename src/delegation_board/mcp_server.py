from __future__ import annotations

import argparse
from importlib.resources import files
import json
import sys
from typing import Any

from . import __version__
from .config import LocalConfig
from .git_sync import sync_board
from .models import DelegationError


def call(operation):
    try:
        return {"ok": True, "data": operation()}
    except DelegationError as exc:
        return {"ok": False, "error": {"code": exc.code, "message": str(exc)}}


def create_server(local: LocalConfig, board_override=None, person_override=None, *, allow_sync: bool = False):
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        raise DelegationError(
            'MCP 依赖未安装；请安装 delegation-board[mcp]，核心 CLI 不受影响',
            "mcp_missing",
            2,
        ) from None

    server = MCPServer(
        name="delegation-board",
        version=__version__,
        instructions=(
            "跨仓库 AI 协作委托台。邀请不等于接单，提交不等于验收；操作使用稳定 ID。"
            "接单仅修改本地记录，共享仓同步后须确认接单人。"
            "只有 delegation_sync 会提交或推送 Git，每次调用前必须得到用户明确授权。"
        ),
    )

    register_tools(server, local, board_override, person_override, allow_sync=allow_sync)
    return server


def register_tools(server, local: LocalConfig, board_override=None, person_override=None, *, allow_sync=False):
    """Expose the same typed operations to stdio and local tool registries."""
    def service():
        return local.service(board_override, person_override)

    @server.tool(description="查看委托台版本、当前协调仓和人员 ID、同步开关。未配置时给出起步指引。", structured_output=True)
    def delegation_status() -> dict[str, Any]:
        def operation():
            setup = local.effective(board_override, person_override)
            result = {"version": __version__, "configured": bool(setup["board_path"]),
                      "person_id": setup["person_id"] or None, "sync_enabled": allow_sync}
            if result["configured"]:
                board = service().store.load_board()
                result.update(board_id=board["board_id"], board_name=board["name"])
                if not setup["person_id"]:
                    result["next"] = "用 delegation_list_people 核对身份，再用 ai-delegate config set --person-id 绑定。"
            else:
                result["next"] = "用 ai-delegate config set --board-path 指向已有克隆，或用 ai-delegate init 新建协调仓。"
            return result

        return call(operation)

    @server.tool(description="读取发布和交付模板。填写真实 ID，删除不适用的示例项，未验证的检查保留 not_run。", structured_output=True)
    def delegation_templates() -> dict[str, Any]:
        directory = files(__package__).joinpath("resources", "board", "templates")
        return call(lambda: {kind: json.loads(directory.joinpath(kind + ".json").read_text(encoding="utf-8"))
                             for kind in ("commission", "delivery")})

    @server.tool(description="登记一位协作者；人员不绑定模型或客户端。", structured_output=True)
    def delegation_register_person(display_name: str, notes: str = "") -> dict[str, Any]:
        return call(lambda: {"person": service().register_person(display_name, notes)})

    @server.tool(description="列出已登记的协作者及人员 ID。", structured_output=True)
    def delegation_list_people() -> dict[str, Any]:
        return call(lambda: {"people": service().store.list_people()})

    @server.tool(description="登记业务仓库；本机路径由 config set 单独保存。", structured_output=True)
    def delegation_register_repository(name: str, url: str = "", description: str = "") -> dict[str, Any]:
        return call(lambda: {"repository": service().register_repository(name, url, description)})

    @server.tool(description="列出已登记的业务仓库及仓库 ID，不读取本机路径。", structured_output=True)
    def delegation_list_repositories() -> dict[str, Any]:
        return call(lambda: {"repositories": service().store.list_repositories()})

    @server.tool(
        description="按模板发布开放或定向委托。spec.timing 可选填接单截止 claim_by、交付截止 due_at"
                    "（带时区的 ISO 8601 时间）及停滞提醒天数 idle_days。",
        structured_output=True,
    )
    def delegation_publish(data: dict) -> dict[str, Any]:
        return call(lambda: {"commission": service().publish(data)})

    @server.tool(description="补发或改发定向邀请。", structured_output=True)
    def delegation_invite(commission_id: str, invitee_ids: list[str], note: str = "") -> dict[str, Any]:
        return call(lambda: {"commission": service().invite(commission_id, invitee_ids, note)})

    @server.tool(description="本地登记接单，使用共享仓时须同步成功并确认接单人后再开工。", structured_output=True)
    def delegation_claim(commission_id: str) -> dict[str, Any]:
        return call(lambda: {"commission": service().claim(commission_id)})

    @server.tool(description="拒绝当前定向邀请。", structured_output=True)
    def delegation_decline(commission_id: str, note: str = "") -> dict[str, Any]:
        return call(lambda: {"commission": service().decline(commission_id, note)})

    @server.tool(description="记录普通进展；不会产生提醒。", structured_output=True)
    def delegation_progress(commission_id: str, note: str) -> dict[str, Any]:
        return call(lambda: {"commission": service().progress(commission_id, note)})

    @server.tool(
        description="委托续期。发布人可延长接单截止 claim_by 或交付期限 due_at，至少提供一个带时区的 ISO 8601 时间。",
        structured_output=True,
    )
    def delegation_extend(
        commission_id: str, claim_by: str | None = None, due_at: str | None = None
    ) -> dict[str, Any]:
        return call(lambda: {"commission": service().extend(commission_id, claim_by=claim_by, due_at=due_at)})

    @server.tool(description="提交不可变的新交付版本；data 使用交付模板字段。", structured_output=True)
    def delegation_submit(commission_id: str, data: dict) -> dict[str, Any]:
        return call(lambda: {"commission": service().submit(commission_id, data)})

    @server.tool(description="退回当前交付版本并要求原接单人返工。", structured_output=True)
    def delegation_return(commission_id: str, delivery_id: str, note: str) -> dict[str, Any]:
        return call(lambda: {"commission": service().return_delivery(commission_id, delivery_id, note)})

    @server.tool(description="验收当前交付版本；旧版本必须保留且不能验收。", structured_output=True)
    def delegation_approve(commission_id: str, delivery_id: str, note: str = "") -> dict[str, Any]:
        return call(lambda: {"commission": service().approve_delivery(commission_id, delivery_id, note)})

    @server.tool(description="取消委托并提醒必须停止处理的人。", structured_output=True)
    def delegation_cancel(commission_id: str, note: str = "") -> dict[str, Any]:
        return call(lambda: {"commission": service().cancel(commission_id, note)})

    @server.tool(
        description="按 all/open/invitations/mine/published/review/attention 查询委托摘要。"
                    "attention 列出本人仍需处理的时效提醒，含已读。",
        structured_output=True,
    )
    def delegation_list(
        view: str = "all",
        query: str = "",
        repository_id: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        def operation():
            records = service().list_commissions(
                view, query=query, repository_id=repository_id, status=status
            )
            return {"commissions": records, "count": len(records)}

        return call(operation)

    @server.tool(description="读取委托完整记录、交付和历史。当前有效期限及提醒见 timing。", structured_output=True)
    def delegation_get(commission_id: str) -> dict[str, Any]:
        return call(lambda: service().details(commission_id))

    @server.tool(description="列出当前人员未读且仍可处理的提醒，包括接单到期、交付逾期和停滞。", structured_output=True)
    def delegation_inbox() -> dict[str, Any]:
        def operation():
            current = service()
            items = current.inbox(local.load_seen(current))
            return {"items": items, "count": len(items)}

        return call(operation)

    @server.tool(description="显式标记提醒已读；传事件 ID 或 all_events=true。", structured_output=True)
    def delegation_mark_read(event_ids: list[str] | None = None, all_events: bool = False) -> dict[str, Any]:
        def operation():
            current = service()
            ids = list(event_ids or [])
            if all_events and ids:
                raise DelegationError("不能同时指定事件 ID 和 all_events")
            if all_events:
                ids = [item["event"]["event_id"] for item in current.inbox(local.load_seen(current))]
            if not ids and not all_events:
                raise DelegationError("需要事件 ID 或 all_events=true")
            return local.mark_seen(current, ids)

        return call(operation)

    @server.tool(description="生成按需 Markdown 看板，不写共享文件。", structured_output=True)
    def delegation_render(query: str = "", repository_id: str | None = None, status: str | None = None) -> dict[str, Any]:
        def operation():
            current = service()
            records = current.list_commissions(query=query, repository_id=repository_id, status=status)
            return {"markdown": current.render_markdown(records), "count": len(records)}

        return call(operation)

    @server.tool(description="校验共享记录、schema 和跨对象引用。", structured_output=True)
    def delegation_validate() -> dict[str, Any]:
        return call(lambda: service().validate_all())

    @server.tool(
        description="Git 同步可能提交并推送。pull_only=true 仅快进拉取和校验。需启用 --allow-sync，每次调用前须得到用户明确授权。",
        structured_output=True,
    )
    def delegation_sync(pull_only: bool = False) -> dict[str, Any]:
        def operation():
            if not allow_sync:
                raise DelegationError(
                    "MCP 同步已禁用。经用户同意后可用 --allow-sync 启动服务，每次同步仍须用户明确授权。",
                    "sync_disabled",
                )
            return sync_board(service(), pull_only=pull_only)

        return call(operation)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="ai-delegate-mcp", description="AI 协作委托台 stdio MCP 服务", allow_abbrev=False
    )
    parser.add_argument("--config")
    parser.add_argument("--board")
    parser.add_argument("--person")
    parser.add_argument("--allow-sync", action="store_true", help="启用 Git 同步工具，每次调用仍须用户明确授权")
    args = parser.parse_args(argv)
    try:
        server = create_server(LocalConfig(args.config), args.board, args.person, allow_sync=args.allow_sync)
        server.run(transport="stdio")
        return 0
    except DelegationError as exc:
        print(f"错误 [{exc.code}]：{exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
