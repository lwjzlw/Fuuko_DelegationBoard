from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from delegation_board.models import DelegationError, make_event, new_id, validate_commission
from delegation_board.service import BoardService
from delegation_board.storage import BoardStore


class HistoryTestCase(unittest.TestCase):
    def setUp(self):
        work = ROOT / "work"
        work.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="history-", dir=work)
        self.addCleanup(temp.cleanup)
        self.store = BoardStore(temp.name)
        self.store.initialize("历史校验")
        setup = BoardService(self.store)
        self.owner, self.worker, self.other = (
            BoardService(self.store, setup.register_person(name)["person_id"])
            for name in ("发布人", "接单人", "其他人")
        )
        self.repo = setup.register_repository("测试仓库")["repository_id"]

    def publish(self, *people):
        return self.owner.publish({
            "title": "修复",
            "repository_id": self.repo,
            "invitee_ids": [person.actor_id for person in people],
            "base_revision": "a" * 40,
            "spec": {"goal": "修复", "acceptance_criteria": ["回归通过"]},
        })

    def assert_rejects(self, record, **changes):
        for name, mutate in changes.items():
            with self.subTest(case=name):
                copy = deepcopy(record)
                mutate(copy)
                with self.assertRaises(DelegationError):
                    validate_commission(copy)

    def test_missing_fields_and_noninteger_versions(self):
        record = self.publish()
        self.assert_rejects(
            record,
            boolean_schema=lambda r: r.update(schema_version=True),
            boolean_revision=lambda r: r.update(revision=True),
            missing_assignee=lambda r: r.pop("assignee_id"),
            missing_current=lambda r: r.pop("current_delivery_id"),
            missing_approved=lambda r: r.pop("approved_delivery_id"),
            missing_invitees=lambda r: r.pop("invitee_ids"),
            null_invitees=lambda r: r.update(invitee_ids=None),
            missing_recipients=lambda r: r["history"][0].pop("recipients"),
            null_recipients=lambda r: r["history"][0].update(recipients=None),
            missing_from_status=lambda r: r["history"][0].pop("from_status"),
            missing_delivery=lambda r: r["history"][0].pop("delivery_id"),
            wrong_first_event=lambda r: r["history"][0].update(type="progress", note="跳过发布"),
            phantom_recipient=lambda r: r["history"][0].update(recipients=[self.worker.actor_id]),
        )

    def test_reinvitation_and_single_accepted_invitation(self):
        cid = self.publish(self.worker, self.other)["commission_id"]
        self.worker.decline(cid)
        self.other.decline(cid)
        self.owner.invite(cid, [self.worker.actor_id, self.other.actor_id])
        claimed = self.worker.claim(cid)
        self.assertTrue(self.owner.validate_all()["valid"])
        self.assert_rejects(
            claimed,
            unsolicited_claim=lambda r: r["history"][-1].update(actor_id=self.owner.actor_id),
            wrong_inviter=lambda r: r["history"][-2].update(actor_id=self.other.actor_id),
            reinvite_without_decline=lambda r: r["history"][1].update(actor_id=self.other.actor_id),
            wrong_recipient=lambda r: r["history"][2].update(recipients=[]),
            second_accepted=lambda r: r["invitations"][1].update(status="accepted", responded_at=r["updated_at"]),
            lost_response=lambda r: r["invitations"][0].update(responded_at=None),
            wrong_assignee=lambda r: r.update(assignee_id=self.other.actor_id),
            wrong_status=lambda r: r.update(status="cancelled"),
        )

    def test_multiple_deliveries_must_follow_events_and_roles(self):
        cid = self.publish()["commission_id"]
        self.owner.progress(cid, "补充说明")
        self.worker.claim(cid)
        first = self.worker.submit(cid, {"summary": "初稿", "result_revision": "b" * 40})
        old = first["current_delivery_id"]
        self.owner.return_delivery(cid, old, "请补测试")
        self.worker.progress(cid, "补测试中")
        second = self.worker.submit(cid, {"summary": "终稿", "result_revision": "c" * 40})
        final = self.owner.approve_delivery(cid, second["current_delivery_id"])
        self.assertTrue(self.owner.validate_all()["valid"])

        def after_approval(record):
            record["revision"] += 1
            record["history"].append(make_event("progress", self.worker.actor_id, "approved", "approved", note="继续"))

        self.assert_rejects(
            final,
            broken_chain=lambda r: r["history"][-1].update(from_status="in_progress"),
            wrong_target=lambda r: r["history"][2].update(to_status="approved"),
            nonparticipant=lambda r: r["history"][1].update(actor_id=self.other.actor_id),
            wrong_actor=lambda r: r["history"][-1].update(actor_id=self.worker.actor_id),
            wrong_submitter=lambda r: r["deliveries"][0].update(submitter_id=self.other.actor_id),
            wrong_summary=lambda r: r["deliveries"][0].update(summary="无记录的修改"),
            unknown_delivery=lambda r: r["history"][4].update(delivery_id=new_id("dlv")),
            unexpected_delivery=lambda r: r["history"][1].update(delivery_id=old),
            out_of_order=lambda r: r["history"][-2].update(delivery_id=old),
            stale_approval=lambda r: r["history"][-1].update(delivery_id=old),
            stale_pointer=lambda r: r.update(approved_delivery_id=old),
            missing_submit=lambda r: r.update(history=r["history"][:1], revision=1),
            missing_delivery=lambda r: r["deliveries"].pop(),
            wrong_count=lambda r: r.update(revision=40),
            boolean_version=lambda r: r["deliveries"][0].update(version=True),
            after_approval=after_approval,
        )

    def test_cancellation_compatible_with_v1_and_self_claim(self):
        cid = self.publish(self.owner, self.other)["commission_id"]
        self.owner.claim(cid)
        record = self.owner.cancel(cid)
        for recipients in ([self.owner.actor_id], [self.owner.actor_id, self.other.actor_id]):
            record["history"][-1]["recipients"] = recipients
            self.assertIs(validate_commission(record), record)
        self.assert_rejects(
            record,
            missing_assignee=lambda r: r["history"][-1].update(recipients=[self.other.actor_id]),
            unrelated_recipient=lambda r: r["history"][-1]["recipients"].append(self.worker.actor_id),
        )


if __name__ == "__main__":
    unittest.main()
