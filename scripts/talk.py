#!/usr/bin/env python3
"""Talk to another agent and keep the conversation going, instead of briefing it from zero every time.

  talk.py ask --to codex|agy|claude "message" [--thread NAME] [--angle "..."] [--file F ...] [--with-chat N]
  talk.py panel "question" --ask "codex: angle or sub-question" --ask "agy: ..." [--file F ...] [--with-chat N]
  talk.py list

The first message of a thread carries the full setup. Later ones resume the same session and send only what is new:
your message, plus which shared files changed since the last turn. Threads are per project, agent and name.
  --context T     what the other agent cannot know: situation, facts with file:line, what was tried, limits (or @file).
                  Required when a thread starts, because the new session has seen none of your conversation.
  --new           start the thread over, carrying the last answer across
  --attach ID     continue a session you started yourself in that CLI
  --with-chat N   include your last N messages to your current agent (from its local log, secrets masked)

Read-only by design: use contract.py for work that changes files. Each call spends the other agent's quota.
Exit: 0 answered, 1 at least one agent failed, 2 usage error.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_run as ar  # noqa: E402
import ao_common as ao  # noqa: E402
import handoff as ho  # noqa: E402

Usage = ar.Usage
SHOW = 6000
MIN_CONTEXT = 80  # characters; below this it is a label, not a briefing
LONG_TURNS, HEAVY_TOKENS = 10, 50_000  # tokens: per follow-up


def store(project):
    d = ao.ao_home() / "threads"
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha256(str(project).lower().encode()).hexdigest()[:20] + ".json")


def load(project):
    for _ in range(40):
        try:
            return json.loads(store(project).read_text(encoding="utf-8"))
        except PermissionError:   # Windows: another process is replacing it this instant
            time.sleep(0.05)
        except (OSError, ValueError):
            break
    return {}


def save(project, key, rec):
    """Two agents may finish at the same moment; the lock keeps one from erasing the other's session."""
    p = store(project)
    lock, end = p.with_suffix(".lock"), time.time() + 10
    while True:
        try:
            lock.mkdir()
            break
        except OSError:
            if time.time() > end:   # left behind by a killed process
                break
            time.sleep(0.05)
    try:
        d = load(project)
        d[key] = rec
        tmp = p.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
        for n in range(40):
            try:
                os.replace(tmp, p)
                break
            except PermissionError:
                if n == 39:
                    raise
                time.sleep(0.05)
    finally:
        try:
            lock.rmdir()
        except OSError:
            pass


def file_digests(files, project):
    out = {}
    for f in files:
        p = Path(f) if Path(f).is_absolute() else project / f
        if not p.is_file():
            raise Usage(f"--file {f} does not exist")
        out[str(p.resolve())] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def user_words(project, n):
    me = ao.detect_manager()
    if me not in (None, "claude", "codex"):
        raise Usage(f"--with-chat cannot read {me}'s conversation log; quote the user with --user-said instead")
    found = [s for v in ((me,) if me else ("claude", "codex")) for s in [ho.find_session(project, v)] if s]
    if not found:
        raise Usage("--with-chat: no local session log found for this project; paste the request into the message")
    when, vendor, users, _ = max(found, key=lambda s: s[0])
    keep = users if len(users) <= n else (users[:1] + users[len(users) - n + 1:] if n > 1 else users[-1:])
    head = f"(from the {vendor} session last active {time.strftime('%Y-%m-%d %H:%M', time.localtime(when))}"
    head += f"; {len(users) - len(keep)} messages left out)" if len(users) > len(keep) else ")"
    return head + "\n\n" + "\n\n".join(ho.quote(ho.clip(u, 1500)) for u in keep)


def cited_files(text, project):
    """(existing, missing) project paths named in the context, so a later turn can say when they changed."""
    ok, gone = [], []
    for t in dict.fromkeys(re.findall(r"(?<![\w/:.])[\w.-]+(?:[/\\][\w.-]+)+\.\w{1,6}\b", text)):
        (ok if (project / t).is_file() else gone).append(t)
    return ok, gone


