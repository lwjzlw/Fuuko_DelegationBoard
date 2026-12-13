from __future__ import annotations

from datetime import datetime, timezone
import re
import uuid

from .errors import DelegationError
from .timing import normalize, update_deadlines

SCHEMA_VERSION = 1
STATUSES = ("available", "in_progress", "in_review", "changes_requested", "approved", "cancelled")
VISIBILITIES = ("open", "directed")
INVITATION_STATUSES = ("pending", "accepted", "declined")
CHECK_STATUSES = ("passed", "failed", "not_run")
EVENT_TYPES = (
    "published",
    "invited",
    "claimed",
    "declined",
    "progress",
    "submitted",
    "returned",
    "approved",
    "cancelled",
)
ID_RE = re.compile(r"^[a-z]+_[0-9a-f]{32}$")
COMMIT_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def require_dict(value, field: str) -> dict:
    if not isinstance(value, dict):
        raise DelegationError(f"{field} 必须是 JSON 对象")
    return value


def require_text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DelegationError(f"{field} 必须是非空字符串")
    return value.strip()


def optional_text(value, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise DelegationError(f"{field} 必须是字符串")
    return value.strip()


def string_list(value, field: str, *, required: bool = False) -> list[str]:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise DelegationError(f"{field} 必须是字符串数组")
    result = [require_text(item, f"{field}[]") for item in value]
    if required and not result:
        raise DelegationError(f"{field} 至少需要一项")
    if len(set(result)) != len(result):
        raise DelegationError(f"{field} 不能有重复项")
    return result


def validate_id(value, prefix: str, field: str) -> str:
    value = require_text(value, field)
    if not ID_RE.fullmatch(value) or not value.startswith(f"{prefix}_"):
        raise DelegationError(f"{field} 不是有效的 {prefix} ID")
    return value


def validate_commit(value, field: str) -> str:
    value = require_text(value, field).lower()
    if not COMMIT_RE.fullmatch(value):
        raise DelegationError(f"{field} 必须是完整的 40 位或 64 位 Git 提交哈希")
    return value


def check_schema(record: dict) -> None:
    if type(record.get("schema_version")) is not int or record["schema_version"] != SCHEMA_VERSION:
        raise DelegationError(
            f"不支持的 schema_version：{record.get('schema_version')!r}",
            "unsupported_schema",
        )


def make_board(name: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "board_id": new_id("brd"),
        "name": require_text(name, "name"),
        "created_at": utc_now(),
    }


def validate_board(record: dict) -> dict:
    require_dict(record, "board")
    check_schema(record)
    validate_id(record.get("board_id"), "brd", "board_id")
    require_text(record.get("name"), "board.name")
    require_text(record.get("created_at"), "board.created_at")
    return record


def make_person(display_name: str, notes: str = "") -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "person_id": new_id("per"),
        "display_name": require_text(display_name, "display_name"),
        "notes": optional_text(notes, "notes"),
        "created_at": utc_now(),
    }


def validate_person(record: dict) -> dict:
    require_dict(record, "person")
    check_schema(record)
    validate_id(record.get("person_id"), "per", "person_id")
    require_text(record.get("display_name"), "person.display_name")
    optional_text(record.get("notes"), "person.notes")
    require_text(record.get("created_at"), "person.created_at")
    return record


def make_repository(name: str, url: str = "", description: str = "") -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "repository_id": new_id("repo"),
        "name": require_text(name, "name"),
        "url": optional_text(url, "url"),
        "description": optional_text(description, "description"),
        "created_at": utc_now(),
    }


def validate_repository(record: dict) -> dict:
    require_dict(record, "repository")
    check_schema(record)
    validate_id(record.get("repository_id"), "repo", "repository_id")
    require_text(record.get("name"), "repository.name")
    optional_text(record.get("url"), "repository.url")
    optional_text(record.get("description"), "repository.description")
    require_text(record.get("created_at"), "repository.created_at")
    return record


