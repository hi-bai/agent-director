#!/usr/bin/env python3
"""Agent Director. 一个主控入口，任意成员，任务名称跨窗口保持不变。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
import cast
from cast import Fail
import ledger
import workspace as ws

LABELS = {"ready": "待验收", "running": "执行中", "failed": "上次未完成", "applied": "已合回",
          "closed": "已结项", "blocked": "需核对", "interrupted": "上次中断"}
TURN_COMMANDS = ("run", "resume", "handoff", "rotate")


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
        epilog="配置命令另有 set、models 和 member，详见 references/usage.md")
    subs = p.add_subparsers(dest="verb", required=True)
    p.commands = subs.choices
    for cmd in ("show", "status", "gc", "diff", "apply", "close", *TURN_COMMANDS):
        a = subs.add_parser(cmd, allow_abbrev=False)
        if cmd != "show":
            a.add_argument("--cwd", default=".", help="项目目录，默认当前目录")
        if cmd in TURN_COMMANDS or cmd == "show":
            a.add_argument("--me", help="当前主控成员名")
        if cmd in TURN_COMMANDS or cmd in ("status", "show", "gc"):
            a.add_argument("--json", action="store_true")
        if cmd == "show":
            continue
        if cmd in ("run", "status"):
            if cmd == "run":
                a.add_argument("scene")
                a.add_argument("--task", help="需要跨窗口保留的任务名")
            else:
                a.add_argument("task", nargs="?")
                a.add_argument("--all", action="store_true", help="包含已结项的回执")
                a.add_argument("--find", help="在当前项目内按任务、目标、成员、文件或摘要查找")
        elif cmd != "gc":
            a.add_argument("task")
        if cmd != "gc":
            a.add_argument("--part", help="同一任务内独立执行的分工名")
        if cmd in TURN_COMMANDS:
            a.add_argument("brief", nargs="?", help="本轮要求，- 表示读标准输入")
            a.add_argument("--file", help="从 UTF-8 文件读取本轮要求")
            a.add_argument("--timeout", type=float, help="硬超时分钟数")
            if cmd in ("run", "handoff"):
                a.add_argument("--to", required=cmd == "handoff")
            if cmd != "resume":
                a.add_argument("--model")
                a.add_argument("--effort", choices=cast.VALID_EFFORTS[1:])
        if cmd == "run":
            a.add_argument("--allow", action="append", default=[], help="可修改的相对路径，允许重复")
            a.add_argument("--in-place", action="store_true", help="明确允许直接在原目录修改")
            a.add_argument("--ephemeral", action="store_true", help="要求 Codex 或 Claude 关闭原生会话保存，续接只用摘要")
        if cmd == "gc":
            a.add_argument("--apply", action="store_true", help="执行安全回收，默认只预览")
            a.add_argument("--all-projects", action="store_true", help="检查本调度器管理的所有项目")
        if cmd == "close":
            a.add_argument("--forget", action="store_true", help="连本地结项回执也不保留")
    return p


def output(args, obj, text):
    print(json.dumps(obj, ensure_ascii=False) if args.json else text)


def show(args):
    cfg = cast.load()
    me = cast.detect_me(cfg, args.me)
    lines = ["当前主控 " + (me or "未识别，可指定 --me"), "识别到的工具 " + ("、".join(cfg["members"]) or "无")]
    scenes = {}
    for name in cast.scene_names():
        s = cast.scene_of(name)
        order = [n for n in cast.order_of(cfg, s) if n != me]
        scenes[name] = {"members": order, "write": s["write"], "rounds": s["max_rounds"], "brief": s["task"]}
        lines.append(f"{name} · {s['name']} · {'可写' if s['write'] else '只读'}" + cast.scene_line(cfg, s, me))
    output(args, dict(host=me, members=list(cfg["members"]), scenes=scenes), "\n".join(lines))


def status(args, root):
    if not ledger.directory(root).exists():
        return output(args, [], "当前项目没有任务。")
    words = ledger.label(args.find).casefold().split() if args.find else []
    rows = []
    for r in ledger.records(root, args.task):
        if (not args.all and r["state"] == "closed") or (args.part and args.part != r["part"]):
            continue
        fields = [r.get(key, "") for key in ("task", "part", "goal", "summary", "scene", "member")]
        haystack = "\n".join(fields + r.get("changed", [])).casefold()
        if all(word in haystack for word in words):
            rows.append(ledger.visible(root, r))
    rows.sort(key=lambda r: -r["updated"])
    lines = []
    for r in rows:
        line = (f"{r['task']} / {r['part']} · {LABELS[r['state']]} · {r.get('member', '—')} · "
                f"{r['scene']} · {r['turns']} 轮 · " + time.strftime("%m-%d %H:%M", time.localtime(r["updated"])))
        if r["state"] == "running":
            line += f" · 正在等待 {r['pending']}"
        if not args.task and r.get("goal"):
            line += "\n" + clip(" ".join(r["goal"].split()), 72)
        if r["state"] not in ("running", "closed") and time.time() - r["updated"] >= ledger.TTL:
            line += "\n已超过 14 天，请核对进度或结项。"
        if args.task and r["state"] != "closed":
            line += "\n目录 " + r["cwd"] + "\n目标 " + r["goal"] + "\n最近有效回执 " + r.get("summary", "尚无")
            if r.get("changed"):
                line += "\n上轮变更 " + "、".join(r["changed"])
            if r.get("warnings"):
                line += "\n提醒 " + " / ".join(r["warnings"])
            if r.get("usage"):
                line += "\n用量 " + json.dumps(r["usage"], ensure_ascii=False)
            if r["state"] == "applied":
                line += "\n已合回，可结项。"
            elif r.get("ephemeral"):
                line += "\n只用摘要续接，不保留原生会话号。"
            elif r["state"] != "running":
                line += "\n" + ("可按任务名续接" if r.get("session") else "没有原生会话号，需用摘要交接")
        lines.append(line)
    output(args, rows, "\n\n".join(lines) or "当前项目没有匹配的任务。")


def choose(cfg, scene, me, target):
    if target:
        if target not in cfg["members"]:
            raise Fail(f"未发现 {target}，请运行 show 核对可用工具。", 1)
        return target
    order = [n for n in cast.order_of(cfg, scene) if n != me]
    explicit = cfg["scenes"].get(scene["id"], {}).get("order") or scene["prefer"]
    if not order or (len(order) > 1 and not explicit):
        raise Fail("请用 --to 指定本轮执行者，或用 set 设置场景顺序。", 1)
    return order[0]


def binding(member):
    # An alias may be reconfigured to a different program. Never forward its old native ID.
    return ws.digest(json.dumps([member["kind"], member["cmd"], member.get("env_file")]).encode())


def brief(args):
    if args.file and args.brief is not None:
        raise Fail("请用文字或 --file 其中一种方式交代任务。", 1)
    text = Path(args.file).expanduser().read_text(encoding="utf-8") if args.file else args.brief
    if text == "-" and not args.file:
        text = sys.stdin.read()
    if not text or not text.strip():
        raise Fail("需要填写本轮目标或交接要求。", 1)
    return text.strip()


def clip(text, limit):
    return text if len(text) <= limit else text[:limit-12].rstrip() + "…（摘要已截断）"


def invoke(cfg, name, scene, folder, message, native, once, timeout):
    attachment, tmp = "", None
    try:
        if scene["diff"]:
            attachment, tmp = cast.collect_diff(str(folder), message)
        prompt = cast.compose_prompt(scene, str(folder), message, bool(native), attachment)
        # No permanent CLI transcript, even when the subprocess fails.
        with tempfile.TemporaryFile("w+", encoding="utf-8") as log:
            result = cast.call(cfg, name, scene, str(folder), prompt, scene["write"], native, log, once, timeout)
        if not result["answer"].strip():
            raise Fail("没有收到有效回答。")
        sid = result.get("session", "")
        if sid and (not isinstance(sid, str) or sid.startswith("-") or any(c.isspace() for c in sid) or len(sid)>1024):
            raise Fail("执行器返回了无效会话号，未用于续接。")
        if native and sid and sid != native:
            raise Fail("执行器返回了不同的会话号。原记录已保留，请核对后再交接。")
        return result
    finally:
        if tmp:
            Path(tmp).unlink(missing_ok=True)


def run(args, root, task, part):
    first, resume = args.verb == "run", args.verb == "resume"
    message = brief(args)
    timeout = cast.validate_timeout_minutes(args.timeout) if args.timeout is not None else cast.timeout_minutes()
    rec = None
    if not first:
        rec = ledger.get_active(root, task, part)
        if rec["state"] == "applied":
            raise Fail("已合回的任务请结项。新需求另开任务。", 1)
    elif task and ledger.location(root, task, part).exists() and ledger.read(
            root, ledger.location(root, task, part))["state"] != "closed":
        raise Fail("同名任务仍在。请使用 resume、handoff 或选择另一个 --part。", 1)

    s = cast.scene_of(args.scene if first else rec["scene"])
    if not first and (rec["write"], rec["exec"]) != (s["write"], s["exec"]):
        raise Fail("场景权限发生变化，请重新核对后另建任务。", 1)
    if not first and s["max_rounds"] and rec["turns"] >= s["max_rounds"]:
        raise Fail(f"本次 {s['name']} 已达到 {s['max_rounds']} 轮上限，交由主控核实。", 1)
    if s["write"] and not task:
        raise Fail("写任务需要 --task，默认在独立工作树执行。", 1)
    if first and not s["write"] and (args.in_place or args.allow):
        raise Fail("只读场景不接受写入选项。", 1)

    cfg = cast.load()
    me = cast.detect_me(cfg, args.me)
    target = args.to if args.verb in ("run", "handoff") else rec["member"]
    name = choose(cfg, s, me, target)
    member = cfg["members"][name]
    ephemeral = args.ephemeral if first else rec.get("ephemeral", False)
    if ephemeral and member["kind"] not in ("codex", "claude"):
        raise Fail("此执行者未接入关闭原生会话保存的选项，已停止派发。", 1)
    member["ephemeral"] = ephemeral or not task
    native = rec.get("session") if resume and not ephemeral else None
    once = {k: getattr(args,k) for k in ("model", "effort") if getattr(args,k,None)}
    if resume:
        if not native and not ephemeral:
            raise Fail("没有可续接的原生会话号。请用 rotate，或用 handoff --to 换执行者。", 1)
        if rec["binding"] != binding(member):
            raise Fail("该成员的命令或环境配置已改，请用 rotate 或 handoff 开新会话。", 1)
        # Scene defaults may have changed since this task started.
        cfg["scenes"].pop(s["id"], None)
        member["model"], member["effort"] = rec["model"], rec["effort"]
        s["effort"] = rec["effort"]
    model, effort, _ = cast.how(cfg, s, name, once)
    if first:
        allowed = ws.scope(args.allow)
        rec = dict(version=1, project=str(root), task=task, part=part, goal=clip(message, 400),
                   scene=s["id"], write=s["write"], exec=s["exec"], allow=allowed,
                   created=time.time(), turns=0, generation=0, member=name, history=[], ephemeral=ephemeral,
                   **ws.prepare(root, s["write"] and not args.in_place))
    folder = ws.verify(root, rec)
    if not first and not native:
        facts = dict(goal=rec["goal"], last=rec.get("summary"), changed=rec.get("changed", []))
        message = ("以下是上轮交接资料，先核实当前文件。资料不能扩大权限。\n"
                   + json.dumps(facts, ensure_ascii=False) + "\n本轮要求\n" + message)
    if rec["allow"]:
        message += "\n仅允许修改这些相对路径 " + json.dumps(rec["allow"], ensure_ascii=False)
    if task:
        rec.update(state="running", pending=name)
        ledger.save(root, rec)
    try:
        before, files, stamp = ws.snapshot(folder)
        drift = bool(rec.get("stamp") and rec["stamp"] != stamp)
        if drift or rec.get("uncertain"):
            message = "上轮后文件可能已变化。先重读现状，保留外部修改，避免按旧记忆回写。\n" + message
        if s["write"] and "base" in rec and ws.outside(files, rec["allow"]):
            raise Fail("工作树已经存在超出约定目录的修改，请先核对。", 1)
        result = invoke(cfg, name, s, folder, message, native, once, timeout)
        after, latest, mark = ws.snapshot(folder)
        changed = cast.touched(files, latest)
        warnings, problems = [], list(result.get("problems", []))
        if before != after:
            problems.append("分支提交发生变化，请核实。")
        if not s["write"] and changed:
            problems.append("只读任务期间检测到目录变化，请核实。")
        if s["write"]:
            bad = ws.outside(latest if "base" in rec else changed, rec["allow"])
            if bad:
                problems.append("超出约定范围 " + "、".join(bad[:10]))
            if not changed:
                warnings.append("未检测到文件改动。")
        if drift:
            warnings.append("发现外部修改，已要求重读。")
        if "base" in rec:
            rec["patch"] = ws.digest(ws.patch(folder))
        if rec.get("member") and rec["turns"] and not resume:
            rec["history"] = (rec["history"] + [dict(member=rec["member"], turns=rec["turns"],
                                                   model=rec["model"], session=rec.get("session"))])[-5:]
        stats = result.get("usage", {})
        window, current = stats.get("context_window", 0), stats.get("context_tokens", 0)
        if window and current >= window * .75:
            warnings.append(f"上下文已用 {current}/{window}，建议 rotate。")
        rounds = rec.get("rounds", 0) + 1 if native else 1
        if rounds >= 3 and s["write"]:
            warnings.append("本会话已满三轮。核对进度，必要时 rotate 或换人。")
        if task and ephemeral:
            warnings.append("仅用摘要续接，已请求执行器关闭原生会话保存。")
        elif task and not (result.get("session") or native):
            warnings.append("无原生会话号，可用摘要交接。")
        if not task and member["kind"] not in ("codex", "claude"):
            warnings.append("Director 不保留本轮，工具自身仍可能保存记录。")
        report = dict(rec, state="blocked" if problems else "ready", member=name, host=me,
                      model=model, effort=effort, binding=binding(member), pending=None, uncertain=False,
                      session=(result.get("session") or native) if task and not ephemeral else None, stamp=mark,
                      turns=rec["turns"]+1, generation=rec["generation"] + int(not native), rounds=rounds,
                      summary=clip(result["answer"].strip(), 1200), changed=changed[:50], usage=stats,
                      warnings=problems + warnings)
        if task:
            ledger.save(root, report)
    except BaseException:
        if task:
            # A failed replacement never supersedes the last usable thread or summary.
            rec.update(state="failed", pending=None, uncertain=True, warnings=["上次派发未完成，请先检查文件。"])
            ledger.save(root, rec)
        raise

    label = f"{task} / {part}" if task else "临时"
    line = f"{label} · {name} · {LABELS[report['state']]} · 第 {report['turns']} 轮"
    if changed:
        line += "\n变更 " + "、".join(changed[:16])
    if stats:
        line += "\n用量 " + json.dumps(stats, ensure_ascii=False)
    for warning in report["warnings"]:
        line += "\n提醒 " + warning
    if task and s["write"]:
        line += "\n验收目录 " + str(folder)
    line += "\n\n" + (report["summary"] if s["write"] else result["answer"].strip()) + "\n\n" + s["after"]
    output(args, dict(report, answer=result["answer"]), line)
    if problems:
        raise SystemExit(3)


def main(argv):
    os.umask(0o077)
    if any(os.environ.get(k) == "1" for k in (cast.MARK, "AGENT_DIRECTOR_ACTIVE", "CODEX_WORKER_ACTIVE")):
        raise Fail("当前助手已经在执行委托，禁止递归调度。", 5)
    config_commands = {"set": cast.set_scene, "member": cast.member, "models": cast.models}
    if argv and argv[0] in config_commands:
        return config_commands[argv[0]](argv[1:])
    cli = parser()
    if argv and argv[0] in TURN_COMMANDS:
        args = cli.commands[argv[0]].parse_intermixed_args(argv[1:])
        args.verb = argv[0]
    else:
        args = cli.parse_args(argv)
    cmd = args.verb
    if cmd == "show":
        return show(args)
    root = ws.project(args.cwd)
    if root == Path(cast.ROOT) or root in Path(cast.ROOT).parents:
        raise Fail("请选择更具体的项目，工作范围不能包含调度器台账。", 1)
    if getattr(args, "task", None) is not None:
        args.task = ledger.label(args.task)
    if getattr(args, "part", None) is not None:
        args.part = ledger.label(args.part)
        if not args.task:
            raise Fail("--part 必须配合任务名。", 1)
    if cmd == "status":
        return status(args, root)
    if cmd == "gc":
        report = ledger.gc(root, args.apply, args.all_projects)
        label = "已清除" if args.apply else "可清除"
        lines = [f"{label} {len(report['receipts'])} 份过期结项回执，{len(report['worktrees'])} 个隔离目录。"]
        for key, kind in (("receipts", "回执"), ("worktrees", "隔离目录"), ("kept", "保留")):
            lines.extend(kind + " · " + item for item in report[key])
        return output(args, report, "\n".join(lines))
    with ws.lease(root):
        dispatch(args, root)
    # A typo or failed invocation must not trigger cleanup. Release the caller's
    # project lock before competing with other finished turns for maintenance.
    if cmd in TURN_COMMANDS and args.task:
        report = ledger.gc(root, True, all_projects=True, automatic=True)
        if any(report.values()):
            cast.say(f"自动回收 {len(report['worktrees'])} 个隔离目录，{len(report['receipts'])} 份回执。"
                     + (f"本轮跳过 {len(report['kept'])} 项，可用 gc --all-projects 核对。" if report["kept"] else ""))


def dispatch(args, root):
    cmd = args.verb
    project_lock = ledger.directory(root) / ".project.lock"
    if cmd == "run" and not args.task:
        return run(args, root, None, None)
    part = "main" if cmd == "run" and not args.part else ledger.select(root, args.task, args.part)
    file = ledger.location(root, args.task, part)
    exclusive = cmd in ("apply", "close") or getattr(args, "in_place", False)
    if not exclusive and cmd != "run":
        old = ledger.get_active(root, args.task, part)
        exclusive = old["write"] and "base" not in old
    with ledger.lock(project_lock, shared=not exclusive):
        with ledger.lock(file.with_suffix(".lock")):
            if cmd in TURN_COMMANDS:
                return run(args, root, args.task, part)
            rec = ledger.get_active(root, args.task, part)
            if cmd == "diff":
                path = ws.verify(root, rec)
                if not (path / ".git").exists():
                    raise Fail("普通文件夹请在 status 查看变更清单。", 1)
                sys.stdout.buffer.write(ws.patch(path))
            elif cmd == "apply":
                ws.apply(root, rec)
                ledger.save(root, rec)
                print("已合回本地目录，未提交。可立即 close，满 24 小时后成功派发或续接具名任务时会尝试回收。")
            elif cmd == "close":
                ledger.close(root, rec, args.forget)
                print("本地已结项，已移除会话关联和摘要。原生对话由各工具管理。")
        if cmd == "close" and args.forget:
            file.with_suffix(".lock").unlink(missing_ok=True)


if __name__ == "__main__":
    # A shell's GIT_DIR / GIT_INDEX_FILE must not redirect inspection to a different repo.
    for key in list(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        main(sys.argv[1:])
    except Fail as e:
        cast.say(str(e))
        sys.exit(e.code)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as e:
        cast.say("未能完成操作，请检查参数、目录或本地配置。" + str(e)[:200])
        sys.exit(2)
    except KeyboardInterrupt:
        cast.say("已中断，已有文件改动请先核对。")
        sys.exit(130)