def first_message(msg, context, angle, words, files, carry, minutes, panel):
    L = ["## Intent", "Another agent is working with a user and wants your independent view. This starts a conversation: "
         "follow-ups arrive in this session, so keep what you learn in mind."]
    if words:
        L += ["\n## What the user said (own words, oldest first)", words]
    else:
        L.append("The user's own words are not attached; the situation below is the asking agent's summary.")
    L += ["\n## Situation (from the agent asking you; items without a source are its belief)", context]
    L += ["\n## Question", msg]
    if angle:
        L += ["\n## Your angle", angle, ("Others cover the rest. " if panel else "")
              + "Speak up anyway if the real problem is elsewhere."]
    if files:
        L += ["\n## Files to read"] + [f"- `{f}`" for f in files]
    if carry:
        L += ["\n## Your last answer in the previous conversation (may be outdated)",
              f"You were asked: {ho.clip(carry[0], 300)}", ho.quote(ho.clip(carry[1], 2500))]
    L += ["\n## How to answer", "- Read-only: do not change files. Read what the question needs, not the whole project.",
          "- Answer first, then the reasons. Plain text, about 300 words unless the question needs more.",
          "- Separate what you checked (`file:line`, command and output) from what you infer.",
          "- If something you need is missing, look for it in the project first. If it is not there, still give your best "
          "answer, then end with one line per gap: `MISSING: what you need and how it would change the answer`.",
          "- Disagree when you have grounds, including with how the question is framed.",
          f"- You are cut off after {minutes} minutes and an unfinished answer is lost; give a partial one before that."]
    return "\n".join(L) + "\n"


def next_message(msg, context, angle, words, changed, added, moved):
    L = [msg]
    if moved:
        L.append(f"\nThe repository moved since your last turn: {moved}")
    if context:
        L.append(f"\nNew information since your last answer:\n{context}")
    if angle:
        L.append(f"\nLook at it from this angle: {angle}")
    if words:
        L += ["\nThe user since said:", words]
    if added:
        L.append("\nNew files to read: " + ", ".join(f"`{f}`" for f in added))
    if changed:
        L.append("\nChanged since you read them (read again): " + ", ".join(f"`{f}`" for f in changed))
    return "\n".join(L) + "\n"


