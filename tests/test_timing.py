from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from delegation_board.models import DelegationError, validate_commission
from delegation_board.service import BoardService
from delegation_board.storage import BoardStore

DAY1 = "2030-01-01T00:00:00Z"
DAY2 = "2030-01-02T00:00:00Z"
DAY3 = "2030-01-03T00:00:00Z"
DAY4 = "2030-01-04T00:00:00Z"
DAY5 = "2030-01-05T00:00:00Z"


class TimingTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "work").mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=ROOT / "work")
        self.addCleanup(temp.cleanup)
        self.store = BoardStore(temp.name)
        self.store.initialize("时效测试")
        self.now = DAY1
        for module in ("service", "models"):
            clock = patch(f"delegation_board.{module}.utc_now", side_effect=lambda: self.now)
            clock.start()
            self.addCleanup(clock.stop)
        setup = BoardService(self.store)
        self.owner, self.worker, self.other = [
            BoardService(self.store, setup.register_person(name)["person_id"])
            for name in ("发布人", "接单人", "旁观者")
        ]
        self.repo = setup.register_repository("文档")["repository_id"]

    def publish(self, timing, directed=False):
        return self.owner.publish({
            "title": "审阅", "repository_id": self.repo, "base_revision": "a" * 40,
            "invitee_ids": [self.worker.actor_id] if directed else [],
            "spec": {"goal": "校对", "acceptance_criteria": ["校对表"], "timing": timing},
        })["commission_id"]

    def actions(self, user):
        return {item["action"]: item["event"]["event_id"] for item in user.inbox(set())}

    def test_legacy_untimed_records_remain_unchanged(self):
        cid = self.publish({})
        before = self.owner.get(cid)
        self.assertNotIn("timing", before["spec"])
        self.now = "2099-12-31T00:00:00Z"
        self.assertEqual(self.worker.list_commissions("open")[0]["timing"]["label"], "")
        self.assertFalse(self.actions(self.owner))
        self.assertEqual(self.owner.get(cid), before)
        self.worker.claim(cid)
        self.assertFalse(self.actions(self.worker))

    def test_strict_input_and_consistent_deadlines(self):
        for value in (None, [], {"hours": 2}, {"idle_days": True}, {"idle_days": 0},
                      {"idle_days": 0.5}, {"claim_by": DAY1}, {"due_at": "2020-01-01T00:00Z"},
                      {"due_at": "2030-01-02T00:00"}, {"due_at": "2030-02-29T12:00Z"},
                      {"claim_by": "2030-01-02T00:00+00:75"}, {"claim_by": DAY3, "due_at": DAY2}):
            with self.subTest(timing=value), self.assertRaises(DelegationError):
                self.publish(value)
        self.assertEqual(self.store.list_commissions(), [])

    def test_expiry_only_blocks_new_claims_and_invitations(self):
        cid = self.publish({"claim_by": "2030-01-02T08:00+08:00", "due_at": DAY3}, directed=True)
        original = self.actions(self.worker)["invitation"]
        self.now = DAY2
        self.assertFalse(self.worker.list_commissions("invitations"))
        self.assertFalse(self.actions(self.worker))
        self.assertEqual(self.actions(self.owner).keys(), {"claim_expired"})
        first = self.actions(self.owner)["claim_expired"]
        self.assertFalse(self.actions(self.other))
        self.assertIn("接单已暂停", self.owner.render_markdown(self.owner.list_commissions("published")))
        with self.assertRaises(DelegationError):
            self.owner.invite(cid, [self.other.actor_id])
        with self.assertRaises(DelegationError):
            self.worker.claim(cid)
        with self.assertRaises(DelegationError):
            self.owner.extend(cid, claim_by=DAY4)
        self.assertEqual(self.owner.get(cid)["revision"], 1)
        self.owner.extend(cid, claim_by=DAY4, due_at=DAY5)
        self.assertEqual(self.actions(self.worker).keys(), {"invitation"})
        renewed = self.worker.inbox({original})[0]["event"]["event_id"]
        self.assertFalse(self.worker.inbox({renewed}))
        self.assertFalse(self.actions(self.owner))
        self.now = DAY4
        self.assertNotEqual(self.actions(self.owner)["claim_expired"], first)
        self.owner.cancel(cid)
        self.assertFalse(self.owner.list_commissions("attention"))
        self.assertFalse(self.worker.list_commissions("invitations"))
        self.assertEqual(self.actions(self.worker).keys(), {"cancelled"})

    def test_due_date_alone_warns_before_claim_but_does_not_block_it(self):
        cid = self.publish({"due_at": DAY2})
        self.now = DAY2
        self.assertIn("已过交付期限", self.worker.list_commissions("open")[0]["timing"]["label"])
        self.assertFalse(self.actions(self.worker))
        self.assertEqual(self.actions(self.owner).keys(), {"delivery_overdue"})
        self.worker.claim(cid)
        self.assertEqual(self.actions(self.worker).keys(), {"delivery_overdue"})
        self.owner.extend(cid, due_at=DAY3)
        self.assertFalse(self.worker.list_commissions("attention"))
        self.assertEqual(self.actions(self.worker).keys(), {"deadline_extended"})

    def test_idle_and_overdue_are_independent_and_do_not_block_work(self):
        cid = self.publish({"claim_by": DAY2, "due_at": DAY3, "idle_days": 1})
        self.now = "2030-01-01T23:59:59Z"
        self.worker.claim(cid)
        self.now = DAY2
        self.assertFalse(self.actions(self.owner))
        self.owner.progress(cid, "跟进")
        self.now = "2030-01-02T23:59:59Z"
        self.assertEqual(self.actions(self.worker).keys(), {"idle"})
        self.now = DAY3
        both = self.actions(self.owner)
        self.assertEqual(both.keys(), {"idle", "delivery_overdue"})
        self.assertEqual(len(self.owner.list_commissions("attention")), 1)
        self.assertFalse(self.actions(self.other))
        self.owner.extend(cid, due_at=DAY4)
        self.assertEqual(self.actions(self.worker)["idle"], both["idle"])
        self.assertNotIn("delivery_overdue", self.actions(self.worker))
        self.worker.progress(cid, "已核对正文")
        self.assertFalse(self.actions(self.owner))
        self.now = DAY4
        again = self.actions(self.worker)
        self.assertNotEqual(again["idle"], both["idle"])
        self.assertNotEqual(again["delivery_overdue"], both["delivery_overdue"])
        data = {"summary": "完成", "result_revision": "c" * 40}
        first = self.worker.submit(cid, data)["current_delivery_id"]
        self.assertFalse(self.actions(self.worker))
        self.assertEqual(self.actions(self.owner).keys(), {"review"})
        self.now = DAY5
        self.assertEqual(self.actions(self.owner).keys(), {"review", "idle"})
        self.assertFalse(self.worker.list_commissions("attention"))
        self.owner.return_delivery(cid, first, "补附录")
        rework = self.actions(self.worker)
        self.assertEqual(rework.keys(), {"delivery_overdue", "rework"})
        self.assertNotEqual(rework["delivery_overdue"], again["delivery_overdue"])
        second = self.worker.submit(cid, data)["current_delivery_id"]
        self.owner.approve_delivery(cid, second)
        self.assertFalse(self.actions(self.worker))
        self.assertFalse(self.actions(self.owner))
        with self.assertRaises(DelegationError):
            self.owner.extend(cid, due_at="2030-01-09T12:00Z")

    def test_extension_is_only_by_requester_and_only_forward(self):
        cid = self.publish({"claim_by": DAY2, "due_at": DAY3})
        self.owner.extend(cid, due_at=DAY5)
        for value in (DAY1, DAY3, DAY4, DAY5):
            with self.assertRaises(DelegationError):
                self.owner.extend(cid, due_at=value)
        self.worker.claim(cid)
        with self.assertRaises(DelegationError):
            self.owner.extend(cid, claim_by=DAY4)
        record = self.worker.progress(cid, "正在看")
        for i, changes in ((0, {"due_at": DAY5}), (1, {"due_at": DAY2}), (-1, {"due_at": DAY5})):
            fake = deepcopy(record)
            fake["history"][i]["deadline_extension"] = changes
            with self.assertRaises(DelegationError):
                validate_commission(fake)
        self.assertEqual(record, self.owner.get(cid))

    def test_idle_anchor_uses_event_order_and_tolerates_old_clock_text(self):
        cid = self.publish({"idle_days": 1})
        self.now = DAY2
        self.assertEqual(self.actions(self.owner).keys(), {"idle"})
        self.worker.claim(cid)
        self.assertFalse(self.actions(self.owner))
        self.now = DAY3
        record = self.worker.progress(cid, "核对")
        for bad in ("无效时间", "2030-01-02T10:00", DAY5):
            record["history"][-1]["at"] = bad
            self.store.save_commission(record)
            self.assertTrue(self.owner.details(cid)["timing"]["activity_unknown"])
            self.assertFalse(self.actions(self.owner))
        record["history"][-1]["at"] = DAY1
        self.store.save_commission(record)
        self.assertEqual(self.owner.details(cid)["timing"]["last_activity_at"], DAY1)
