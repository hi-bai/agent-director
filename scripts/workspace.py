"""Git 工作区及变更验收。始终保留主目录现有修改，合回不提交。"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import filecmp
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import uuid

import cast
from cast import Fail


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(root, *args, data=None, codes=(0,)):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run([*cast.git_command(str(root)), *args],
                       input=data, capture_output=True, timeout=90, env=env)
    if r.returncode not in codes:
        raise Fail("Git 未完成。" + r.stderr.decode(errors="replace").strip()[:320], 1)
    return r.stdout


def project(path):
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        raise Fail("项目目录不存在。", 1)
    top = git(p, "rev-parse", "--show-toplevel", codes=(0, 128)).decode().rstrip("\n")
    return Path(top).resolve() if top else p


def scope(paths):
    result = []
    for item in paths:
        p = Path(item)
        if p.is_absolute() or not p.parts or ".." in p.parts or ".git" in p.parts:
            raise Fail("--allow 要用项目内的相对文件或目录名。", 1)
        result.append(str(p))
    return result


def outside(files, allowed):
    return [p for p in files if allowed and not any(p == a or p.startswith(a + "/") for a in allowed)]


def snapshot(path):
    head, files = cast.snapshot(str(path))
    return head, files, digest(json.dumps([head, files], sort_keys=True).encode())


def clean_head(path):
    if git(path, "status", "--porcelain", "--untracked-files=all"):
        raise Fail("主目录有未提交改动，保留原样。请先处理或选用独立干净目录。", 1)
    return git(path, "rev-parse", "--verify", "HEAD").decode().strip()


def prepare(root, managed):
    if not managed:
        return {"cwd": str(root)}
    if not (root / ".git").exists():
        raise Fail("独立工作树需要已有提交的 Git 仓库。普通目录请先准备副本，再明确指定 --in-place。", 1)
    base = clean_head(root)
    parent = Path(cast.ROOT, "worktrees")
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = parent / uuid.uuid4().hex
    git(root, "worktree", "add", "--detach", str(dest), base)
    return {"cwd": str(dest), "base": base}


@contextmanager
def lease(path, removing=False):
    """A reviewer can enter a managed checkout as its own project, even without a task."""
    if path.parent != Path(cast.ROOT, "worktrees"):
        yield
        return
    with os.fdopen(os.open(path / ".git", os.O_RDONLY | os.O_NOFOLLOW), "rb") as handle:
        try:
            fcntl.flock(handle, (fcntl.LOCK_EX if removing else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Fail("隔离目录正在被使用，稍后重试。", 1) from None
        yield


def verify(root, rec):
    p = Path(rec["cwd"])
    if not p.is_dir() or p.resolve() != p:
        raise Fail("任务目录丢失或位置发生变化。", 1)
    if "base" not in rec:
        if p != root:
            raise Fail("当前项目与任务目录不符。", 1)
        return p
    if (p.parent != Path(cast.ROOT, "worktrees") or not re.fullmatch("[a-f0-9]{32}", p.name)
            or not (p / ".git").is_file() or (p / ".git").is_symlink() or project(p) != p):
        raise Fail("工作树归属不明，保留现场。", 1)
    def common(folder):
        return (folder / git(folder, "rev-parse", "--git-common-dir").decode().strip()).resolve()
    admin = Path(git(p, "rev-parse", "--absolute-git-dir").decode().rstrip("\n"))
    if (common(p) != common(root) or admin != common(p) / "worktrees" / p.name
            or (admin / (admin / "gitdir").read_text().rstrip("\n")).resolve() != p / ".git"
            or git(p, "rev-parse", "HEAD").decode().strip() != rec["base"]
            or git(p, "branch", "--show-current").strip()):
        raise Fail("工作树来源、分支或提交发生了变化，保留现场。", 1)
    return p


def patch(path):
    flags = ("--binary", "--no-renames", "--no-ext-diff", "--no-textconv")
    diff = git(path, "diff", *flags, "HEAD", "--")
    new = git(path, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0")
    fresh = [git(path, "diff", "--no-index", *flags, "--", os.devnull, os.fsdecode(x), codes=(0, 1))
             for x in new if x]
    return diff + b"".join(fresh)


def inspect_tree(root, rec):
    p = verify(root, rec)
    if "base" not in rec:
        raise Fail("本任务没有独立工作树。", 1)
    data = patch(p)
    if not data:
        raise Fail("没有可合回的改动。", 1)
    _, files, _ = snapshot(p)
    if outside(files, rec["allow"]):
        raise Fail("改动超出约定路径，禁止合回。", 1)
    for path in files:
        f = p / path
        if f.is_symlink() and p not in f.resolve().parents:
            raise Fail("存在指向目录外的链接，禁止合回。", 1)
    return data


def apply(root, rec):
    if rec["state"] != "ready":
        raise Fail("仅可合回待验收且无异常的任务。", 1)
    data = inspect_tree(root, rec)
    if digest(data) != rec.get("patch"):
        raise Fail("执行结束后补丁已经改变，请重新核对并续接。", 1)
    head, dirty, _ = snapshot(root)
    if head != rec["base"]:
        raise Fail("主目录提交已前进，禁止覆盖。", 1)
    # Allow a previous part's unrelated files without changing the index.
    _, incoming, _ = snapshot(Path(rec["cwd"]))
    conflict = set(dirty).intersection(incoming)
    if conflict:
        raise Fail("主目录同名文件已变更，保留双方版本。" + "、".join(sorted(conflict)[:8]), 1)
    git(root, "apply", "--check", "--binary", "-", data=data)
    git(root, "apply", "--binary", "-", data=data)
    rec["state"] = "applied"


def same_file(left, right):
    """Git reverse-apply alone can pass if just part of a file still matches."""
    try:
        mode = left.lstat().st_mode
    except FileNotFoundError:
        return not os.path.lexists(right)
    if not os.path.lexists(right) or stat.S_IFMT(mode) != stat.S_IFMT(right.lstat().st_mode):
        return False
    if stat.S_ISLNK(mode):
        return os.readlink(left) == os.readlink(right)
    return stat.S_ISREG(mode) and filecmp.cmp(left, right, shallow=False)


def release(root, rec, apply=True):
    """只移除本任务创建的工作树。保留独有内容、未合回的补丁和忽略文件。"""
    if "base" not in rec:
        return
    p = verify(root, rec)
    admin = Path(git(p, "rev-parse", "--absolute-git-dir").decode().rstrip("\n"))
    if (admin / "locked").exists():
        raise Fail("工作树已被 Git 锁定。", 1)
    # Git status may hide edits under assume-unchanged, skip-worktree or submodules.
    index = git(p, "ls-files", "-v", "--stage", "-z").split(b"\0")
    if any(row and not row.startswith((b"H 100", b"H 120000 ")) for row in index):
        raise Fail("工作树含隐藏索引标记、子模块或冲突，保留现场。", 1)
    if git(p, "diff", "--cached", "--name-only", "-z"):
        raise Fail("工作树里有额外的暂存内容，请核对后再结项。", 1)
    if git(p, "ls-files", "--others", "--ignored", "--exclude-standard", "-z"):
        raise Fail("工作树有被忽略的文件，请核对后再结项。", 1)
    flags = []
    if git(p, "status", "--porcelain", "--untracked-files=all"):
        data = inspect_tree(root, rec)
        if rec["state"] != "applied" or digest(data) != rec.get("patch"):
            raise Fail("工作树仍有未验收的改动，保留目录和会话。", 1)
        # The patch must still be present in the destination, including binary and new files.
        git(root, "apply", "--check", "--reverse", "--binary", "-", data=data)
        _, paths, _ = snapshot(p)
        if not paths or any(not same_file(p / f, root / f) for f in paths):
            raise Fail("工作树和主目录的文件内容不同，保留两个版本。", 1)
        flags = ["--force"]
    if apply:
        git(root, "worktree", "remove", *flags, str(p))
