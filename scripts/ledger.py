"""小型本地任务簿。按真实项目路径、任务和分工分开，绝不枚举模型的会话库。"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import time
import unicodedata

import cast
from cast import Fail
import workspace as ws
from workspace import digest

TTL = 14 * 86400
GRACE = 86400


class Busy(Fail):
    """A foreground turn takes priority over housekeeping."""


def label(value):
    name = unicodedata.normalize("NFC", value.strip())
    if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
        raise Fail("任务或分工名称应为 1 到 100 个可打印字符。", 1)
    return name


def directory(root):
    return Path(cast.ROOT, "projects", digest(os.fsencode(root))[:24])


def location(root, task, part):
    key = digest((task + "\0" + part).encode())[:32]
    return directory(root) / (key + ".json")


@contextmanager
def lock(path, shared=False):
    """同一分工不并发续接。进程退出时锁由内核释放，不依赖 PID 是否复用。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "a+b") as f:
        # Shared users may arrive during a brief receipt sweep. Never queue a second
        # turn on an active part or hold a lock while waiting for another agent.
        deadline = time.monotonic() + (0.6 if shared else 0.0)
        while True:
            try:
                fcntl.flock(f, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Busy("任务或目录正在使用，请先查看 status，避免重复派发。", 1) from None
                time.sleep(.02)
        yield


def read(root, path):
    if path.is_symlink():
        raise Fail("台账路径异常，已停止。", 1)
    with path.open(encoding="utf-8") as stream:
        rec = json.load(stream)
    if (not isinstance(rec, dict) or rec.get("version") != 1 or rec.get("project") != str(root)
            or path != location(root, rec["task"], rec["part"])):
        raise Fail("台账版本或任务归属不符，保留原文件。", 1)
    return rec


def records(root, task=None):
    for path in directory(root).glob("*.json"):
        if not re.fullmatch(r"[0-9a-f]{32}\.json", path.name):
            continue  # Ignore atomic writes in progress.
        try:
            rec = read(root, path)
        except FileNotFoundError:
            continue  # Another foreground command just expired this receipt.
        if not task or rec["task"] == task:
            yield rec


def select(root, task, part):
    if part:
        return label(part)
    parts = [r["part"] for r in records(root, task) if r["state"] != "closed"]
    if len(parts) > 1:
        raise Fail("这个任务有多个分工。请用 --part 选择 " + "、".join(sorted(parts)), 1)
    return parts[0] if parts else "main"


def save(root, rec):
    rec["updated"] = time.time()
    cast.write_json_atomic(str(location(root, rec["task"], rec["part"])), rec)


def get_active(root, task, part):
    path = location(root, task, part)
    if not path.exists():
        raise Fail("当前项目没有这项任务。请核对 --cwd、任务名和分工。", 1)
    rec = read(root, path)
    if rec["state"] == "closed":
        raise Fail("这项任务已经结项，不能续接。", 1)
    return rec


def visible(root, rec):
    if rec["state"] == "running":
        try:
            with lock(location(root, rec["task"], rec["part"]).with_suffix(".lock")):
                return dict(rec, state="interrupted")
        except Fail:
            pass
    return rec


def close(root, rec, forget=False, apply=True):
    if "base" in rec:
        p = Path(rec["cwd"])
        with ws.lease(p, removing=True):
            if (any(r["state"] != "closed" for r in records(p))
                    or any(r.get("cwd") == str(p) and (r["task"], r["part"]) != (rec["task"], rec["part"])
                           for r in records(root))):
                raise Fail("隔离目录还有其他任务，先核对它们的进度。", 1)
            ws.release(root, rec, apply)
    if not apply:
        return
    if forget:
        location(root, rec["task"], rec["part"]).unlink()
        return
    # Closed receipts contain neither conversation handles, response text nor source files.
    minimal = {k: rec[k] for k in ("version", "project", "task", "part", "scene", "turns", "created")}
    save(root, dict(minimal, state="closed"))


def due(rec, now):
    if rec["state"] == "closed":
        return now - rec["updated"] >= TTL
    return rec["state"] == "applied" and "base" in rec and now - rec["updated"] >= GRACE


def gc(root, apply, all_projects=False, automatic=False):
    """Only our own hashed directories. Re-read after locking. Any doubt keeps the item."""
    now, expired, finished, kept = time.time(), [], [], []
    here = directory(root)
    dirs = here.parent.glob("*") if all_projects else [here]
    errors = (Fail, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired)
    for folder in dirs:
        if not re.fullmatch("[a-f0-9]{24}", folder.name) or not folder.is_dir():
            continue
        try:
            if folder.resolve() != folder:
                raise Fail("台账目录指向其他位置。")
            project = root
            if folder != here:
                sample = next((p for p in folder.glob("*.json") if not p.name.startswith(".")), None)
                if not sample:
                    continue
                if sample.is_symlink():
                    raise Fail("台账文件指向其他位置。")
                project = Path(json.loads(sample.read_text(encoding="utf-8"))["project"])
                if not project.is_absolute() or directory(project) != folder:
                    raise Fail("项目归属不符。")
            if automatic and not any(due(r, now) for r in records(project)):
                continue
            if not automatic and not any(folder.glob("*.json")):
                continue
            with lock(folder / ".project.lock", shared=not apply):
                for rec in list(records(project)):
                    title = f"{project} · {rec['task']} / {rec['part']}"
                    if not due(rec, now):
                        if not automatic and rec["state"] != "closed" and now - rec["updated"] >= TTL:
                            kept.append(title + " · 超过 14 天未结项，请核对进度。")
                        continue
                    try:
                        if rec["state"] == "closed":
                            if apply:
                                path = location(project, rec["task"], rec["part"])
                                path.unlink()
                                path.with_suffix(".lock").unlink(missing_ok=True)
                            expired.append(title)
                        else:
                            if project.resolve() != project or not (project / ".git").exists():
                                raise Fail("原项目已移动或不可用。")
                            close(project, rec, apply=apply)
                            finished.append(title)
                    except errors as exc:
                        kept.append(title + " · " + str(exc)[:180])
        except Busy as exc:
            if not automatic:
                kept.append(folder.name + " · " + str(exc))
        except errors as exc:
            kept.append(folder.name + " · " + str(exc)[:180])
    return dict(receipts=expired, worktrees=finished, kept=kept)
