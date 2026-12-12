from __future__ import annotations

import os
from pathlib import Path

from .models import DelegationError, optional_text, require_dict, validate_id
from .service import BoardService
from .storage import BoardStore, file_lock, read_json_file, write_json_file

CONFIG_ENV = "AI_DELEGATE_CONFIG"
BOARD_ENV = "AI_DELEGATE_BOARD"
PERSON_ENV = "AI_DELEGATE_PERSON"


def default_config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return base / "DelegationBoard" / "config.json"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "delegation-board" / "config.json"


def empty_config() -> dict:
    return {
        "schema_version": 1,
        "board_path": "",
        "person_id": "",
        "repository_paths": {},
    }


class LocalConfig:
    def __init__(self, path=None):
        self.path = Path(path or os.environ.get(CONFIG_ENV) or default_config_path()).expanduser().resolve()
        self.seen_path = self.path.with_name("seen.json")
        self.lock_path = self.path.with_name(".delegation-config.lock")
        if self.path in {self.seen_path, self.lock_path}:
            raise DelegationError("本机配置不能使用已读文件或锁文件的路径", "config")

    def load(self) -> dict:
        if not self.path.exists():
            return empty_config()
        record = read_json_file(self.path)
        if record.get("schema_version") != 1:
            raise DelegationError("本机配置 schema_version 不受支持", "unsupported_schema")
        unknown = set(record) - {"schema_version", "board_path", "person_id", "repository_paths"}
        if unknown:
            raise DelegationError("本机配置含未知字段：" + ", ".join(sorted(unknown)), "config")
        board_path = optional_text(record.get("board_path"), "board_path")
        person_id = optional_text(record.get("person_id"), "person_id")
        if person_id:
            validate_id(person_id, "per", "person_id")
        paths = require_dict(record.get("repository_paths") or {}, "repository_paths")
        normalized_paths = {}
        for repository_id, value in paths.items():
            validate_id(repository_id, "repo", "repository_paths key")
            normalized_paths[repository_id] = str(
                self._resolve_path(
                    require_config_path(value, f"repository_paths.{repository_id}"), self.path.parent
                )
            )
        return {
            "schema_version": 1,
            "board_path": str(self._resolve_path(board_path, self.path.parent)) if board_path else "",
            "person_id": person_id,
            "repository_paths": normalized_paths,
        }

    def save(self, record: dict) -> dict:
        write_json_file(self.path, record)
        return self.load()

    def update(
        self,
        *,
        board_path=None,
        person_id=None,
        repository_paths=None,
        remove_repositories=None,
        clear_person: bool = False,
    ) -> dict:
        with file_lock(self.lock_path):
            return self._update(board_path, person_id, repository_paths, remove_repositories, clear_person)

    def _update(self, board_path, person_id, repository_paths, remove_repositories, clear_person) -> dict:
        record = self.load()
        if board_path is not None:
            value = require_config_path(board_path, "board_path")
            record["board_path"] = str(self._resolve_path(value, Path.cwd()))
        if clear_person:
            record["person_id"] = ""
        elif person_id is not None:
            record["person_id"] = validate_id(person_id, "per", "person_id")
        paths = dict(record["repository_paths"])
        for repository_id in remove_repositories or []:
            validate_id(repository_id, "repo", "repository_id")
            paths.pop(repository_id, None)
        for repository_id, value in (repository_paths or {}).items():
            validate_id(repository_id, "repo", "repository_id")
            local_path = self._resolve_path(require_config_path(value, "repository_path"), Path.cwd())
            if not local_path.is_dir():
                raise DelegationError(f"业务仓库本机路径不是目录：{local_path}", "config")
            paths[repository_id] = str(local_path)
        record["repository_paths"] = paths
        return self.save(record)

    def effective(self, board_override=None, person_override=None) -> dict:
        record = self.load()
        board_path = board_override or os.environ.get(BOARD_ENV) or record["board_path"]
        person_id = person_override or os.environ.get(PERSON_ENV) or record["person_id"]
        if person_id:
            validate_id(person_id, "per", "person_id")
        return {
            "board_path": str(self._resolve_path(board_path, Path.cwd())) if board_path else "",
            "person_id": person_id,
            "repository_paths": record["repository_paths"],
        }

    def service(self, board_override=None, person_override=None) -> BoardService:
        effective = self.effective(board_override, person_override)
        if not effective["board_path"]:
            raise DelegationError(
                "尚未配置协调仓，请先运行 ai-delegate init 或 config set --board-path",
                "config",
                2,
            )
        return BoardService(
            BoardStore(effective["board_path"]),
            effective["person_id"] or None,
            effective["repository_paths"],
        )

    def load_seen(self, service: BoardService) -> set[str]:
        records = self._load_seen_records()
        return set(records.get(self._seen_key(service), []))

    def mark_seen(self, service: BoardService, event_ids) -> dict:
        event_ids = set(event_ids)
        for event_id in event_ids:
            validate_id(event_id, "evt", "event_id")
        key = self._seen_key(service)
        with file_lock(self.lock_path):
            records = self._load_seen_records()
            seen = set(records.get(key, []))
            new_ids = event_ids - seen
            if new_ids:
                actionable = {item["event"]["event_id"] for item in service.inbox(seen)}
                if not new_ids <= actionable:
                    raise DelegationError("只能标记本人当前待办中的事件，请刷新 inbox", "invalid_event")
                seen.update(new_ids)
                records[key] = sorted(seen)
                write_json_file(self.seen_path, {"schema_version": 1, "seen": records})
            return {"marked": len(new_ids), "total_seen": len(seen)}

    def _seen_key(self, service: BoardService) -> str:
        actor_id = service._actor()
        return f"{service.store.load_board()['board_id']}:{actor_id}"

    def _load_seen_records(self) -> dict:
        if not self.seen_path.exists():
            return {}
        record = read_json_file(self.seen_path)
        if record.get("schema_version") != 1:
            raise DelegationError("已读状态 schema_version 不受支持", "unsupported_schema")
        seen = require_dict(record.get("seen"), "seen")
        result = {}
        for key, event_ids in seen.items():
            if not isinstance(event_ids, list):
                raise DelegationError("已读状态必须是事件 ID 数组", "invalid_record")
            for event_id in event_ids:
                validate_id(event_id, "evt", "seen event_id")
            result[key] = event_ids
        return result

    @staticmethod
    def _resolve_path(value, base: Path) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = base / path
        return path.resolve()


def require_config_path(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DelegationError(f"{field} 必须是非空路径", "config")
    return value.strip()


def parse_repository_path(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or "=" not in value:
        raise DelegationError("仓库路径必须使用 repo_ID=本机路径 格式", "config")
    repository_id, path = value.split("=", 1)
    validate_id(repository_id, "repo", "repository_id")
    return repository_id, require_config_path(path, "repository_path")