def prepare(a, project, agent, msg, angle):
    """Everything that can fail cheaply happens here, before any agent is started."""
    key = f"{agent}:{a.thread}"
    old = load(project).get(key) or {}
    attach = getattr(a, "attach", None)
    if attach and old and not a.new:
        raise Usage(f"thread {key} exists; pick another --thread, or add --new to replace it")
    sid = attach or (None if a.new else old.get("sid"))
    given = file_digests(a.file, project)
    words = ho.quote(a.user_said) if a.user_said else user_words(project, a.with_chat) if a.with_chat else ""
    words = ho.mask(words)[0]
    known = {} if a.new else dict(old.get("files") or {})
    head = ao._git(project, "log", "-1", "--format=%h %s")
    cited, gone = cited_files(a.context + "\n" + msg, project)
    if gone:
        print(f"note: the message names files that do not exist here: {gone[:6]}", file=sys.stderr)
    cited = {f: h for f, h in file_digests(cited, project).items() if f not in given}
    if sid and not attach:
        now = {f: (hashlib.sha256(Path(f).read_bytes()).hexdigest() if Path(f).is_file() else "deleted") for f in known}
        text = next_message(msg, a.context, angle, words, [f for f in known if now[f] != known[f]],
                            [f for f in given if f not in known],
                            f"{old['head']} -> {head}" if head and old.get("head") and head != old["head"] else "")
        known = {**now, **cited, **given}
    else:
        if len(a.context.strip()) < MIN_CONTEXT:
            raise Usage(f"{key} is a new session: it has seen nothing of your conversation. Add --context (text or @file) "
                        "with the situation and goal, facts with file:line or output, what was tried and ruled out, and "
                        "limits or decisions already made. Add --with-chat N for the user's own words and --file for what "
                        "to read. Nothing was sent.")
        text = first_message(msg, a.context, angle, words, list(given), (old.get("asked", ""), old["last"]) if a.new and old.get("last") else None,
                             max(1, a.timeout // 60), a.cmd == "panel")
        known = {**cited, **given}
    folder = project / ".orch" / "talk"
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in f"{agent}-{a.thread}")
    bp = folder / f"{safe}.md"
    bp.write_text(text, encoding="utf-8")
    ns = argparse.Namespace(**{**ar.RUN_DEFAULTS, **{k: [] for k in ("may_write", "add_dir", "context_file", "skill",
                                                                     "allow_tool")}})
    ns.agent, ns.brief, ns.name, ns.timeout, ns.stall = agent, str(bp), f"talk-{safe}", a.timeout, a.stall
    ns.schema, ns.task_type, ns.no_lint = "none", "consult", True
    if sid:
        if (old.get("model") or "cli default") != "cli default" and not attach:
            ns.model = old["model"]
        ns.resume, ns.no_auto_context, ns.allow_unknown_resume = sid, True, bool(attach)
        if attach and not ao.load_session(agent, sid):
            # adopt the user's own session, read-only and tied to this project
            ao.save_session(agent, sid, {"mode": "read", "may_write": [], "project": str(project)})
        if a.skill or a.model or a.tier:
            raise Usage("--skill, --model and --tier are set when a thread starts; add --new or use another --thread")
    else:
        ns.mode, ns.cd, ns.model, ns.tier = "read", str(project), a.model, a.tier
        ns.skill = list(a.skill)
    return {"key": key, "agent": agent, "ns": ns, "files": known, "asked": msg, "head": head, "chars": len(text),
            "turns": 0 if (a.new or attach) else old.get("turns", 0)}


def go(job):
    try:
        meta, text, _ = ar.run_one(job["ns"])
        return job, meta, text, None
    except Usage as e:
        return job, None, "", str(e)


def finish(project, job, meta, text, err):
    name = job["key"]
    if err or not meta["ok"]:
        why = err or meta["failure"]
        print(f"\n=== {name} | FAILED: {why}")
        if meta:
            print(f"    log: {Path(meta['run_dir']) / 'run.log'}")
        if meta and meta["failure"] == "quota":
            print("    out of quota: ask another agent; the thread is kept for when it resets")
        elif meta and meta["failure"] == "permission":
            print("    it tried something a read-only thread may not do, and the turn ended without an answer; the thread "
                  "is kept.\n    Ask again without that step, or use contract.py if files must change")
        elif job["ns"].resume:
            print("    the thread is unchanged. If the session is gone, repeat with --new")
        return 1
    turns = job["turns"] + 1
    tok = meta.get("tokens_used")
    save(project, name, {"sid": meta["session_id"], "turns": turns, "files": job["files"], "t": ao.now(),
                         "model": meta["model"], "asked": job["asked"], "head": job["head"], "last": ho.clip(text, 4000), "tokens": tok})
    print(f"\n=== {name} | turn {turns} | sent {job['chars']} chars | "
          f"{f'{tok:,}' if tok is not None else 'unknown'} tokens | {meta['duration_s']}s")
    print(text[:SHOW] + (f"\n[cut; full answer in {Path(meta['run_dir']) / 'result.txt'}]" if len(text) > SHOW else ""))
    if meta.get("rescued_from"):
        print(f"note: PARTIAL. It was cut off ({meta['rescued_from']}) and handed in what it had. Ask it to finish, or narrow the question")
    if meta.get("model_fallback_from"):
        print(f"note: {meta['model_fallback_from']} is refused for this account; used {meta['model']}")
    gaps = [x.strip(" *-`") for x in text.splitlines() if x.strip(" *-`").startswith("MISSING:")]
    if gaps:
        print(f"note: {job['agent']} lacked information. Answer in the same thread before relying on this: "
              f"talk.py ask --to {job['agent']} \"...\" --context \"...\"")
    if meta["violations"]:
        print(f"WARNING: files changed during a read-only turn: {meta['violations']}")
    if not meta["session_id"]:
        print("note: this agent returned no session id; the next message will start over")
    elif turns >= LONG_TURNS or (turns > 1 and (tok or 0) >= HEAVY_TOKENS):
        print("note: this follow-up was not cheap: the agent reprocessed the thread's history. For a new subject use --new")
    return 3 if meta["violations"] else 0


def cmd_ask(a, project):
    job = prepare(a, project, a.to, a.message, a.angle)
    return finish(project, *go(job))


def cmd_panel(a, project):
    jobs, seen = [], set()
    for spec in a.ask:
        agent, _, angle = spec.partition(":")
        agent = agent.strip()
        if agent not in ar.ADAPTERS or not angle.strip():
            raise Usage(f'--ask must look like "codex: what it should look at" (got {spec!r})')
        if agent in seen:
            raise Usage(f"{agent} is asked twice; one agent per panel seat, or use `ask` with another --thread")
        seen.add(agent)
        jobs.append(prepare(a, project, agent, a.message, angle.strip()))
    with ThreadPoolExecutor(len(jobs)) as ex:
        results = list(ex.map(go, jobs))
    worst = max(finish(project, *r) for r in results)
    print("\nNobody saw the others' answers. Compare them, test what can be tested, then reply to one of them with "
          "`talk.py ask`" + (f" --thread {a.thread}" if a.thread != "main" else "") + "; it continues the same session.")
    return worst


def cmd_list(project):
    d = load(project)
    for k, v in sorted(d.items(), key=lambda x: x[1]["t"], reverse=True):
        print(f"{k} | {v['turns']} turn(s) | {v['t'][:16]} | {v['model']} | session {v['sid']}")
    if not d:
        print("no threads in this project yet")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("ask", "panel"):
        s = sub.add_parser(name)
        s.add_argument("message", help="the message, or @file")
        s.add_argument("--context", default="", help="text or @file; required when a thread starts")
        s.add_argument("--thread", default="main")
        s.add_argument("--file", action="append", default=[])
        s.add_argument("--user-said", default="", help="the user's own words, or @file (works from any agent)")
        s.add_argument("--stall", type=int, default=600)
        s.add_argument("--with-chat", type=int, default=0, metavar="N")
        s.add_argument("--new", action="store_true")
        s.add_argument("--timeout", type=int, default=600)
        s.add_argument("--skill", action="append", default=[], help="installed skill to lend the agent (first turn)")
        s.add_argument("--tier")
        s.add_argument("--model")
        s.add_argument("--cd")
        if name == "ask":
            s.add_argument("--to", required=True, choices=list(ar.ADAPTERS))
            s.add_argument("--angle", default="")
            s.add_argument("--attach", metavar="ID")
        else:
            s.add_argument("--ask", action="append", required=True, metavar='"AGENT: ANGLE"')
    sub.add_parser("list").add_argument("--cd")
    a = ap.parse_args()
    try:
        project, is_git = ar.resolve_project(a.cd)
        if a.cmd == "list":
            return cmd_list(project)
        ar.guard_depth(False)
        if is_git:
            ar.ensure_excluded(project)
        for k in ("message", "context", "user_said"):
            if getattr(a, k).startswith("@"):
                try:
                    setattr(a, k, Path(getattr(a, k)[1:]).read_text(encoding="utf-8-sig"))
                except OSError as e:
                    raise Usage(f"cannot read {k} file: {e}")
        return cmd_ask(a, project) if a.cmd == "ask" else cmd_panel(a, project)
    except Usage as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
