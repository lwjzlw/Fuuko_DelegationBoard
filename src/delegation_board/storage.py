from __future__ import annotations

from contextlib import contextmanager
import errno
import importlib.resources
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time

from .models import (
    DelegationError,
    make_board,
    validate_board,
    validate_commission,
    validate_id,
    validate_person,
    validate_repository,
)


def read_json_file(path: Path) -> dict:
    path = Path(path)
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            value = json.load(handle)
    except FileNotFoundError:
        raise DelegationError(f"记录不存在：{path.name}", "not_found") from None
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise DelegationError(f"JSON 无法读取：{path.name}：{exc}", "invalid_json") from None
    except OSError as exc:
        raise DelegationError(f"无法读取 {path}：{exc}", "io") from None
    if not isinstance(value, dict):
        raise DelegationError(f"JSON 顶层必须是对象：{path.name}", "invalid_json")
    return value


def write_json_file(path: Path, record: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise DelegationError(f"无法写入 {path}：{exc}", "io") from None


def _check_entry(path: Path, *, directory: bool = False) -> None:
    """Check one component without following links, including Windows junctions."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return  # New records and empty directories omitted by Git are both valid.
    except OSError as exc:
        raise DelegationError(f"无法检查路径 {path}：{exc}", "io") from None
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if reparse or not valid:
        raise DelegationError(f"拒绝链接、重解析点或类型异常的路径：{path}", "unsafe_path")


def _try_lock(handle) -> bool:
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or getattr(exc, "winerror", None) in (32, 33):
            return False
        raise


@contextmanager
def file_lock(path: Path, timeout: float = 10.0):
    """Keep a stable lock file across atomic replacements of the protected data."""
    path = Path(path)
    try:
        _check_entry(path.parent, directory=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        _check_entry(path)
        handle = path.open("a+b")
    except OSError as exc:
        raise DelegationError(f"无法打开锁文件 {path}：{exc}", "io") from None

    with handle:
        deadline = time.monotonic() + timeout
        try:
            while not _try_lock(handle):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DelegationError(f"另一个进程正在使用 {path.name}，请稍后重试", "busy")
                time.sleep(min(0.05, remaining))
        except OSError as exc:
            raise DelegationError(f"无法锁定 {path}：{exc}", "io") from None
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class BoardStore:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self._thread_lock = threading.Lock()

    @property
    def board_path(self) -> Path:
        return self.root / "data" / "board.json"

    @property
    def lock_path(self) -> Path:
        return self.root / ".delegation-board.lock"

    def exists(self) -> bool:
        self._check_data_path(self.board_path)
        return self.board_path.is_file()

    def initialize(self, name: str) -> dict:
        if self.root.exists() and (
            not self.root.is_dir() or any(item.name != ".git" for item in self.root.iterdir())
        ):
            raise DelegationError("初始化目标必须是不存在、空目录或仅含 .git 的目录", "already_exists")
        board = make_board(name)
        self.root.mkdir(parents=True, exist_ok=True)
        source = importlib.resources.files("delegation_board").joinpath("resources", "board")
        self._copy_resources(source, self.root)
        for relative in ("data/people", "data/repositories", "data/commissions", "templates"):
            (self.root / relative).mkdir(parents=True, exist_ok=True)
        self.write_json(self.board_path, board)
        return board

    def _copy_resources(self, source, destination: Path) -> None:
        for item in source.iterdir():
            target = destination / item.name
            if item.is_dir():
                target.mkdir(exist_ok=True)
                self._copy_resources(item, target)
            else:
                target.write_bytes(item.read_bytes())

    @contextmanager
    def lock(self, timeout: float = 10.0):
        if not self._thread_lock.acquire(timeout=timeout):
            raise DelegationError("本机协调仓正忙，请稍后重试", "busy")
        try:
            if not self.root.is_dir():
                raise DelegationError("协调仓目录不存在", "not_found")
            with file_lock(self.lock_path, timeout):
                yield
        finally:
            self._thread_lock.release()

    def _check_data_path(self, path: Path, *, directory: bool = False) -> None:
        try:
            relative = path.relative_to(self.root / "data")
        except ValueError:
            raise DelegationError("记录路径不在协调仓 data 目录下", "unsafe_path") from None
        if not relative.parts or ".." in relative.parts:
            raise DelegationError("记录路径不在协调仓 data 目录下", "unsafe_path")
        current = self.root
        _check_entry(current, directory=True)
        for part in ("data", *relative.parts[:-1]):
            current /= part
            _check_entry(current, directory=True)
        _check_entry(path, directory=directory)

    def read_json(self, path: Path) -> dict:
        self._check_data_path(path)
        return read_json_file(path)

    def write_json(self, path: Path, record: dict) -> None:
        self._check_data_path(path)
        write_json_file(path, record)

    def load_board(self) -> dict:
        return validate_board(self.read_json(self.board_path))

    def _record_path(self, directory: str, value: str, prefix: str, id_field: str) -> Path:
        if validate_id(value, prefix, id_field) != value:
            raise DelegationError(f"{id_field} 不能有首尾空白")
        return self.root / "data" / directory / f"{value}.json"

    def _read_record(self, path: Path, validator, id_field: str) -> dict:
        record = validator(self.read_json(path))
        if path.name != f"{record[id_field]}.json":
            raise DelegationError(f"文件名与 {id_field} 不一致：{path.name}", "invalid_record")
        return record

    def _records(self, directory: str, validator, id_field: str) -> list[dict]:
        folder = self.root / "data" / directory
        self._check_data_path(folder, directory=True)
        return [self._read_record(path, validator, id_field) for path in sorted(folder.glob("*.json"))]

    def list_people(self) -> list[dict]:
        return self._records("people", validate_person, "person_id")

    def list_repositories(self) -> list[dict]:
        return self._records("repositories", validate_repository, "repository_id")

    def list_commissions(self) -> list[dict]:
        return self._records("commissions", validate_commission, "commission_id")

    def load_person(self, person_id: str) -> dict:
        path = self._record_path("people", person_id, "per", "person_id")
        return self._read_record(path, validate_person, "person_id")

    def load_repository(self, repository_id: str) -> dict:
        path = self._record_path("repositories", repository_id, "repo", "repository_id")
        return self._read_record(path, validate_repository, "repository_id")

    def load_commission(self, commission_id: str) -> dict:
        path = self._record_path("commissions", commission_id, "com", "commission_id")
        return self._read_record(path, validate_commission, "commission_id")

    def save_person(self, record: dict) -> None:
        validate_person(record)
        path = self._record_path("people", record["person_id"], "per", "person_id")
        self.write_json(path, record)

    def save_repository(self, record: dict) -> None:
        validate_repository(record)
        path = self._record_path("repositories", record["repository_id"], "repo", "repository_id")
        self.write_json(path, record)

    def save_commission(self, record: dict) -> None:
        validate_commission(record)
        path = self._record_path("commissions", record["commission_id"], "com", "commission_id")
        self.write_json(path, record)
