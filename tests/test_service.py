from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from delegation_board.config import LocalConfig
from delegation_board.models import DelegationError
from delegation_board.service import BoardService
from delegation_board.storage import BoardStore

BASE = "a" * 40
RESULT = "b" * 40


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        (ROOT / "work").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="delegation-service-", dir=ROOT / "work")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "中文 board"
        self.store = BoardStore(self.root)
        self.board = self.store.initialize("测试协调仓")
        setup = BoardService(self.store)
        self.owner = setup.register_person("发布人")
        self.worker = setup.register_person("接单人")
        self.other = setup.register_person("另一位同学")
        self.repo = setup.register_repository("业务仓库", "https://example.invalid/team/repo.git")

    def service(self, person=None) -> BoardService:
        return BoardService(self.store, person["person_id"] if person else None)

    def publish(self, *, directed=True, invitees=None) -> dict:
        if invitees is None:
            invitees = [self.worker["person_id"]] if directed else []
        return self.service(self.owner).publish(
            {
                "title": "独立修复解析器",
                "repository_id": self.repo["repository_id"],
                "base_revision": BASE,
                "visibility": "directed" if directed else "open",
                "invitee_ids": invitees,
                "spec": {
                    "goal": "修复指定输入的解析错误",
                    "context": "只处理给定样例",
                    "inputs": ["samples/case.json"],
                    "in_scope": ["src/parser.py"],
                    "out_of_scope": ["重新设计界面"],
                    "deliverables": ["修复与测试"],
                    "acceptance_criteria": ["给定样例通过", "既有解析测试不回归"],
                    "validation_requirements": ["运行解析器测试"],
                    "budget": "最多两轮",
                    "stop_conditions": ["需要修改公共协议时停止"],
                },
            }
        )

    def test_directed_full_lifecycle_and_versioned_review(self):
        record = self.publish()
        commission_id = record["commission_id"]
        self.assertEqual(record["status"], "available")
        self.assertEqual(record["assignee_id"], None)
        self.assertEqual(self.service(self.worker).list_commissions("open"), [])
        invitation = self.service(self.worker).inbox(set())
        self.assertEqual([item["action"] for item in invitation], ["invitation"])

        with self.assertRaises(DelegationError) as caught:
            self.service(self.other).claim(commission_id)
        self.assertEqual(caught.exception.code, "not_invited")

        claimed = self.service(self.worker).claim(commission_id)
        self.assertEqual(claimed["status"], "in_progress")
        self.assertEqual(claimed["assignee_id"], self.worker["person_id"])
        self.assertEqual(self.service(self.worker).inbox(set()), [])
        with self.assertRaises(DelegationError) as caught:
            self.service(self.other).claim(commission_id)
        self.assertEqual(caught.exception.code, "already_claimed")
        with self.assertRaises(DelegationError) as caught:
            self.service(self.other).submit(
                commission_id,
                {"summary": "冒名提交", "artifacts": [{"uri": "result.txt"}]},
            )
        self.assertEqual(caught.exception.code, "not_assignee")

        progressed = self.service(self.worker).progress(commission_id, "已复现，正在修复")
        self.assertEqual(progressed["history"][-1]["recipients"], [])
        first = self.service(self.worker).submit(
            commission_id,
            {
                "summary": "完成初版",
                "artifacts": [{"label": "修复", "uri": "src/parser.py"}],
                "checks": [{"name": "解析器测试", "status": "passed", "details": "12 项通过"}],
            },
        )
        first_id = first["current_delivery_id"]
        self.assertEqual(first["deliveries"][0]["version"], 1)
        self.assertEqual(first["status"], "in_review")
        self.assertEqual(self.service(self.owner).inbox(set())[0]["action"], "review")
        self.assertEqual(self.service(self.worker).inbox(set()), [])

        returned = self.service(self.owner).return_delivery(commission_id, first_id, "补充中文回归用例")
        self.assertEqual(returned["status"], "changes_requested")
        self.assertEqual(self.service(self.owner).inbox(set()), [])
        self.assertEqual(self.service(self.worker).inbox(set())[0]["action"], "rework")

        second = self.service(self.worker).submit(
            commission_id,
            {
                "summary": "补充回归并完成修复",
                "result_revision": RESULT,
                "artifacts": [{"uri": "tests/test_parser.py"}],
                "checks": [{"name": "完整解析测试", "status": "passed"}],
            },
        )
        second_id = second["current_delivery_id"]
        self.assertNotEqual(first_id, second_id)
        self.assertEqual([item["version"] for item in second["deliveries"]], [1, 2])
        self.assertEqual(self.service(self.worker).inbox(set()), [])
        with self.assertRaises(DelegationError) as caught:
            self.service(self.owner).approve_delivery(commission_id, first_id)
        self.assertEqual(caught.exception.code, "stale_delivery")

        approved = self.service(self.owner).approve_delivery(commission_id, second_id, "抽查通过")
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["approved_delivery_id"], second_id)
        self.assertEqual(len(approved["deliveries"]), 2)
        with self.assertRaises(DelegationError):
            self.service(self.worker).submit(
                commission_id,
                {"summary": "逾期提交", "result_revision": RESULT},
            )
        self.assertTrue(self.service().validate_all()["valid"])

    def test_open_claim_and_single_assignee(self):
        record = self.publish(directed=False)
        commission_id = record["commission_id"]
        self.assertEqual(len(self.service(self.other).list_commissions("open")), 1)
        self.assertEqual(self.service(self.other).inbox(set()), [])
        self.service(self.other).claim(commission_id)
        with self.assertRaises(DelegationError) as caught:
            self.service(self.worker).claim(commission_id)
        self.assertEqual(caught.exception.code, "already_claimed")
        self.assertEqual(self.service(self.other).get(commission_id)["assignee_id"], self.other["person_id"])

    def test_decline_reassign_and_invitation_views(self):
        record = self.publish()
        commission_id = record["commission_id"]
        self.service(self.worker).decline(commission_id, "本轮额度不足")
        self.assertEqual(self.service(self.owner).inbox(set())[0]["action"], "reassign")
        with self.assertRaises(DelegationError):
            self.service(self.other).claim(commission_id)

        self.service(self.owner).invite(commission_id, [self.other["person_id"]], "改派给另一位同学")
        self.assertEqual(self.service(self.owner).inbox(set()), [])
        self.assertEqual(self.service(self.other).inbox(set())[0]["action"], "invitation")
        with self.assertRaises(DelegationError):
            self.service(self.worker).claim(commission_id)
        self.service(self.other).claim(commission_id)
        invitations = self.service(self.worker).list_commissions("invitations")
        self.assertEqual(invitations[0]["invitation_status"], "declined")
        with self.assertRaises(DelegationError):
            self.service(self.owner).invite(commission_id, [self.worker["person_id"]])

    def test_cancel_notifies_only_people_who_must_stop(self):
        directed = self.publish()
        self.service(self.owner).cancel(directed["commission_id"], "需求已取消")
        self.assertEqual(self.service(self.worker).inbox(set())[0]["action"], "cancelled")
        self.assertEqual(self.service(self.other).inbox(set()), [])
        with self.assertRaises(DelegationError):
            self.service(self.owner).cancel(directed["commission_id"])

    def test_cancel_after_claim_does_not_notify_other_invitees(self):
        record = self.publish(invitees=[self.worker["person_id"], self.other["person_id"]])
        self.service(self.worker).claim(record["commission_id"])
        final = self.service(self.owner).cancel(record["commission_id"])
        self.assertEqual(final["history"][-1]["recipients"], [self.worker["person_id"]])
        self.assertEqual(self.service(self.other).inbox(set()), [])
        self.assertEqual(self.service(self.worker).inbox(set())[0]["action"], "cancelled")

    def test_latest_read_invitation_and_reassignment_do_not_revive_old_rounds(self):
        cid = self.publish()["commission_id"]
        owner, worker = self.service(self.owner), self.service(self.worker)
        local = LocalConfig(self.root.parent / "local/config.json")
        worker.decline(cid)
        owner.invite(cid, [worker.actor_id])
        invitation = worker.inbox(set())[0]["event"]["event_id"]
        self.assertEqual(local.mark_seen(worker, [invitation, invitation]), {"marked": 1, "total_seen": 1})
        self.assertEqual(local.mark_seen(worker, [invitation])["marked"], 0)
        self.assertFalse(worker.inbox(local.load_seen(worker)))
        with self.assertRaises(DelegationError) as caught:
            local.mark_seen(owner, [invitation])
        self.assertEqual(caught.exception.code, "invalid_event")
        worker.decline(cid)
        reassign = owner.inbox(set())[0]["event"]["event_id"]
        local.mark_seen(owner, [reassign])
        self.assertFalse(owner.inbox(local.load_seen(owner)))
        owner.invite(cid, [worker.actor_id])
        self.assertEqual(len(worker.inbox(local.load_seen(worker))), 1)

    def test_concurrent_config_and_read_updates_preserve_both_writers(self):
        local_path = self.root.parent / "local/config.json"
        worker = self.service(self.worker)
        events = [self.publish()["history"][0]["event_id"] for _ in range(2)]
        repos = [self.service().register_repository(name)["repository_id"] for name in ("A", "B")]
        barrier = threading.Barrier(2, timeout=5)

        def update(index):
            config = LocalConfig(local_path)
            barrier.wait()
            config.update(repository_paths={repos[index]: str(self.root.parent)})
            barrier.wait()
            config.mark_seen(worker, [events[index]])

        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(update, range(2)))
        self.assertEqual(set(LocalConfig(local_path).load()["repository_paths"]), set(repos))
        self.assertEqual(LocalConfig(local_path).load_seen(worker), set(events))

    def test_views_search_and_markdown(self):
        record = self.publish(directed=False)
        self.service(self.worker).claim(record["commission_id"])
        self.assertEqual(len(self.service(self.owner).list_commissions("published")), 1)
        self.assertEqual(len(self.service(self.worker).list_commissions("mine")), 1)
        self.assertEqual(len(self.service().list_commissions(query="接单人")), 1)
        self.assertEqual(self.service(self.owner).list_commissions("review"), [])
        self.assertEqual(
            len(self.service().list_commissions(query="业务仓库")),
            1,
        )
        self.assertEqual(
            len(self.service().list_commissions(repository_id=self.repo["repository_id"], status="in_progress")),
            1,
        )
        markdown = self.service().render_markdown(self.service().list_commissions())
        self.assertIn("独立修复解析器", markdown)
        self.assertIn(record["commission_id"], markdown)
        self.assertIn("进行中", markdown)

    def test_input_validation_and_referential_validation(self):
        with self.assertRaises(DelegationError):
            self.publish(directed=True, invitees=[])
        data = {
            "title": "缺少成果",
            "repository_id": self.repo["repository_id"],
            "base_revision": BASE,
            "spec": {"goal": "测试", "acceptance_criteria": []},
        }
        with self.assertRaises(DelegationError):
            self.service(self.owner).publish(data)
        data["spec"]["acceptance_criteria"] = ["通过"]
        record = self.service(self.owner).publish(data)
        self.service(self.worker).claim(record["commission_id"])
        with self.assertRaises(DelegationError):
            self.service(self.worker).submit(record["commission_id"], {"summary": "只有摘要"})
        with self.assertRaises(DelegationError):
            self.service(self.worker).submit(
                record["commission_id"],
                {
                    "summary": "错误检查状态",
                    "result_revision": RESULT,
                    "checks": [{"name": "测试", "status": "unknown"}],
                },
            )
        with self.assertRaises(DelegationError) as caught:
            self.service(self.owner).publish({**data, "base_revision": "HEAD"})
        self.assertEqual(caught.exception.code, "config")

    def test_corrupt_json_schema_and_filename_are_rejected(self):
        person_path = self.root / "data" / "people" / f"{self.owner['person_id']}.json"
        person_path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(DelegationError) as caught:
            self.store.list_people()
        self.assertEqual(caught.exception.code, "invalid_json")

        person_path.write_text(json.dumps({**self.owner, "schema_version": 99}), encoding="utf-8")
        with self.assertRaises(DelegationError) as caught:
            self.store.list_people()
        self.assertEqual(caught.exception.code, "unsupported_schema")

        person_path.write_text(json.dumps(self.owner), encoding="utf-8")
        wrong_path = person_path.with_name("per_00000000000000000000000000000000.json")
        person_path.rename(wrong_path)
        with self.assertRaises(DelegationError) as caught:
            self.store.list_people()
        self.assertEqual(caught.exception.code, "invalid_record")

    def test_local_lock_excludes_another_store(self):
        other_store = BoardStore(self.root)
        entered = threading.Event()
        release = threading.Event()

        def hold_lock():
            with self.store.lock():
                entered.set()
                release.wait(5)

        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(hold_lock)
            self.assertTrue(entered.wait(2))
            with self.assertRaises(DelegationError) as caught:
                with other_store.lock(timeout=0.05):
                    pass
            self.assertEqual(caught.exception.code, "busy")
            release.set()
            future.result(timeout=2)

    def test_initialize_refuses_nonempty_directory(self):
        with self.assertRaises(DelegationError) as caught:
            BoardStore(self.root).initialize("覆盖")
        self.assertEqual(caught.exception.code, "already_exists")


if __name__ == "__main__":
    unittest.main()
