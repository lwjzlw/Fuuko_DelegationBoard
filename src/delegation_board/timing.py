"""可选时效约定。时间变化只影响当前视图，不改写委托或交付历史。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re

from .errors import DelegationError

DEADLINES = {"claim_by": "接单截止", "due_at": "交付期限"}
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", re.ASCII)


def _parse(value, field: str) -> datetime:
    if isinstance(value, str) and STAMP.fullmatch(value):
        try:
            return datetime.fromisoformat(value).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    raise DelegationError(f"{field} 须为有效的带时区时间，如 2030-03-01T18:00:00+08:00")


def _utc(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize(data, *, now: str | None = None) -> dict:
    """仅在发布时对照当前时间。读取已过期的有效约定必须仍然成功。"""
    if not isinstance(data, dict) or set(data) - DEADLINES.keys() - {"idle_days"}:
        raise DelegationError("spec.timing 须为对象，仅支持 claim_by、due_at、idle_days")
    result = {}
    for key in DEADLINES:
        if key in data:
            result[key] = _utc(_parse(data[key], key))
            if now and result[key] <= now:
                raise DelegationError(f"{key} 必须晚于当前时间")
    if "idle_days" in data:
        if type(data["idle_days"]) is not int or data["idle_days"] <= 0:
            raise DelegationError("idle_days 必须为正整数")
        result["idle_days"] = data["idle_days"]
    if "claim_by" in result and "due_at" in result and result["claim_by"] > result["due_at"]:
        raise DelegationError("接单截止不能晚于交付期限，请同时调整交付期限")
    return result


def update_deadlines(current: dict, changes, status: str, at: str) -> dict:
    if not isinstance(changes, dict) or not changes or set(changes) - DEADLINES.keys():
        raise DelegationError("请指定需要延长的 claim_by 或 due_at")
    if status not in {"available", "in_progress", "changes_requested", "in_review"}:
        raise DelegationError("已结束的委托不能续期", "invalid_state")
    if status != "available" and "claim_by" in changes:
        raise DelegationError("已接单，只能延长交付期限", "invalid_state")
    prior = normalize(current)
    patch = normalize(changes, now=_utc(_parse(at, "续期时间")))
    for key, value in patch.items():
        if value <= prior.get(key, ""):
            raise DelegationError(f"{key} 只能延长，不能缩短或重复设置")
    return normalize({**prior, **patch})


def _activity(record: dict) -> dict:
    """按事件顺序找当前负责方的最近操作，避免催问和改期把停滞清零。"""
    status = record["status"]
    for event in reversed(record["history"]):
        kind = event["type"]
        if status == "available":
            if kind in {"invited", "published"} or "claim_by" in event.get("deadline_extension", {}):
                return event
        elif status == "in_review":
            if kind == "submitted":
                return event
        elif kind in {"claimed", "returned"} or (
            kind == "progress" and "deadline_extension" not in event and event["actor_id"] == record["assignee_id"]
        ):
            return event
    return record["history"][0]


def effective_terms(record: dict) -> dict:
    terms = normalize(record["spec"].get("timing", {}))
    for event in record["history"]:
        if "deadline_extension" in event:
            terms.update(normalize(event["deadline_extension"]))
    return terms


def evaluate(record: dict, now: str) -> dict:
    """只使用本次查询的 UTC 时间，保留已结束委托的原始期限供回查。"""
    terms = effective_terms(record)
    status = record["status"]
    labels = []
    result = {**terms, "label": "", "claim_expired": False, "delivery_overdue": False, "idle": False}
    if not terms or status in {"approved", "cancelled"}:
        return result
    if status == "available" and "claim_by" in terms:
        result["claim_expired"] = now >= terms["claim_by"]
        labels.append(("接单已暂停 " if result["claim_expired"] else "接单截止 ") + terms["claim_by"])
    if "due_at" in terms and status != "in_review":
        result["delivery_overdue"] = now >= terms["due_at"] and not result["claim_expired"]
        prefix = "交付期限 "
        if result["delivery_overdue"]:
            prefix = "尚未接单，已过交付期限 " if status == "available" else "交付已逾期 "
        labels.append(prefix + terms["due_at"])
    if "idle_days" in terms and not result["claim_expired"]:
        activity = _activity(record)
        try:
            start = _parse(activity["at"], "活动时间")
            elapsed = _parse(now, "当前时间") - start
            if elapsed.days < 0:
                raise DelegationError("活动时间晚于当前时间")
        except DelegationError:
            # v1 曾允许非空的任意时间文本。一个无法判断的旧时间不应使整个看板失效。
            result["activity_unknown"] = True
            labels.append("活动时间待核")
        else:
            result["last_activity_at"] = _utc(start)
            result["idle"] = elapsed.days >= terms["idle_days"]
            if result["idle"]:
                result["idle_since"] = _utc(start + timedelta(days=terms["idle_days"]))
                state = {"in_review": "待验收", "available": "待接单"}.get(status, "无进展")
                labels.append(f"{state}已满 {elapsed.days} 天")
    result["label"] = " · ".join(labels)
    return result


def reminders(record: dict, timing: dict, actor: str):
    """为个人收件箱生成稳定 ID。已读只在本机保存，不生成共享事件。"""
    owner = record["requester_id"]
    worker = record["assignee_id"]
    active = record["status"] in {"in_progress", "changes_requested"}
    if actor != owner and (not active or actor != worker):
        return
    for action, key in (("claim_expired", "claim_by"), ("delivery_overdue", "due_at"), ("idle", "idle_since")):
        if not timing[action]:
            continue
        at = timing[key]
        anchor = record["current_delivery_id"] or ("claimed" if worker else "unclaimed")
        if action == "idle":
            anchor = _activity(record)["event_id"]
        identity = f"{record['commission_id']}|{anchor}|{action}|{at}"
        yield {
            "event_id": "evt_" + sha256(identity.encode()).hexdigest()[:32],
            "type": action,
            "at": at,
            "derived": True,
            "note": {
                "claim_expired": "接单已暂停，请复核需求后续期或取消。",
                "delivery_overdue": ("已过交付期限，仍可更新进展和提交成果。" if worker else
                                     "尚无人接单，交付期限已过，请核对需求和交付时间。"),
                "idle": "请跟进验收。" if record["status"] == "in_review" else "请确认委托是否仍需推进。",
            }[action],
        }
