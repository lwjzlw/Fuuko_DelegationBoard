"""Checks shared by staged changes and the complete range of commits to exchange."""
from __future__ import annotations

import json
from pathlib import PurePosixPath
import re

from .models import (
    DelegationError, validate_board, validate_commission, validate_person, validate_repository,
)
from .service import BoardService

ROOT_FILES = {".gitignore", "README.md", "templates/commission.json", "templates/delivery.json"}
RECORDS = {
    "people": ("per", "person_id", validate_person),
    "repositories": ("repo", "repository_id", validate_repository),
    "commissions": ("com", "commission_id", validate_commission),
}


def allowed_path(path: str) -> bool:
    if path in ROOT_FILES or path == "data/board.json":
        return True
    parts = path.split("/")
    if len(parts) != 3 or parts[0] != "data" or parts[1] not in RECORDS:
        return False
    prefix = RECORDS[parts[1]][0]
    return re.fullmatch(prefix + r"_[0-9a-f]{32}\.json", parts[2]) is not None


def check_index(runner) -> None:
    # An ignored new person can pass disk validation but never reach another clone.
    ignored = runner.run(
        "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", "data", "templates"
    ).stdout.split("\0")
    missing = [path for path in ignored if allowed_path(path)]
    if missing:
        raise DelegationError("共享记录被 Git 忽略：" + ", ".join(missing), "ignored_records")
    for entry in runner.run("ls-files", "-v", "--stage", "-z").stdout.split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        if not allowed_path(path):
            raise DelegationError("专用协调仓中存在无关的已跟踪文件：" + path, "unrelated_changes")
        if not meta.startswith(("H 100644 ", "H 100755 ")):
            raise DelegationError("文件被隐藏、跳过检查或不是普通文件：" + path, "unsafe_index")


def _load_record(path: str, content: bytes) -> dict:
    try:
        record = json.loads(content.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise DelegationError(f"Git 中的记录不是有效 UTF-8 JSON：{path}", "invalid_json") from None
    if path == "data/board.json":
        return validate_board(record)
    _, field, validate = RECORDS[path.split("/")[1]]
    validate(record)
    if record[field] != PurePosixPath(path).stem:
        raise DelegationError(f"Git 记录与文件名不符：{path}", "invalid_record")
    return record


def _check_update(path: str, old: dict, new: dict) -> None:
    if path == "data/board.json" and old["board_id"] != new["board_id"]:
        raise DelegationError("协调仓 ID 不一致，已停止同步", "board_mismatch")
    if not path.startswith("data/commissions/"):
        return
    fixed = ("requester_id", "repository_id", "base_revision", "visibility", "title", "spec", "created_at")
    if any(old[key] != new[key] for key in fixed) or any(
        old[key] != new[key][:len(old[key])] for key in ("history", "deliveries")
    ):
        raise DelegationError(f"已发布委托、历史事件或已有交付被改写：{path}", "history_rewritten")


def check_snapshot(runner, tip: str) -> None:
    """Validate references from the Git tree itself, independently of local files."""
    files = {}
    for entry in runner.run("ls-tree", "--full-tree", "-r", "-z", tip).stdout.split("\0"):
        if not entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, kind, oid = meta.split()
        if not allowed_path(path) or mode not in {"100644", "100755"} or kind != "blob":
            raise DelegationError("不允许的 Git 对象：" + path, "unrelated_changes")
        if path.startswith("data/"):
            files[path] = oid
    if "data/board.json" not in files:
        raise DelegationError("Git 版本缺少协调仓主记录", "invalid_record")
    blobs = runner.blobs(set(files.values()))
    board = _load_record("data/board.json", blobs[files.pop("data/board.json")])
    groups = {name: [] for name in RECORDS}
    for path, oid in files.items():
        groups[path.split("/")[1]].append(_load_record(path, blobs[oid]))
    BoardService.validate_snapshot(board, **groups)


def check_changes(runner, revision_range: str | None = None) -> list[str]:
    """Read each change, including files added and removed between the two tips."""
    flags = ("--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "-z")
    if revision_range:
        if runner.run("rev-list", "--min-parents=2", "-1", revision_range, "--").stdout:
            raise DelegationError("同步范围含合并提交，请先人工核对多条历史", "merge_history")
        result = runner.run(
            "log", "--format=", "--no-notes", "--no-show-signature", "--root", *flags, revision_range, "--"
        )
    else:
        result = runner.run("diff", "--cached", *flags, "--")

    fields = result.stdout.removesuffix("\0").split("\0") if result.stdout else []
    if len(fields) % 2:
        raise DelegationError("无法解析 Git 变更记录", "git")
    changes = []
    paths = []
    for meta, path in zip(fields[::2], fields[1::2]):
        if not allowed_path(path):
            raise DelegationError("提交中存在非协议文件：" + path, "unrelated_changes")
        paths.append(path)
        _, mode, old_id, new_id, status = meta.split()
        if mode not in {"100644", "100755", "000000"}:
            raise DelegationError("协调仓只允许普通文件：" + path, "unsafe_index")
        if path.startswith("data/"):
            if status == "D":
                raise DelegationError("共享记录不能直接删除：" + path, "record_deleted")
            changes.append((path, None if status == "A" else old_id, new_id))

    if changes:
        objects = runner.blobs({oid for _, old, new in changes for oid in (old, new) if oid})
        for path, old, new in changes:
            record = _load_record(path, objects[new])
            if old:
                _check_update(path, _load_record(path, objects[old]), record)
    return paths