def make_spec(data: dict | None, *, now: str | None = None) -> dict:
    data = require_dict(data or {}, "spec")
    allowed = {
        "goal",
        "context",
        "inputs",
        "in_scope",
        "out_of_scope",
        "deliverables",
        "acceptance_criteria",
        "validation_requirements",
        "budget",
        "stop_conditions",
        "timing",
    }
    unknown = set(data) - allowed
    if unknown:
        raise DelegationError("spec 含未知字段：" + ", ".join(sorted(unknown)))
    timing = normalize(data.get("timing", {}), now=now or utc_now())
    return {
        **({"timing": timing} if timing else {}),
        "goal": require_text(data.get("goal"), "spec.goal"),
        "context": optional_text(data.get("context"), "spec.context"),
        "inputs": string_list(data.get("inputs"), "spec.inputs"),
        "in_scope": string_list(data.get("in_scope"), "spec.in_scope"),
        "out_of_scope": string_list(data.get("out_of_scope"), "spec.out_of_scope"),
        "deliverables": string_list(data.get("deliverables"), "spec.deliverables"),
        "acceptance_criteria": string_list(
            data.get("acceptance_criteria"), "spec.acceptance_criteria", required=True
        ),
        "validation_requirements": string_list(
            data.get("validation_requirements"), "spec.validation_requirements"
        ),
        "budget": optional_text(data.get("budget"), "spec.budget"),
        "stop_conditions": string_list(data.get("stop_conditions"), "spec.stop_conditions"),
    }


def validate_spec(record: dict) -> dict:
    require_dict(record, "spec")
    normalize(record.get("timing", {}))
    require_text(record.get("goal"), "spec.goal")
    optional_text(record.get("context"), "spec.context")
    for field in (
        "inputs",
        "in_scope",
        "out_of_scope",
        "deliverables",
        "validation_requirements",
        "stop_conditions",
    ):
        string_list(record.get(field), f"spec.{field}")
    string_list(record.get("acceptance_criteria"), "spec.acceptance_criteria", required=True)
    optional_text(record.get("budget"), "spec.budget")
    return record


def make_event(
    event_type: str,
    actor_id: str,
    from_status: str | None,
    to_status: str,
    *,
    delivery_id: str | None = None,
    note: str = "",
    recipients: list[str] | None = None,
    at: str | None = None,
) -> dict:
    if event_type not in EVENT_TYPES:
        raise DelegationError(f"未知事件类型：{event_type}")
    return {
        "event_id": new_id("evt"),
        "type": event_type,
        "at": at or utc_now(),
        "actor_id": actor_id,
        "from_status": from_status,
        "to_status": to_status,
        "delivery_id": delivery_id,
        "note": optional_text(note, "note"),
        "recipients": list(recipients or []),
    }


def validate_event(record: dict) -> dict:
    require_dict(record, "event")
    for key in ("from_status", "delivery_id", "recipients"):
        if key not in record:
            raise DelegationError(f"事件缺少字段：{key}")
    validate_id(record.get("event_id"), "evt", "event.event_id")
    if record.get("type") not in EVENT_TYPES:
        raise DelegationError(f"未知事件类型：{record.get('type')}")
    validate_id(record.get("actor_id"), "per", "event.actor_id")
    require_text(record.get("at"), "event.at")
    if record.get("from_status") is not None and record.get("from_status") not in STATUSES:
        raise DelegationError("event.from_status 无效")
    if record.get("to_status") not in STATUSES:
        raise DelegationError("event.to_status 无效")
    if record.get("delivery_id") is not None:
        validate_id(record.get("delivery_id"), "dlv", "event.delivery_id")
    optional_text(record.get("note"), "event.note")
    if not isinstance(record["recipients"], list):
        raise DelegationError("event.recipients 必须是数组")
    for person_id in string_list(record["recipients"], "event.recipients"):
        validate_id(person_id, "per", "event.recipients[]")
    return record


