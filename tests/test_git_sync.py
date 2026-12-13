from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from delegation_board import git_sync
from delegation_board.git_sync import initialize_git, sync_board
from delegation_board.models import DelegationError
from delegation_board.service import BoardService
from delegation_board.storage import BoardStore

BASE = "c" * 40


def git(path: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        ["git", "-C", str(path), *arguments],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env=environment,
        check=False,
    )
    if check and result.returncode:
        raise AssertionError(result.stdout + result.stderr)
    return result


class GitSyncTestCase(unittest.TestCase):
    def setUp(self):
        (ROOT / "work").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="delegation-git-中文-", dir=ROOT / "work")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / "remote.git"
        subprocess.run(
            ["git", "init", "--bare", "--initial-branch=main", str(self.remote)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        self.seed = self.root / "seed"
        self.clone(self.seed)
        self.seed_store = BoardStore(self.seed)
        self.seed_store.initialize("Git 测试协调仓")
        seed_service = BoardService(self.seed_store)
        self.owner = seed_service.register_person("发布人")["person_id"]
        self.worker = seed_service.register_person("接单一")["person_id"]
        self.other = seed_service.register_person("接单二")["person_id"]
        self.repository = seed_service.register_repository("业务仓库")["repository_id"]
        initial = sync_board(seed_service)
        self.assertTrue(initial["committed"])
        self.assertTrue(initial["pushed"])
        self.one = self.root / "克隆一"
        self.two = self.root / "克隆二 中文"
        self.clone(self.one)
        self.clone(self.two)

    def clone(self, target: Path):
        result = subprocess.run(
            ["git", "clone", str(self.remote), str(target)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
        git(target, "config", "user.name", "Delegation Test")
        git(target, "config", "user.email", "delegation@example.invalid")

    def service(self, root: Path, person_id: str | None = None) -> BoardService:
        return BoardService(BoardStore(root), person_id)

    def publish_open(self, service: BoardService, title="开放修复") -> dict:
        return service.publish(
            {
                "title": title,
                "repository_id": self.repository,
                "base_revision": BASE,
                "visibility": "open",
                "spec": {"goal": "独立完成修复", "acceptance_criteria": ["测试通过"]},
            }
        )

    def test_deadlines_survive_sync_without_rewriting_published_records(self):
        owner = self.service(self.one, self.owner)
        worker = self.service(self.two, self.worker)
        record = owner.publish({
            "title": "跨克隆续期", "repository_id": self.repository, "base_revision": BASE,
            "spec": {"goal": "复核", "acceptance_criteria": ["有结论"],
                     "timing": {"claim_by": "2099-01-01T00:00:00Z"}},
        })
        cid = record["commission_id"]
        sync_board(owner)
        sync_board(worker, pull_only=True)
        with patch("delegation_board.service.utc_now", return_value="2099-01-01T00:00:00Z"):
            self.assertFalse(worker.list_commissions("open"))
            with self.assertRaises(DelegationError) as caught:
                worker.claim(cid)
            self.assertEqual(caught.exception.code, "claim_expired")
            self.assertFalse(git(self.two, "status", "--porcelain").stdout)
            owner.extend(cid, claim_by="2099-01-03T00:00:00Z")
            sync_board(owner)
            sync_board(worker, pull_only=True)
            self.assertEqual(worker.list_commissions("open")[0]["commission_id"], cid)
            worker.claim(cid)
            sync_board(worker)
            sync_board(owner, pull_only=True)
            latest = owner.get(cid)
            self.assertEqual(latest["assignee_id"], self.worker)
            self.assertEqual(latest["spec"], record["spec"])
            self.assertEqual(latest["history"][:1], record["history"])

    def test_sync_visibility_unrelated_files_and_empty_commit(self):
        first = self.service(self.one, self.owner)
        second = self.service(self.two, self.worker)
        record = self.publish_open(first)
        synced = sync_board(first)
        self.assertTrue(synced["committed"])
        self.assertTrue(synced["pushed"])
        self.assertTrue(synced["valid"])

        received = sync_board(second)
        self.assertTrue(received["pulled"])
        self.assertFalse(received["pushed"])
        self.assertEqual(git(self.two, "rev-parse", "@{upstream}").stdout, git(self.two, "rev-parse", "HEAD").stdout)
        self.assertEqual(second.get(record["commission_id"])["title"], "开放修复")
        remote_head = git(self.remote, "rev-parse", "main").stdout.strip()
        empty = sync_board(second)
        self.assertFalse(empty["committed"])
        self.assertEqual(git(self.remote, "rev-parse", "main").stdout.strip(), remote_head)

        unrelated = self.two / "私人笔记.txt"
        unrelated.write_text("不能进入协调仓", encoding="utf-8")
        with self.assertRaises(DelegationError) as caught:
            sync_board(second)
        self.assertEqual(caught.exception.code, "unrelated_changes")
        self.assertTrue(unrelated.exists())
        self.assertEqual(git(self.two, "diff", "--cached", "--name-only").stdout, "")
        self.assertEqual(git(self.remote, "rev-parse", "main").stdout.strip(), remote_head)

    def test_concurrent_claim_has_one_remote_winner_and_safe_loser(self):
        owner_one = self.service(self.one, self.owner)
        record = self.publish_open(owner_one, "只能一人接单")
        sync_board(owner_one)
        sync_board(self.service(self.two))
        worker_one = self.service(self.one, self.worker)
        worker_two = self.service(self.two, self.other)
        worker_one.claim(record["commission_id"])
        worker_two.claim(record["commission_id"])
        git(self.two, "config", "merge.autoStash", "true")
        git(self.two, "config", "pull.rebase", "true")
        before = git(self.two, "rev-parse", "HEAD").stdout

        winner = sync_board(worker_one)
        self.assertTrue(winner["pushed"])
        with self.assertRaises(DelegationError) as caught:
            sync_board(worker_two)
        self.assertIn(caught.exception.code, {"pull_failed", "push_failed"})
        self.assertEqual(before, git(self.two, "rev-parse", "HEAD").stdout)
        self.assertEqual(git(self.two, "ls-files", "-u").stdout, "")

        git(self.seed, "pull", "--ff-only")
        remote_record = self.seed_store.load_commission(record["commission_id"])
        self.assertEqual(remote_record["assignee_id"], self.worker)
        self.assertEqual(len([event for event in remote_record["history"] if event["type"] == "claimed"]), 1)
        self.assertEqual(
            worker_two.get(record["commission_id"])["assignee_id"],
            self.other,
            "失败克隆的本地现场必须保留，供用户核对而不是隐式重试",
        )

    def test_diverged_local_commit_is_not_merged_or_forced(self):
        local = self.service(self.two)
        local.register_person("仅本地新增人员")
        git(self.two, "add", "--", "data/people")
        git(self.two, "commit", "-m", "local divergence")
        local_head = git(self.two, "rev-parse", "HEAD").stdout.strip()

        remote = self.service(self.one)
        remote.register_repository("另一仓库")
        sync_board(remote)
        remote_head = git(self.remote, "rev-parse", "main").stdout.strip()

        with self.assertRaises(DelegationError) as caught:
            sync_board(local)
        self.assertEqual(caught.exception.code, "pull_failed")
        self.assertEqual(git(self.two, "rev-parse", "HEAD").stdout.strip(), local_head)
        self.assertEqual(git(self.remote, "rev-parse", "main").stdout.strip(), remote_head)

    def test_sync_requires_git_and_init_git_does_not_commit(self):
        plain = self.root / "普通目录"
        store = BoardStore(plain)
        store.initialize("离线仓")
        # Keep Git from discovering the source checkout above this temporary directory.
        with patch("os.environ", {**os.environ, "GIT_CEILING_DIRECTORIES": str(self.root)}):
            with self.assertRaises(DelegationError) as caught:
                sync_board(BoardService(store))
        self.assertEqual(caught.exception.code, "not_git")
        initialize_git(plain)
        self.assertTrue((plain / ".git").is_dir())
        status = git(plain, "status", "--porcelain", "--untracked-files=all").stdout
        self.assertIn("data/board.json", status)
        self.assertEqual(git(plain, "rev-parse", "HEAD", check=False).returncode, 128)

    def test_nested_board_never_syncs_its_parent_checkout(self):
        nested = BoardStore(self.one / "嵌套目录")
        nested.initialize("嵌套仓")
        before = git(self.one, "rev-parse", "HEAD").stdout
        with self.assertRaises(DelegationError) as caught:
            sync_board(BoardService(nested))
        self.assertEqual(caught.exception.code, "not_dedicated")
        self.assertEqual(git(self.one, "rev-parse", "HEAD").stdout, before)
        self.assertEqual(git(self.one, "diff", "--cached", "--name-only").stdout, "")

    def assert_stopped(self, service, code):
        local = service.store.root
        before = git(local, "rev-parse", "HEAD").stdout
        remote = git(self.remote, "rev-parse", "main").stdout
        with self.assertRaises(DelegationError) as caught:
            sync_board(service)
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertEqual(before, git(local, "rev-parse", "HEAD").stdout)
        self.assertEqual(remote, git(self.remote, "rev-parse", "main").stdout)

    def test_clean_tree_cannot_publish_unrelated_intermediate_commit(self):
        (self.one / "私人笔记.txt").write_text("测试数据", encoding="utf-8")
        git(self.one, "add", "--", "私人笔记.txt")
        git(self.one, "commit", "-m", "unrelated")
        git(self.one, "rm", "--", "私人笔记.txt")
        git(self.one, "commit", "-m", "remove unrelated")
        self.assertEqual(git(self.one, "status", "--porcelain").stdout, "")
        self.assert_stopped(self.service(self.one), "unrelated_changes")
        self.assertEqual(git(self.remote, "rev-list", "main", "--", "私人笔记.txt").stdout, "")

    def test_ignored_new_record_and_hidden_tracked_record_are_not_silently_skipped(self):
        exclude = self.one / ".git/info/exclude"
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write("\ndata/people/*.json\n")
        service = self.service(self.one)
        added = service.register_person("新增人员")
        self.assert_stopped(service, "ignored_records")
        self.assertEqual(service.store.load_person(added["person_id"]), added)
        git(self.two, "update-index", "--assume-unchanged", "--", "data/board.json")
        self.assert_stopped(self.service(self.two), "unsafe_index")

    def test_explicit_upstream_ignores_extra_refspecs_and_mismatched_push_url_is_denied(self):
        original = git(self.remote, "rev-parse", "main").stdout.strip()
        git(self.remote, "branch", "other", original)
        git(self.one, "config", "push.default", "matching")
        git(self.one, "config", "remote.origin.push", "+HEAD:refs/heads/other")
        git(self.one, "config", "push.followTags", "true")
        git(self.one, "tag", "-a", "local-only", "-m", "local tag")
        service = self.service(self.one)
        service.register_person("应随上游推送")
        result = sync_board(service)
        self.assertEqual(result["upstream"], "origin/main")
        self.assertEqual(git(self.remote, "rev-parse", "main").stdout.strip(), result["commit"])
        self.assertEqual(git(self.remote, "rev-parse", "other").stdout.strip(), original)
        self.assertFalse(git(self.remote, "tag", "-l").stdout)
        git(self.one, "remote", "set-url", "--push", "origin", str(self.root / "other.git"))
        service.register_person("不能发往其他地址")
        self.assert_stopped(service, "unsafe_remote")

    def test_immutable_delivery_cannot_be_rewritten_or_erased(self):
        owner = self.service(self.one, self.owner)
        worker = self.service(self.one, self.worker)
        commission_id = self.publish_open(owner)["commission_id"]
        worker.claim(commission_id)
        record = worker.submit(commission_id, {"summary": "第一版", "result_revision": "d" * 40})
        sync_board(worker)
        record["deliveries"][0]["result_revision"] = "e" * 40
        worker.store.save_commission(record)
        self.assertTrue(worker.validate_all()["valid"])
        self.assert_stopped(worker, "history_rewritten")
        git(self.one, "commit", "-m", "manual rewrite")
        self.assert_stopped(worker, "history_rewritten")
        sync_board(self.service(self.two))
        path = f"data/commissions/{commission_id}.json"
        git(self.two, "rm", "--", path)
        self.assert_stopped(self.service(self.two), "record_deleted")

    def test_remote_unrelated_files_are_stopped_before_fast_forward(self):
        (self.one / "outside.txt").write_text("test")
        git(self.one, "add", "outside.txt")
        git(self.one, "commit", "-m", "unrelated")
        git(self.one, "push", "origin", "HEAD:refs/heads/main")
        self.assert_stopped(self.service(self.two), "unrelated_changes")
        self.assertFalse((self.two / "outside.txt").exists())

    def test_push_race_does_not_retry_loser(self):
        owner = self.service(self.one, self.owner)
        commission_id = self.publish_open(owner)["commission_id"]
        sync_board(owner)
        first = self.service(self.one, self.worker)
        second = self.service(self.two, self.other)
        sync_board(second)
        first.claim(commission_id)
        second.claim(commission_id)
        normal_push = git_sync._push

        def race(runner, branch, target, tip):
            if runner.root == self.two:
                sync_board(first)
            normal_push(runner, branch, target, tip)

        with patch.object(git_sync, "_push", side_effect=race) as pushes:
            with self.assertRaises(DelegationError) as caught:
                sync_board(second)
        self.assertEqual(caught.exception.code, "push_failed")
        self.assertEqual(pushes.call_count, 2)
        self.assertEqual(git(self.remote, "rev-parse", "main").stdout, git(self.one, "rev-parse", "HEAD").stdout)
        self.assertNotEqual(git(self.one, "rev-parse", "HEAD").stdout, git(self.two, "rev-parse", "HEAD").stdout)
        self.assertEqual(second.get(commission_id)["assignee_id"], self.other)
        self.assertEqual(git(self.two, "status", "--porcelain").stdout, "")

    def test_pull_only_preserves_local_work_and_never_publishes(self):
        first, second = self.service(self.one, self.owner), self.service(self.two, self.worker)
        cid = self.publish_open(first)["commission_id"]
        pushed = sync_board(first)
        person = second.register_person("未发布")
        received = sync_board(second, pull_only=True)
        self.assertEqual(second.get(cid)["status"], "available")
        self.assertTrue(received["pending_local_changes"])
        self.assertFalse(received["committed"] or received["pushed"])
        self.assertEqual(git(self.two, "diff", "--cached", "--name-only").stdout, "")
        self.assertEqual(git(self.two, "rev-parse", "HEAD").stdout.strip(), pushed["commit"])
        self.assertEqual(second.store.load_person(person["person_id"]), person)
        git(self.two, "add", "data/people")
        git(self.two, "commit", "-m", "local only")
        self.assertTrue(sync_board(second, pull_only=True)["pending_local_changes"])
        self.assertEqual(git(self.remote, "rev-parse", "main").stdout.strip(), pushed["commit"])

    def test_no_implicit_second_board_branch_or_partial_stage_overwrite(self):
        git(self.one, "switch", "--no-track", "-c", "local-test")
        self.assert_stopped(self.service(self.one), "no_upstream")
        self.assertEqual(git(self.remote, "branch", "--list", "local-test").stdout, "")
        path = self.two / "README.md"
        path.write_text("index")
        git(self.two, "add", "README.md")
        path.write_text("worktree")
        self.assert_stopped(self.service(self.two), "partial_stage")
        self.assertEqual(git(self.two, "show", ":README.md").stdout, "index")
        self.assertEqual(path.read_text(), "worktree")

    def test_upstream_rollback_is_not_republished_even_on_retry(self):
        earlier = git(self.remote, "rev-parse", "main").stdout.strip()
        service = self.service(self.one)
        service.register_person("在临时仓模拟撤回")
        later = sync_board(service)["commit"]
        git(self.remote, "update-ref", "refs/heads/main", earlier, later)
        for _ in range(2):
            self.assert_stopped(service, "upstream_rewritten")
            self.assertEqual(git(self.one, "rev-parse", "@{upstream}").stdout.strip(), later)

    def test_invalid_remote_references_never_reach_worktree(self):
        service = self.service(self.one, self.owner)
        record = self.publish_open(service)
        record["repository_id"] = "repo_" + "0" * 32
        service.store.save_commission(record)
        git(self.one, "add", "data/commissions")
        git(self.one, "commit", "-m", "missing repository")
        git(self.one, "push", "origin", "HEAD:refs/heads/main")
        self.assert_stopped(self.service(self.two), "invalid_record")
        self.assertEqual(self.service(self.two).list_commissions(), [])


if __name__ == "__main__":
    unittest.main()
