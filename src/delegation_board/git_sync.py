from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import os
from pathlib import Path
import subprocess

from .git_checks import allowed_path, check_changes, check_index, check_snapshot
from .models import DelegationError
from .service import BoardService
from .storage import BoardStore


class GitRunner:
    def __init__(self, root, timeout: float = 60):
        self.root = Path(root)
        self.timeout = timeout

    def run(self, *arguments, check: bool = True, batch: bytes | None = None) -> subprocess.CompletedProcess:
        environment = os.environ.copy()
        environment["GIT_TERMINAL_PROMPT"] = "0"
        environment["GIT_NO_REPLACE_OBJECTS"] = "1"
        if any(environment.get(key) for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
            raise DelegationError("Git 环境重定向了仓库或暂存区，请在独立环境运行", "not_dedicated")
        try:
            result = subprocess.run(
                ["git", "--literal-pathspecs", "-C", str(self.root), *arguments],
                stdin=subprocess.DEVNULL if batch is None else None,
                input=batch,
                capture_output=True,
                timeout=self.timeout,
                env=environment,
                check=False,
            )
        except FileNotFoundError:
            raise DelegationError("未找到 Git；普通委托流程仍可离线使用", "git_unavailable") from None
        except subprocess.TimeoutExpired:
            raise DelegationError(f"Git 操作超时：{arguments[0]}", "git_timeout") from None
        result.stderr = result.stderr.decode("utf-8", "replace")
        if batch is None:
            result.stdout = result.stdout.decode("utf-8", "replace")
        if check and result.returncode:
            raise DelegationError(git_error(result), "git")
        return result

    def blobs(self, ids: set[str]) -> dict[str, bytes]:
        # Parse byte counts rather than line endings, including on Windows.
        request = "".join(oid + "\n" for oid in ids).encode("ascii")
        stream = BytesIO(self.run("cat-file", "--batch", batch=request).stdout)
        blobs = {}
        for oid in ids:
            fields = stream.readline().split()
            if len(fields) != 3 or fields[:2] != [oid.encode("ascii"), b"blob"]:
                raise DelegationError("无法读取 Git 记录对象", "git")
            blobs[oid] = stream.read(int(fields[2]))
            if stream.read(1) != b"\n":
                raise DelegationError("Git 记录对象不完整", "git")
        return blobs


def git_error(result: subprocess.CompletedProcess) -> str:
    detail = (result.stderr or result.stdout).strip()
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", "replace")
    return detail or f"Git 退出码为 {result.returncode}"


def initialize_git(root) -> dict:
    store = BoardStore(root)
    if not store.exists():
        raise DelegationError("请先初始化协调仓数据", "not_found")
    runner = GitRunner(store.root)
    runner.run("init")
    return {"board_path": str(store.root), "git_initialized": True}


def sync_board(service: BoardService, *, pull_only: bool = False) -> dict:
    with service.store.lock():
        return _sync_board(service, pull_only)


def _branch(runner: GitRunner) -> str:
    top = runner.run("rev-parse", "--show-toplevel", check=False)
    if top.returncode:
        raise DelegationError("该协调仓尚未初始化 Git；可继续使用离线流程或先运行 git init", "not_git")
    if Path(top.stdout.strip()).resolve() != runner.root:
        raise DelegationError("协调仓必须是独立 Git 工作树根目录，不能同步其父仓库", "not_dedicated")
    git_dir = Path(runner.run("rev-parse", "--absolute-git-dir").stdout.strip())
    for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer", "BISECT_LOG"):
        if (git_dir / marker).exists():
            raise DelegationError(f"Git 操作尚未结束（{marker}），已停止同步", "git_in_progress")
    branch_result = runner.run("symbolic-ref", "--quiet", "HEAD", check=False)
    if branch_result.returncode or not branch_result.stdout.startswith("refs/heads/"):
        raise DelegationError("detached HEAD 不能同步；请先切回分支", "detached_head")
    return branch_result.stdout.strip().removeprefix("refs/heads/")


@dataclass(frozen=True)
class Target:
    remote: str
    ref: str
    tip: str


def _fetch_target(runner: GitRunner, branch: str, head: str) -> Target | None:
    remotes = runner.run("remote").stdout.splitlines()
    remote = runner.run("config", "--get", f"branch.{branch}.remote", check=False).stdout.strip()
    refs = runner.run("config", "--get-all", f"branch.{branch}.merge", check=False).stdout.splitlines()
    if not remotes and not remote and not refs:
        return None
    configured = bool(remote or refs)
    if not configured and remotes == ["origin"]:
        remote, refs = "origin", [f"refs/heads/{branch}"]
    if remote not in remotes or remote.startswith("-") or len(refs) != 1 or not refs[0].startswith("refs/heads/"):
        raise DelegationError("请先设置唯一明确的远端上游分支", "no_upstream")
    ref = refs[0]
    runner.run("check-ref-format", ref)
    urls = runner.run("remote", "get-url", "--all", remote).stdout.splitlines()
    push_urls = runner.run("remote", "get-url", "--push", "--all", remote).stdout.splitlines()
    mirror = runner.run("config", "--bool", "--get", f"remote.{remote}.mirror", check=False)
    if len(urls) != 1 or urls != push_urls or mirror.stdout.strip() == "true":
        raise DelegationError("同步需要唯一且相同的拉取和推送地址，不能使用镜像远端", "unsafe_remote")

    if not configured or not head:
        probe = runner.run("ls-remote", "--exit-code", "--heads", "--", remote, check=False)
        if probe.returncode == 2:
            return Target(remote, ref, "")
        if probe.returncode:
            raise DelegationError("无法检查远端分支：" + git_error(probe), "remote")
        raise DelegationError("远端已有分支，请先核对团队分支并设置上游", "no_upstream")

    tracking = f"refs/remotes/{remote}/{ref.removeprefix('refs/heads/')}"
    runner.run("check-ref-format", tracking)
    previous = runner.run("rev-parse", "--verify", "--quiet", tracking, check=False).stdout.strip()
    # Leave the old tracking ref intact until ancestry is verified. Retrying
    # after a remote rollback must not silently republish withdrawn commits.
    fetch = runner.run(
        "fetch", "--no-tags", "--no-recurse-submodules", "--no-prune", "--refmap=", "--",
        remote, ref,
        check=False,
    )
    if fetch.returncode:
        raise DelegationError("无法获取上游分支：" + git_error(fetch), "pull_failed")
    tip = runner.run("rev-parse", "--verify", "FETCH_HEAD^{commit}").stdout.strip()
    if previous != tip:
        if previous and runner.run("merge-base", "--is-ancestor", previous, tip, check=False).returncode:
            raise DelegationError("已知上游历史被回退或改写，已停止同步，请人工核对", "upstream_rewritten")
        runner.run("update-ref", "--no-deref", tracking, tip, previous or "0" * len(tip))
    return Target(remote, ref, tip)


def _fast_forward(runner: GitRunner, head: str, tip: str) -> None:
    ahead, behind = runner.run("rev-list", "--left-right", "--count", f"{head}...{tip}").stdout.split()
    if ahead != "0" and behind != "0":
        raise DelegationError("本地与上游分叉，请保留两边提交并人工协调", "pull_failed")
    if behind == "0":
        return
    check_changes(runner, f"{head}..{tip}")
    check_snapshot(runner, tip)
    pull = runner.run("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", tip, check=False)
    if pull.returncode:
        raise DelegationError(
            "无法快进，本地改动已保留。若为竞争接单，请先核对远端记录：\n" + git_error(pull), "pull_failed"
        )


def _sync_board(service: BoardService, pull_only: bool) -> dict:
    runner = GitRunner(service.store.root)
    branch = _branch(runner)
    entries = read_status(runner)
    ensure_safe_entries(entries)
    check_index(runner)
    head = runner.run("rev-parse", "--verify", "--quiet", "HEAD", check=False).stdout.strip()
    target = _fetch_target(runner, branch, head)
    if pull_only and (not target or not target.tip):
        raise DelegationError("只拉取需要已有的团队上游分支", "no_upstream")
    if target and target.tip and head != target.tip:
        _fast_forward(runner, head, target.tip)
        entries = read_status(runner)
        ensure_safe_entries(entries)
        check_index(runner)

    validation = service.validate_all()
    upstream = f"{target.remote}/{target.ref.removeprefix('refs/heads/')}" if target else None
    if pull_only:
        return {
            "branch": branch, "upstream": upstream, "pulled": True, "committed": False, "commit": "",
            "pushed": False, "changed_paths": [], "valid": validation["valid"],
            "pending_local_changes": bool(entries) or runner.run("rev-parse", "HEAD").stdout.strip() != target.tip,
        }
    changed_paths = sorted({path for entry in entries if entry["status"][1] != " " for path in entry["paths"]})
    if changed_paths:
        runner.run(
            "add", "--all", "--pathspec-from-file=-", "--pathspec-file-nul",
            batch=("\0".join(changed_paths) + "\0").encode("utf-8"),
        )
    staged = check_changes(runner)

    commit_id = ""
    if staged:
        commit = runner.run("commit", "-m", "chore: sync delegation board", check=False)
        if commit.returncode:
            raise DelegationError("提交失败；暂存现场已保留：\n" + git_error(commit), "commit_failed")
        commit_id = runner.run("rev-parse", "HEAD").stdout.strip()

    pushed = False
    if target:
        # Pin the exact commit checked here. A bare push can follow pushRemote,
        # matching refspecs or a different HEAD if another Git client is active.
        tip = runner.run("rev-parse", "--verify", "HEAD").stdout.strip()
        if not target.tip or tip != target.tip:
            check_changes(runner, f"{target.tip}..{tip}" if target.tip else tip)
            check_snapshot(runner, tip)
            if _branch(runner) != branch or read_status(runner):
                raise DelegationError("同步期间工作树发生变化，请重新核对", "changed_during_sync")
            _push(runner, branch, target, tip)
            pushed = True

    return {
        "branch": branch,
        "upstream": upstream,
        "pulled": bool(target and target.tip),
        "committed": bool(commit_id),
        "commit": commit_id,
        "pushed": pushed,
        "changed_paths": staged,
        "valid": validation["valid"],
    }


def _push(runner: GitRunner, branch: str, target: Target, tip: str) -> None:
    push = runner.run(
        "push", "--no-follow-tags", "--recurse-submodules=no", "--", target.remote, f"{tip}:{target.ref}",
        check=False,
    )
    if push.returncode:
        raise DelegationError(
            "普通推送失败，未重试或强推。本地提交已保留，请人工核对远端委托状态：\n" + git_error(push),
            "push_failed",
        )
    if not target.tip:
        tracking = target.remote + "/" + target.ref.removeprefix("refs/heads/")
        result = runner.run("branch", "--set-upstream-to=" + tracking, "--", branch, check=False)
        if result.returncode:
            raise DelegationError("首次推送已成功，但未能设置上游，请手动核对该分支", "tracking_failed")


def read_status(runner: GitRunner) -> list[dict]:
    result = runner.run("status", "--porcelain=v1", "-z", "--untracked-files=all")
    tokens = result.stdout.split("\0")
    entries = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if len(token) < 4:
            raise DelegationError("无法解析 Git 状态", "git")
        status = token[:2]
        paths = [token[3:]]
        if "R" in status or "C" in status:
            if index >= len(tokens) or not tokens[index]:
                raise DelegationError("无法解析 Git 重命名状态", "git")
            paths.append(tokens[index])
            index += 1
        entries.append({"status": status, "paths": paths})
    return entries


def ensure_safe_entries(entries: list[dict]) -> None:
    conflicts = [entry["paths"][0] for entry in entries if is_conflict(entry["status"])]
    if conflicts:
        raise DelegationError("存在未解决冲突：" + ", ".join(conflicts), "conflict")
    unrelated = sorted(
        path for entry in entries for path in entry["paths"] if not allowed_path(path)
    )
    if unrelated:
        raise DelegationError(
            "发现不属于协调仓协议的改动，未暂存、未提交：" + ", ".join(unrelated),
            "unrelated_changes",
        )
    partial = [entry["paths"][0] for entry in entries if entry["status"] != "??" and " " not in entry["status"]]
    if partial:
        raise DelegationError("文件同时有已暂存和未暂存改动，请先核对：" + ", ".join(partial), "partial_stage")
    for entry in entries:
        if ("D" in entry["status"] or "R" in entry["status"]) and entry["paths"][-1].startswith("data/"):
            raise DelegationError("共享记录不能直接删除或改名：" + entry["paths"][-1], "record_deleted")


def is_conflict(status: str) -> bool:
    return "U" in status or status in {"AA", "DD"}