def make_commission(data: dict, requester_id: str, base_revision: str) -> dict:
    require_dict(data, "commission")
    allowed = {"title", "repository_id", "base_revision", "visibility", "invitee_ids", "spec"}
    unknown = set(data) - allowed
    if unknown:
        raise DelegationError("委托含未知字段：" + ", ".join(sorted(unknown)))
    visibility = data.get("visibility") or ("directed" if data.get("invitee_ids") else "open")
    if visibility not in VISIBILITIES:
        raise DelegationError("visibility 必须是 open 或 directed")
    invitee_ids = string_list(data.get("invitee_ids"), "invitee_ids")
    for person_id in invitee_ids:
        validate_id(person_id, "per", "invitee_ids[]")
    if visibility == "directed" and not invitee_ids:
        raise DelegationError("定向委托至少需要一位受邀人")
    if visibility == "open" and invitee_ids:
        raise DelegationError("开放委托不能同时填写 invitee_ids")
    now = utc_now()
    commission_id = new_id("com")
    record = {
        "schema_version": SCHEMA_VERSION,
        "commission_id": commission_id,
        "revision": 1,
        "title": require_text(data.get("title"), "title"),
        "requester_id": requester_id,
        "repository_id": validate_id(data.get("repository_id"), "repo", "repository_id"),
        "base_revision": validate_commit(base_revision, "base_revision"),
        "visibility": visibility,
        "invitee_ids": invitee_ids,
        "invitations": [
            {
                "person_id": person_id,
                "status": "pending",
                "invited_at": now,
                "responded_at": None,
            }
            for person_id in invitee_ids
        ],
        "spec": make_spec(data.get("spec"), now=now),
        "status": "available",
        "assignee_id": None,
        "deliveries": [],
        "current_delivery_id": None,
        "approved_delivery_id": None,
        "created_at": now,
        "updated_at": now,
        "history": [],
    }
    record["history"].append(
        make_event(
            "published",
            requester_id,
            None,
            "available",
            at=now,
            recipients=invitee_ids if visibility == "directed" else [],
        )
    )
    return record


def make_delivery(data: dict, submitter_id: str, version: int, target_repository_id: str, result_revision: str) -> dict:
    require_dict(data, "delivery")
    allowed = {"summary", "result_revision", "ref", "artifacts", "checks"}
    unknown = set(data) - allowed
    if unknown:
        raise DelegationError("交付含未知字段：" + ", ".join(sorted(unknown)))
    raw_artifacts = data.get("artifacts", [])
    if not isinstance(raw_artifacts, list):
        raise DelegationError("artifacts 必须是数组")
    artifacts = []
    for index, item in enumerate(raw_artifacts):
        item = require_dict(item, f"artifacts[{index}]")
        unknown = set(item) - {"label", "uri", "repository_id"}
        if unknown:
            raise DelegationError("成果链接含未知字段：" + ", ".join(sorted(unknown)))
        repository_id = item.get("repository_id") or target_repository_id
        artifacts.append(
            {
                "label": optional_text(item.get("label"), "artifacts.label"),
                "uri": require_text(item.get("uri"), "artifacts.uri"),
                "repository_id": validate_id(repository_id, "repo", "artifacts.repository_id"),
            }
        )
    raw_checks = data.get("checks", [])
    if not isinstance(raw_checks, list):
        raise DelegationError("checks 必须是数组")
    checks = []
    for index, item in enumerate(raw_checks):
        item = require_dict(item, f"checks[{index}]")
        unknown = set(item) - {"name", "status", "details"}
        if unknown:
            raise DelegationError("验证结果含未知字段：" + ", ".join(sorted(unknown)))
        status = require_text(item.get("status"), "checks.status")
        if status not in CHECK_STATUSES:
            raise DelegationError("checks.status 必须是 passed、failed 或 not_run")
        checks.append(
            {
                "name": require_text(item.get("name"), "checks.name"),
                "status": status,
                "details": optional_text(item.get("details"), "checks.details"),
            }
        )
    if not result_revision and not artifacts:
        raise DelegationError("交付至少需要 result_revision 或一项 artifacts")
    return {
        "delivery_id": new_id("dlv"),
        "version": version,
        "submitter_id": submitter_id,
        "result_revision": validate_commit(result_revision, "result_revision") if result_revision else "",
        "ref": optional_text(data.get("ref"), "ref"),
        "summary": require_text(data.get("summary"), "summary"),
        "artifacts": artifacts,
        "checks": checks,
        "submitted_at": utc_now(),
    }


