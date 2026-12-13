from __future__ import annotations

import json
from pathlib import Path
import subprocess

from .models import (
    COMMIT_RE,
    DelegationError,
    make_commission,
    make_delivery,
    make_event,
    make_person,
    make_repository,
    optional_text,
    require_dict,
    require_text,
    string_list,
    utc_now,
    validate_commit,
    validate_id,
)
from .storage import BoardStore
from .timing import DEADLINES, effective_terms, evaluate, reminders, update_deadlines

STATUS_LABELS = {
    "available": "待接单",
    "in_progress": "进行中",
    "in_review": "待验收",
    "changes_requested": "待返工",
    "approved": "已验收",
    "cancelled": "已取消",
}


class BoardService:
    def __init__(self, store: BoardStore, actor_id: str | None = None, repository_paths: dict | None = None):
        self.store = store
        self.actor_id = actor_id
        self.repository_paths = repository_paths or {}
        self.store.load_board()

    def _actor(self) -> str:
        if not self.actor_id:
            raise DelegationError("尚未配置当前人员，请先 person register，再 config set --person-id per_ID", "config")
        validate_id(self.actor_id, "per", "person_id")
        self.store.load_person(self.actor_id)
        return self.actor_id

    def _requester(self, record: dict) -> str:
        actor = self._actor()
        if record["requester_id"] != actor:
            raise DelegationError("只有发布人可以执行此操作", "not_requester")
        return actor

    def _assignee(self, record: dict) -> str:
        actor = self._actor()
        if record.get("assignee_id") != actor:
            raise DelegationError("只有当前接单人可以执行此操作", "not_assignee")
        return actor

    def _resolve_revision(self, repository_id: str, value) -> str:
        value = require_text(value, "revision")
        if COMMIT_RE.fullmatch(value.lower()):
            return value.lower()
        local_path = self.repository_paths.get(repository_id)
        if not local_path:
            raise DelegationError(
                f"非完整提交哈希需要先用 config set --repository {repository_id}=PATH 登记本机路径",
                "config",
            )
        try:
            result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(Path(local_path).expanduser().resolve()),
                    "rev-parse",
                    "--verify",
                    "--end-of-options",
                    f"{value}^{{commit}}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DelegationError(f"无法解析 Git 版本：{exc}", "git") from None
        if result.returncode != 0:
            raise DelegationError(
                "无法解析 Git 版本：" + (result.stderr.strip() or result.stdout.strip() or value),
                "git",
            )
        return validate_commit(result.stdout.strip(), "resolved_revision")

    def register_person(self, display_name: str, notes: str = "") -> dict:
        with self.store.lock():
            record = make_person(display_name, notes)
            self.store.save_person(record)
            return record

    def register_repository(self, name: str, url: str = "", description: str = "") -> dict:
        with self.store.lock():
            record = make_repository(name, url, description)
            self.store.save_repository(record)
            return record

    def publish(self, data: dict) -> dict:
        with self.store.lock():
            actor = self._actor()
            data = require_dict(data, "commission")
            self.store.load_repository(data.get("repository_id"))
            for person_id in string_list(data.get("invitee_ids"), "invitee_ids"):
                self.store.load_person(person_id)
            base = self._resolve_revision(data.get("repository_id"), data.get("base_revision"))
            record = make_commission(data, actor, base)
            self.store.save_commission(record)
            return record

    def invite(self, commission_id: str, invitee_ids: list[str], note: str = "") -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            self._requester(record)
            if record["status"] != "available" or record["visibility"] != "directed":
                raise DelegationError("只有待接单的定向委托可以补发邀请", "invalid_state")
            invitee_ids = string_list(invitee_ids, "invitee_ids", required=True)
            changed = []
            now = utc_now()
            self._check_claim_period(record, now)
            for person_id in invitee_ids:
                validate_id(person_id, "per", "invitee_ids[]")
                self.store.load_person(person_id)
                existing = next(
                    (item for item in record["invitations"] if item["person_id"] == person_id),
                    None,
                )
                if existing is None:
                    record["invitee_ids"].append(person_id)
                    record["invitations"].append(
                        {
                            "person_id": person_id,
                            "status": "pending",
                            "invited_at": now,
                            "responded_at": None,
                        }
                    )
                    changed.append(person_id)
                elif existing["status"] == "declined":
                    existing.update(status="pending", invited_at=now, responded_at=None)
                    changed.append(person_id)
            if not changed:
                raise DelegationError("所选人员都已有待处理或已接受的邀请", "invalid_state")
            self._append_event(record, "invited", record["requester_id"], "available", "available", note=note, recipients=changed)
            self.store.save_commission(record)
            return record

    @staticmethod
    def _check_claim_period(record: dict, now: str) -> None:
        if evaluate(record, now)["claim_expired"]:
            raise DelegationError("接单期限已过，请联系发布人续期后再接单或补发邀请", "claim_expired")

    def claim(self, commission_id: str) -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._actor()
            if record["status"] != "available":
                raise DelegationError("该委托已被接单或当前不可接单", "already_claimed")
            invitation = None
            if record["visibility"] == "directed":
                invitation = next(
                    (
                        item
                        for item in record["invitations"]
                        if item["person_id"] == actor and item["status"] == "pending"
                    ),
                    None,
                )
                if invitation is None:
                    raise DelegationError("当前人员没有此委托的待处理邀请", "not_invited")
            now = utc_now()
            self._check_claim_period(record, now)
            record["status"] = "in_progress"
            record["assignee_id"] = actor
            if invitation is not None:
                invitation["status"] = "accepted"
                invitation["responded_at"] = now
            self._append_event(record, "claimed", actor, "available", "in_progress", at=now)
            self.store.save_commission(record)
            return record

    def decline(self, commission_id: str, note: str = "") -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._actor()
            if record["status"] != "available" or record["visibility"] != "directed":
                raise DelegationError("当前没有可拒绝的定向邀请", "invalid_state")
            invitation = next(
                (
                    item
                    for item in record["invitations"]
                    if item["person_id"] == actor and item["status"] == "pending"
                ),
                None,
            )
            if invitation is None:
                raise DelegationError("当前人员没有待处理邀请", "not_invited")
            invitation["status"] = "declined"
            invitation["responded_at"] = utc_now()
            still_pending = any(item["status"] == "pending" for item in record["invitations"])
            self._append_event(
                record,
                "declined",
                actor,
                "available",
                "available",
                note=note,
                recipients=[] if still_pending else [record["requester_id"]],
            )
            self.store.save_commission(record)
            return record

    def progress(self, commission_id: str, note: str) -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._actor()
            if actor not in {record["requester_id"], record.get("assignee_id")}:
                raise DelegationError("只有发布人或接单人可以记录进展", "not_participant")
            if record["status"] in {"approved", "cancelled"}:
                raise DelegationError("已结束的委托不能记录进展", "invalid_state")
            self._append_event(
                record,
                "progress",
                actor,
                record["status"],
                record["status"],
                note=require_text(note, "note"),
            )
            self.store.save_commission(record)
            return record

    def extend(self, commission_id: str, *, claim_by: str | None = None, due_at: str | None = None) -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._requester(record)
            now = utc_now()
            changes = {k: v for k, v in {"claim_by": claim_by, "due_at": due_at}.items() if v is not None}
            status = record["status"]
            terms = update_deadlines(effective_terms(record), changes, status, now)
            note = "调整期限，" + "，".join(f"{DEADLINES[k]} {terms[k]}" for k in changes)
            self._append_event(record, "progress", actor, status, status, note=note, at=now)
            # v1 客户端保留进展事件的附加信息，原始 spec 永远不改。
            record["history"][-1]["deadline_extension"] = {k: terms[k] for k in changes}
            self.store.save_commission(record)
            return record

    def submit(self, commission_id: str, data: dict) -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._assignee(record)
            if record["status"] not in {"in_progress", "changes_requested"}:
                raise DelegationError("只有进行中或待返工的委托可以提交", "invalid_state")
            data = require_dict(data, "delivery")
            raw_revision = optional_text(data.get("result_revision"), "result_revision")
            result_revision = (
                self._resolve_revision(record["repository_id"], raw_revision) if raw_revision else ""
            )
            delivery = make_delivery(
                data,
                actor,
                len(record["deliveries"]) + 1,
                record["repository_id"],
                result_revision,
            )
            for artifact in delivery["artifacts"]:
                self.store.load_repository(artifact["repository_id"])
            previous = record["status"]
            record["deliveries"].append(delivery)
            record["current_delivery_id"] = delivery["delivery_id"]
            record["status"] = "in_review"
            self._append_event(
                record,
                "submitted",
                actor,
                previous,
                "in_review",
                delivery_id=delivery["delivery_id"],
                note=delivery["summary"],
                recipients=[record["requester_id"]],
            )
            self.store.save_commission(record)
            return record

    def return_delivery(self, commission_id: str, delivery_id: str, note: str) -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._requester(record)
            if record["status"] != "in_review":
                raise DelegationError("只有待验收委托可以退回", "invalid_state")
            if record["current_delivery_id"] != delivery_id:
                raise DelegationError("只能退回当前交付版本", "stale_delivery")
            self._append_event(
                record,
                "returned",
                actor,
                "in_review",
                "changes_requested",
                delivery_id=delivery_id,
                note=require_text(note, "note"),
                recipients=[record["assignee_id"]],
            )
            record["status"] = "changes_requested"
            self.store.save_commission(record)
            return record

    def approve_delivery(self, commission_id: str, delivery_id: str, note: str = "") -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._requester(record)
            if record["status"] != "in_review":
                raise DelegationError("只有待验收委托可以验收", "invalid_state")
            if record["current_delivery_id"] != delivery_id:
                raise DelegationError("只能验收当前交付版本；旧版本保留在历史中", "stale_delivery")
            record["status"] = "approved"
            record["approved_delivery_id"] = delivery_id
            self._append_event(
                record,
                "approved",
                actor,
                "in_review",
                "approved",
                delivery_id=delivery_id,
                note=note,
            )
            self.store.save_commission(record)
            return record

    def cancel(self, commission_id: str, note: str = "") -> dict:
        with self.store.lock():
            record = self.store.load_commission(commission_id)
            actor = self._requester(record)
            if record["status"] in {"approved", "cancelled"}:
                raise DelegationError("已验收或已取消的委托不能取消", "invalid_state")
            recipients = []
            if record.get("assignee_id"):
                recipients.append(record["assignee_id"])
            else:
                recipients.extend(
                    item["person_id"] for item in record["invitations"] if item["status"] == "pending"
                )
            previous = record["status"]
            record["status"] = "cancelled"
            self._append_event(
                record,
                "cancelled",
                actor,
                previous,
                "cancelled",
                note=note,
                recipients=recipients,
            )
            self.store.save_commission(record)
            return record

    @staticmethod
    def _append_event(
        record: dict,
        event_type: str,
        actor: str,
        from_status: str,
        to_status: str,
        *,
        delivery_id: str | None = None,
        note: str = "",
        recipients: list[str] | None = None,
        at: str | None = None,
    ) -> None:
        record["history"].append(
            make_event(
                event_type,
                actor,
                from_status,
                to_status,
                delivery_id=delivery_id,
                note=note,
                recipients=recipients,
                at=at or utc_now(),
            )
        )
        record["revision"] += 1
        record["updated_at"] = record["history"][-1]["at"]

    def get(self, commission_id: str) -> dict:
        return self.store.load_commission(commission_id)

    def details(self, commission_id: str) -> dict:
        record = self.get(commission_id)
        return {"commission": record, "timing": evaluate(record, utc_now())}

    def list_commissions(
        self,
        view: str = "all",
        *,
        query: str = "",
        repository_id: str | None = None,
        status: str | None = None,
    ) -> list[dict]:
        if view not in {"all", "open", "invitations", "mine", "published", "review", "attention"}:
            raise DelegationError(f"未知查询视图：{view}")
        if status and status not in STATUS_LABELS:
            raise DelegationError(f"未知委托状态：{status}")
        actor = self._actor() if view not in {"all", "open"} else self.actor_id
        records = self.store.list_commissions()
        if query:
            people = {item["person_id"]: item for item in self.store.list_people()}
            repositories = {item["repository_id"]: item for item in self.store.list_repositories()}
        result = []
        now = utc_now()
        for record in records:
            if view == "open" and not (record["status"] == "available" and record["visibility"] == "open"):
                continue
            if view == "invitations" and not any(
                item["person_id"] == actor for item in record["invitations"]
            ):
                continue
            if view == "mine" and record.get("assignee_id") != actor:
                continue
            if view == "published" and record["requester_id"] != actor:
                continue
            if view == "review" and not (
                record["requester_id"] == actor and record["status"] == "in_review"
            ):
                continue
            if repository_id and record["repository_id"] != repository_id:
                continue
            if status and record["status"] != status:
                continue
            if query:
                related = [
                    people.get(record["requester_id"]), people.get(record.get("assignee_id")),
                    repositories.get(record["repository_id"]),
                ]
                haystack = json.dumps([record, related], ensure_ascii=False).casefold()
                if query.casefold() not in haystack:
                    continue
            summary = self.summary(record, now)
            timing = summary["timing"]
            if view == "open" and timing["claim_expired"]:
                continue
            if view == "invitations" and summary["invitation_status"] == "pending" and (
                timing["claim_expired"] or record["status"] != "available"
            ):
                continue
            if view == "attention" and not any(reminders(record, timing, actor)):
                continue
            result.append(summary)
        result.sort(key=lambda item: item["updated_at"], reverse=True)
        return result

    def summary(self, record: dict, now: str | None = None) -> dict:
        invitation_status = None
        if self.actor_id:
            invitation = next(
                (item for item in record["invitations"] if item["person_id"] == self.actor_id),
                None,
            )
            invitation_status = invitation["status"] if invitation else None
        return {
            "commission_id": record["commission_id"],
            "revision": record["revision"],
            "title": record["title"],
            "status": record["status"],
            "visibility": record["visibility"],
            "requester_id": record["requester_id"],
            "repository_id": record["repository_id"],
            "assignee_id": record["assignee_id"],
            "current_delivery_id": record["current_delivery_id"],
            "invitation_status": invitation_status,
            "updated_at": record["updated_at"],
            "timing": evaluate(record, now or utc_now()),
        }

    def inbox(self, seen: set[str]) -> list[dict]:
        actor = self._actor()
        latest = {}
        now = utc_now()
        for record in self.store.list_commissions():
            summary = self.summary(record, now)
            timing = summary["timing"]
            for event in reminders(record, timing, actor):
                latest[(record["commission_id"], event["type"])] = {
                    "action": event["type"], "commission": summary, "event": event,
                }
            if timing["claim_expired"]:
                continue
            for event in record["history"]:
                if "deadline_extension" in event:
                    # 用续期事件的独立 ID 更新已读邀请，不改旧版协议的收件人。
                    action = None
                    if record["status"] == "available" and summary["invitation_status"] == "pending":
                        action = "invitation"
                    elif (record["status"] in {"in_progress", "changes_requested"}
                          and record["assignee_id"] == actor != record["requester_id"]
                          and event["from_status"] != "available" and not timing["delivery_overdue"]):
                        action = "deadline_extended"
                    if action:
                        latest[(record["commission_id"], action)] = {
                            "action": action, "commission": summary, "event": event,
                        }
                    continue
                if actor not in event["recipients"]:
                    continue
                if not self._event_actionable(record, event, actor):
                    continue
                action = {
                    "published": "invitation",
                    "invited": "invitation",
                    "submitted": "review",
                    "returned": "rework",
                    "declined": "reassign",
                    "cancelled": "cancelled",
                }.get(event["type"])
                if action:
                    latest[(record["commission_id"], action)] = {
                        "action": action,
                        "commission": summary,
                        "event": event,
                    }
        # Marking the latest invitation read must not revive an earlier round.
        unread = (item for item in latest.values() if item["event"]["event_id"] not in seen)
        return sorted(unread, key=lambda item: item["event"]["at"], reverse=True)

    @staticmethod
    def _event_actionable(record: dict, event: dict, actor: str) -> bool:
        if event["type"] in {"published", "invited"}:
            return (
                record["status"] == "available"
                and record["visibility"] == "directed"
                and any(
                    item["person_id"] == actor and item["status"] == "pending"
                    for item in record["invitations"]
                )
            )
        if event["type"] == "submitted":
            return (
                record["status"] == "in_review"
                and record["requester_id"] == actor
                and record["current_delivery_id"] == event["delivery_id"]
            )
        if event["type"] == "returned":
            return (
                record["status"] == "changes_requested"
                and record.get("assignee_id") == actor
                and record["current_delivery_id"] == event["delivery_id"]
            )
        if event["type"] == "declined":
            return (
                record["status"] == "available"
                and record["visibility"] == "directed"
                and record["requester_id"] == actor
                and not any(item["status"] == "pending" for item in record["invitations"])
            )
        if event["type"] == "cancelled":
            return record["status"] == "cancelled" and record.get("assignee_id") in (None, actor)
        return False

    def validate_all(self) -> dict:
        return self.validate_snapshot(
            self.store.load_board(), self.store.list_people(),
            self.store.list_repositories(), self.store.list_commissions(),
        )

    @staticmethod
    def validate_snapshot(board: dict, people: list[dict], repositories: list[dict], commissions: list[dict]) -> dict:
        person_ids = {item["person_id"] for item in people}
        repository_ids = {item["repository_id"] for item in repositories}
        event_ids, delivery_ids = set(), set()
        for record in commissions:
            if record["requester_id"] not in person_ids:
                raise DelegationError(f"{record['commission_id']} 引用了不存在的发布人", "invalid_record")
            if record["repository_id"] not in repository_ids:
                raise DelegationError(f"{record['commission_id']} 引用了不存在的仓库", "invalid_record")
            for person_id in record["invitee_ids"]:
                if person_id not in person_ids:
                    raise DelegationError(f"{record['commission_id']} 引用了不存在的受邀人", "invalid_record")
            if record.get("assignee_id") and record["assignee_id"] not in person_ids:
                raise DelegationError(f"{record['commission_id']} 引用了不存在的接单人", "invalid_record")
            for delivery in record["deliveries"]:
                if delivery["delivery_id"] in delivery_ids:
                    raise DelegationError("不同委托间的交付 ID 重复", "invalid_record")
                delivery_ids.add(delivery["delivery_id"])
                if delivery["submitter_id"] not in person_ids:
                    raise DelegationError("交付引用了不存在的提交人", "invalid_record")
                for artifact in delivery["artifacts"]:
                    if artifact["repository_id"] not in repository_ids:
                        raise DelegationError("成果链接引用了不存在的仓库", "invalid_record")
            for event in record["history"]:
                if event["event_id"] in event_ids:
                    raise DelegationError("不同委托间的事件 ID 重复", "invalid_record")
                event_ids.add(event["event_id"])
                if event["actor_id"] not in person_ids or any(
                    person_id not in person_ids for person_id in event["recipients"]
                ):
                    raise DelegationError("历史事件引用了不存在的人员", "invalid_record")
        return {
            "board_id": board["board_id"],
            "people": len(people),
            "repositories": len(repositories),
            "commissions": len(commissions),
            "valid": True,
        }

    def render_markdown(self, records: list[dict]) -> str:
        people = {item["person_id"]: item["display_name"] for item in self.store.list_people()}
        repositories = {item["repository_id"]: item["name"] for item in self.store.list_repositories()}
        lines = [
            "# AI 协作委托看板",
            "",
            f"共 {len(records)} 项。ID 是操作的唯一依据；此文件可随时重建，不必提交。",
            "",
            "| 状态 | 标题 | 时效 | 发布人 | 接单人 | 仓库 | 委托 ID | 更新时间 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for item in records:
            assignee = item["assignee_id"]
            cells = [
                STATUS_LABELS[item["status"]],
                item["title"],
                item["timing"]["label"] or "—",
                f"{people.get(item['requester_id'], item['requester_id'])} (`{item['requester_id']}`)",
                f"{people.get(assignee, assignee)} (`{assignee}`)" if assignee else "—",
                f"{repositories.get(item['repository_id'], item['repository_id'])} (`{item['repository_id']}`)",
                f"`{item['commission_id']}`",
                item["updated_at"],
            ]
            lines.append("| " + " | ".join(self._md_cell(value) for value in cells) + " |")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _md_cell(value) -> str:
        return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")
