from __future__ import annotations

from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from delegation_board.models import DelegationError, make_person
from delegation_board.service import BoardService
from delegation_board.storage import BoardStore, file_lock


class StorageTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "work").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="delegation-storage-", dir=ROOT / "work")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = BoardStore(self.root / "协调仓")

    def assert_error(self, code, operation, *args):
        with self.assertRaises(DelegationError) as caught:
            operation(*args)
        self.assertEqual(caught.exception.code, code)

    def test_invalid_name_does_not_create_board_files(self):
        self.assert_error("validation", self.store.initialize, "  ")
        self.assertFalse(self.store.root.exists())
        self.store.initialize("重试成功")
        self.assertTrue(self.store.exists())

    def test_invalid_ids_rejected_before_record_access(self):
        with patch.object(self.store, "read_json") as read:
            for load, prefix in (
                (self.store.load_person, "per"),
                (self.store.load_repository, "repo"),
                (self.store.load_commission, "com"),
            ):
                base = prefix + "_" + "a" * 32
                for value in (None, 42, "../board", str(self.root), " " + base, base + "\n", "x" + base):
                    with self.subTest(value=value, prefix=prefix):
                        self.assert_error("validation", load, value)
            read.assert_not_called()

    def test_wrong_record_id_cannot_redirect_a_claim(self):
        self.store.initialize("测试")
        service = BoardService(self.store)
        owner = service.register_person("发布人")["person_id"]
        worker = service.register_person("接单人")["person_id"]
        repo = service.register_repository("仓库")["repository_id"]
        original = BoardService(self.store, owner).publish({
            "title": "原委托",
            "repository_id": repo,
            "base_revision": "a" * 40,
            "spec": {"goal": "修复", "acceptance_criteria": ["通过"]},
        })
        wrong_id = "com_" + "0" * 32
        path = self.store.root / "data" / "commissions" / f"{wrong_id}.json"
        self.store.write_json(path, original)
        self.assert_error("invalid_record", BoardService(self.store, worker).claim, wrong_id)
        self.assertEqual(self.store.load_commission(original["commission_id"]), original)
        self.assert_error("invalid_record", self.store.list_commissions)

    def test_data_directory_reparse_point_rejected_before_enumeration_or_write(self):
        self.store.initialize("测试")
        people = self.store.root / "data" / "people"
        original = Path.lstat

        def lstat(path):
            if path == people:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)

        with patch.object(Path, "lstat", lstat):
            person = make_person("测试人员")
            self.assert_error("unsafe_path", self.store.list_people)
            self.assert_error("unsafe_path", self.store.load_person, person["person_id"])
            self.assert_error("unsafe_path", self.store.save_person, person)
        self.assertEqual(list(people.iterdir()), [])

    def test_record_and_lock_cannot_alias_an_existing_file(self):
        self.store.initialize("测试")
        person = make_person("测试人员")
        record = self.store.root / "data" / "people" / f"{person['person_id']}.json"
        other = self.root / "other.json"
        other.write_bytes(b"{}")
        record.hardlink_to(other)
        self.store.lock_path.hardlink_to(other)
        self.assert_error("unsafe_path", self.store.load_person, person["person_id"])
        self.assert_error("unsafe_path", self.store.save_person, person)
        self.assert_error("unsafe_path", BoardService(self.store).register_person, "新人员")
        self.assertEqual(other.read_bytes(), b"{}")
        self.assertTrue(record.samefile(other))

    def test_data_directory_link_cannot_redirect_board_reads_or_writes(self):
        self.store.root.mkdir()
        target = self.root / "outside"
        target.mkdir()
        link = self.store.root / "data"
        if sys.platform == "win32":
            # Junctions do not require the Windows symlink privilege.
            from _winapi import CreateJunction

            CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        self.assert_error("unsafe_path", self.store.load_board)
        self.assert_error("unsafe_path", self.store.save_person, make_person("新人员"))
        self.assertEqual(list(target.iterdir()), [])

    def test_lock_excludes_other_process_until_release(self):
        path = self.root / "本地配置" / ".lock"
        script = """
import sys
from delegation_board.storage import DelegationError, file_lock
try:
    with file_lock(sys.argv[1], timeout=0.05):
        print("acquired")
except DelegationError as exc:
    print(exc.code)
"""

        def probe():
            result = subprocess.run(
                [sys.executable, "-B", "-c", script, str(path)], cwd=SRC, capture_output=True,
                text=True, check=True, timeout=10,
            )
            return result.stdout.strip()

        with file_lock(path):
            self.assertEqual(probe(), "busy")
        self.assertEqual(probe(), "acquired")


if __name__ == "__main__":
    unittest.main()