def validate_delivery(record: dict, expected_version: int) -> dict:
    require_dict(record, "delivery")
    validate_id(record.get("delivery_id"), "dlv", "delivery.delivery_id")
    if type(record.get("version")) is not int or record["version"] != expected_version:
        raise DelegationError("交付版本必须从 1 开始连续递增")
    validate_id(record.get("submitter_id"), "per", "delivery.submitter_id")
    result_revision = optional_text(record.get("result_revision"), "delivery.result_revision")
    if result_revision:
        validate_commit(result_revision, "delivery.result_revision")
    optional_text(record.get("ref"), "delivery.ref")
    require_text(record.get("summary"), "delivery.summary")
    require_text(record.get("submitted_at"), "delivery.submitted_at")
    artifacts = record.get("artifacts")
    if not isinstance(artifacts, list):
        raise DelegationError("delivery.artifacts 必须是数组")
    for item in artifacts:
        require_dict(item, "delivery.artifacts[]")
        optional_text(item.get("label"), "delivery.artifacts.label")
        require_text(item.get("uri"), "delivery.artifacts.uri")
        validate_id(item.get("repository_id"), "repo", "delivery.artifacts.repository_id")
    checks = record.get("checks")
    if not isinstance(checks, list):
        raise DelegationError("delivery.checks 必须是数组")
    for item in checks:
        require_dict(item, "delivery.checks[]")
        require_text(item.get("name"), "delivery.checks.name")
        if item.get("status") not in CHECK_STATUSES:
            raise DelegationError("delivery.checks.status 无效")
        optional_text(item.get("details"), "delivery.checks.details")
    if not result_revision and not artifacts:
        raise DelegationError("交付至少需要成果版本或成果链接")
    return record


def validate_commission(record: dict) -> dict:
    require_dict(record, "commission")
    check_schema(record)
    validate_id(record.get("commission_id"), "com", "commission_id")
    if type(record.get("revision")) is not int or record["revision"] < 1:
        raise DelegationError("commission.revision 必须是正整数")
    for key in ("assignee_id", "current_delivery_id", "approved_delivery_id"):
        if key not in record:
            raise DelegationError(f"委托缺少字段：{key}")
    require_text(record.get("title"), "commission.title")
    validate_id(record.get("requester_id"), "per", "requester_id")
    validate_id(record.get("repository_id"), "repo", "repository_id")
    validate_commit(record.get("base_revision"), "base_revision")
    if record.get("visibility") not in VISIBILITIES:
        raise DelegationError("commission.visibility 无效")
    if record.get("status") not in STATUSES:
        raise DelegationError("commission.status 无效")
    validate_spec(record.get("spec"))
    if not isinstance(record.get("invitee_ids"), list):
        raise DelegationError("invitee_ids 必须是数组")
    invitee_ids = string_list(record["invitee_ids"], "invitee_ids")
    for person_id in invitee_ids:
        validate_id(person_id, "per", "invitee_ids[]")
    if record["visibility"] == "directed" and not invitee_ids:
        raise DelegationError("定向委托缺少受邀人")
    if record["visibility"] == "open" and invitee_ids:
        raise DelegationError("开放委托不能有受邀人")
    invitations = record.get("invitations")
    if not isinstance(invitations, list):
        raise DelegationError("invitations 必须是数组")
    if [item.get("person_id") for item in invitations if isinstance(item, dict)] != invitee_ids:
        raise DelegationError("invitations 与 invitee_ids 不一致")
    for item in invitations:
        require_dict(item, "invitation")
        validate_id(item.get("person_id"), "per", "invitation.person_id")
        if item.get("status") not in INVITATION_STATUSES:
            raise DelegationError("invitation.status 无效")
        require_text(item.get("invited_at"), "invitation.invited_at")
        if (item["status"] == "pending") != (item.get("responded_at") is None):
            raise DelegationError("邀请状态与 responded_at 不一致")
        if item.get("responded_at") is not None:
            require_text(item.get("responded_at"), "invitation.responded_at")
    assignee_id = record.get("assignee_id")
    if assignee_id is not None:
        validate_id(assignee_id, "per", "assignee_id")
    deliveries = record.get("deliveries")
    if not isinstance(deliveries, list):
        raise DelegationError("deliveries 必须是数组")
    delivery_ids = []
    for index, delivery in enumerate(deliveries, 1):
        validate_delivery(delivery, index)
        delivery_ids.append(delivery["delivery_id"])
    if len(set(delivery_ids)) != len(delivery_ids):
        raise DelegationError("交付 ID 重复")
    _validate_history(record)
    require_text(record.get("created_at"), "created_at")
    require_text(record.get("updated_at"), "updated_at")
    return record


