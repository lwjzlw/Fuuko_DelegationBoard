"""Native ModelWorkbench adapter. Requires only the stdlib, even without the MCP extra."""
from __future__ import annotations

import inspect
import os
from typing import get_args, get_origin, get_type_hints

from .config import LocalConfig
from .mcp_server import register_tools
from .models import DelegationError


def _field(hint):
    if type(None) in get_args(hint):
        hint, = (item for item in get_args(hint) if item is not type(None))
    if get_origin(hint) is list:
        return {"type": "array", "items": _field(get_args(hint)[0])}
    return {"type": {str: "string", bool: "boolean", dict: "object"}[hint]}


class _Registry:
    def __init__(self, *, describe=False):
        self.describe = describe
        self.handlers = {}
        self.specs = []

    def tool(self, *, description, structured_output):
        def add(handler):
            self.handlers[handler.__name__] = handler
            if not self.describe:
                return handler
            hints = get_type_hints(handler)
            params = inspect.signature(handler).parameters
            schema = {
                "type": "object",
                "properties": {key: _field(hints[key]) for key in params},
                "required": [key for key, param in params.items() if param.default is inspect.Parameter.empty],
                "additionalProperties": False,
            }
            if handler.__name__ == "delegation_sync":
                text = description.replace("--allow-sync", "AI_DELEGATE_MW_ALLOW_SYNC=1")
            else:
                text = description
            self.specs.append({"name": handler.__name__, "description": text, "parameters": schema})
            return handler

        return add


_registry = _Registry(describe=True)
register_tools(_registry, None)  # schema discovery performs no user configuration I/O
SPECS = {"delegation_board": _registry.specs}


def call(native, name, arguments):
    if native.mode != "full":
        raise DelegationError("委托台工具只在 MW 完整模式可用", "mode")
    if name not in _registry.handlers:
        raise DelegationError("未知的委托工具", "arguments")
    registry = _Registry()
    enabled = os.environ.get("AI_DELEGATE_MW_ALLOW_SYNC") == "1"
    register_tools(registry, LocalConfig(), allow_sync=enabled)
    if name == "delegation_sync" and not enabled:
        raise DelegationError("MW 同步默认关闭。需在启动 MW 前设置 AI_DELEGATE_MW_ALLOW_SYNC=1，每次同步仍需授权。", "sync_disabled")
    if name in {"delegation_invite", "delegation_mark_read"}:
        ids = arguments.get("invitee_ids", arguments.get("event_ids", []))
        if not all(isinstance(value, str) for value in ids):
            raise DelegationError("人员或事件 ID 必须是字符串", "arguments")
    result = registry.handlers[name](**arguments)
    if not result["ok"]:
        raise DelegationError(result["error"]["message"], result["error"]["code"])
    data = result["data"]
    # A write may already have succeeded before MW enforces its result length limit.
    if "commission" in data and name not in {"delegation_get", "delegation_templates"}:
        record = data["commission"]
        data = {"commission": {key: record[key] for key in (
            "commission_id", "revision", "status", "assignee_id", "current_delivery_id", "approved_delivery_id"
        )}}
    return data