def _validate_history(record: dict) -> None:
    """按数组顺序重放 v1 事件，独立核对快照。不同机器的时钟无需同步。"""
    history = record.get("history")
    if not isinstance(history, list) or not history:
        raise DelegationError("history 至少需要发布事件")
    if len(history) != record["revision"]:
        raise DelegationError("commission.revision 必须等于历史事件数")

    requester = record["requester_id"]
    timing = record["spec"].get("timing", {})
    directed = record["visibility"] == "directed"
    invitations = {}
    event_ids = set()
    status = assignee = current = None
    deliveries = iter(record["deliveries"])

    def check(condition: bool, reason: str) -> None:
        if not condition:
            raise DelegationError(f"history[{index}] {kind}：{reason}", "invalid_record")

    for index, event in enumerate(history):
        validate_event(event)
        kind, actor = event["type"], event["actor_id"]
        recipients = set(event["recipients"])

        check(event["event_id"] not in event_ids, "事件 ID 重复")
        event_ids.add(event["event_id"])
        check((index == 0) == (kind == "published"), "首条须为发布，且不得重复发布")
        check(status not in ("approved", "cancelled"), "已结束的委托不能再变更")
        check(event["from_status"] == status, "与前一状态不衔接")
        if "deadline_extension" in event:
            check(kind == "progress" and actor == requester, "续期必须由发布人记录")
            timing = update_deadlines(timing, event["deadline_extension"], status, event["at"])
        if kind in ("published", "invited", "returned", "approved", "cancelled"):
            check(actor == requester, "操作人必须是发布人")
        if kind not in ("submitted", "returned", "approved"):
            check(event["delivery_id"] is None, "此事件不能引用交付")

        expected = set()
        if kind in ("published", "invited"):
            if kind == "invited":
                check(status == "available" and directed, "只能补发待接单的定向邀请")
            check(bool(recipients) == directed, "邀请名单与可见性不符")
            for person in recipients:
                check(invitations.get(person) in (None, "declined"), "重复邀请")
                invitations[person] = "pending"
            expected = recipients
            status = "available"
        elif kind in ("declined", "claimed"):
            check(status == "available", "委托不可接单")
            if directed or kind == "declined":
                check(invitations.get(actor) == "pending", "操作人无待处理邀请")
                invitations[actor] = "declined" if kind == "declined" else "accepted"
            if kind == "claimed":
                assignee = actor
                status = "in_progress"
            elif "pending" not in invitations.values():
                expected = {requester}
        elif kind == "progress":
            check(actor in (requester, assignee), "只有委托双方能记录进展")
            require_text(event.get("note"), "progress.note")
        elif kind == "submitted":
            check(status in ("in_progress", "changes_requested"), "此状态不能提交")
            delivery = next(deliveries, None)
            check(delivery is not None, "缺少对应交付")
            check(actor == assignee == delivery["submitter_id"], "提交人与接单人不一致")
            current = delivery["delivery_id"]
            check(event["delivery_id"] == current, "交付版本顺序不符")
            check(event.get("note") == delivery["summary"], "提交事件与交付摘要不符")
            expected = {requester}
            status = "in_review"
        elif kind in ("returned", "approved"):
            check(status == "in_review" and event["delivery_id"] == current, "必须处理当前待验收交付")
            if kind == "returned":
                require_text(event.get("note"), "returned.note")
                expected = {assignee}
                status = "changes_requested"
            else:
                status = "approved"
        elif kind == "cancelled":
            pending = {person for person, state in invitations.items() if state == "pending"}
            expected = {assignee} if assignee else pending
            # 早期 v1 在接单后取消时仍通知其他待处理邀请的收件人。
            if assignee and recipients == expected | pending:
                expected = recipients
            status = "cancelled"
        check(event["to_status"] == status, "目标状态不符")
        check(recipients == expected, "收件人与委托角色不符")

    if status != record["status"] or assignee != record["assignee_id"]:
        raise DelegationError("委托状态或接单人与历史不符")
    if invitations != {item["person_id"]: item["status"] for item in record["invitations"]}:
        raise DelegationError("邀请名单或应答与历史不符")
    if next(deliveries, None) is not None or current != record["current_delivery_id"]:
        raise DelegationError("交付或 current_delivery_id 与历史不符")
    if record["approved_delivery_id"] != (current if status == "approved" else None):
        raise DelegationError("approved_delivery_id 与历史不符")
