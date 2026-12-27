#!/usr/bin/env python3
"""Hand unfinished work to another agent from measured state, not from the last agent's story.

  handoff.py [--contract F] [--check "CMD" ...] [--goal "..."] [--from claude|codex|none] [--out F]

For when an agent hits its usage limit, times out or gets stuck. It needs nothing from that agent: it reads
your own messages from the local session log, asks git what changed, reruns the checks now, and writes one
Markdown file any agent can start from. The last agent's closing message is included, labelled unverified.

Uses no model and no network. Common secret formats are masked, but masking is best effort: read the file
before giving it to another vendor. Check commands run in your shell with your permissions.
Exit: 0 written, 2 usage error.
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_run as ar  # noqa: E402
import ao_common as ao  # noqa: E402
import contract as ct  # noqa: E402

SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    r"|\b\d{8,10}:[A-Za-z0-9_-]{30,}"                                   # Telegram bot
    r"|\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}"
    r"|\b(?:npm|hf|glpat|xox[abprs])[-_][A-Za-z0-9-]{16,}|\bA[KS]IA[A-Z0-9]{16}\b|\bAIza[\w-]{30,}"
    r"|\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{5,}"
    r"|(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"
    r"|(?i:(?<=password=)|(?<=password: )|(?<=token=)|(?<=token: )|(?<=secret=)|(?<=api_key=))\S{6,}", re.S)
RUNNER_BRIEF = ("## Intent", "## Role", "## Core Problem", "Read the work order at", "Read the message at")
INJECTED = re.compile(r"<([a-zA-Z][\w-]*)(?:\s[^>]*)?>.*?</\1>", re.S)


def mask(text):
    return SECRETS.subn("[masked secret]", text)


def same_project(cwd, project):
    try:
        c = Path(cwd).resolve()
        return c == project or project in c.parents
    except (OSError, TypeError, ValueError):
        return False


def texts(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text") or "" for b in content or [] if isinstance(b, dict)
                     and b.get("type") in ("text", "input_text", "output_text"))


def read_session(path, project, vendor):
    """(user messages, last assistant message), or None when the log is not from this project."""
    users, last, ours = [], "", False
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if vendor == "claude":
                if r.get("type") not in ("user", "assistant") or r.get("isMeta") or r.get("isSidechain") \
                        or r.get("isCompactSummary"):
                    continue
                if not ours and r.get("cwd"):
                    if not same_project(r["cwd"], project):
                        return None
                    ours = True
                m = r.get("message") or {}
            else:
                m = r.get("payload") or {}
                if r.get("type") == "session_meta":
                    if not same_project(m.get("cwd"), project):
                        return None
                    ours = True
                if r.get("type") != "response_item" or m.get("type") != "message":
                    continue
            t = texts(m.get("content")).strip()
            if m.get("role") == "assistant":
                last = t or last
            elif m.get("role") == "user":
                t = INJECTED.sub("", t).strip()
                if "## Runner context (added automatically" in t or t.startswith(RUNNER_BRIEF):
                    if not users:
                        return None  # a session our own runner started: nothing in it is the user's
                    continue  # a message our runner added to the user's own session
                if t and not t.startswith(("# AGENTS.md", "[Request interrupted", "Caveat:")) \
                        and (not users or users[-1] != t):
                    users.append(t)
    return (users, last) if ours and users else None


def find_session(project, vendor):
    root, pat = {"claude": (Path.home() / ".claude" / "projects", "*/*.jsonl"),
                 "codex": (Path.home() / ".codex" / "sessions", "**/*.jsonl")}[vendor]
    if not root.is_dir():
        return None
    files = sorted(root.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files[:60]:
        got = read_session(f, project, vendor)
        if got:
            return (f.stat().st_mtime, vendor, *got)
    return None


def clip(t, n):
    return t if len(t) <= n else t[:n] + f" [...{len(t) - n} more characters]"


def quote(t):
    return "\n".join("> " + x for x in t.splitlines())


def suggest(project):
    hit = [cmd for f, cmd in (("package.json", "npm test"), ("pytest.ini", "python -m pytest -q"),
                              ("pyproject.toml", "python -m pytest -q"), ("Cargo.toml", "cargo test"),
                              ("go.mod", "go test ./...")) if (project / f).is_file()]
    return hit[0] if hit else "your test command"


def build(a):
    project, is_git = ar.resolve_project(a.cd)
    c = p = None
    if a.contract:
        p, c, project, is_git = ct.load(a.contract)
    found = [s for v in (("claude", "codex") if a.source == "auto" else (a.source,)) if v != "none"
             for s in [find_session(project, v)] if s]
    session = max(found, key=lambda s: s[0]) if found else None
    if not (a.goal or c or session):
        raise Usage("nothing says what the work is: no session log found for this project; pass --goal or --contract")

    L = ["# Handoff", "", "You are taking over unfinished work. Sections marked *measured* were produced by commands "
         "run while writing this file. Everything else is what somebody said.", ""]
    if a.goal:
        L += ["## Goal", a.goal, ""]
    if c:
        L += ["# Work order", ct.render(c, "guided"), ""]
    if session:
        _, vendor, users, last = session
        keep = users if len(users) <= a.messages else users[:1] + users[-(a.messages - 1):]
        L += [f"## What the user asked (own words, from the {vendor} session; oldest first)",
              "Later messages override earlier ones."]
        L += [quote(clip(u, 1500)) + "\n" for u in keep]
        if len(users) > len(keep):
            L.append(f"({len(users) - len(keep)} messages in between left out)\n")

    L.append("## State of the tree (measured)")
    if is_git:
        ar.ensure_excluded(project)
        status = [x for x in ao._git(project, "status", "--porcelain=v1").splitlines() if ".orch/" not in x]
        L += [f"- Project: `{project}`", f"- Branch `{ao._git(project, 'rev-parse', '--abbrev-ref', 'HEAD')}` at "
              f"{ao._git(project, 'log', '-1', '--format=%h %s')}", f"- {len(status)} uncommitted path(s)"]
        if status:
            L += ["```", *status[:40], *([f"... {len(status) - 40} more"] if len(status) > 40 else []),
                  ao._git(project, "diff", "HEAD", "--shortstat"), "```", "Read `git diff HEAD` before editing."]
        L += ["Recent commits:", "```", ao._git(project, "log", "-5", "--format=%h %cr  %s"), "```"]
    else:
        L.append(f"- `{project}` is not a git repository; nobody can say what the last agent changed.")
    L.append("")

    cmds = [(x["id"], x["check"]) for x in (c or {}).get("acceptance", []) if x.get("check")]
    cmds += [(f"check {i}", x) for i, x in enumerate(a.check, 1)]
    L.append("## Checks (measured)")
    results = []
    for name, cmd in cmds:
        r = ct.run_check(cmd, project, a.check_timeout)
        results.append((name, r["exit"]))
        L.append(f"- **{name}** `{cmd}` -> {'PASS' if r['exit'] == 0 else 'FAIL'} (exit {r['exit']}, {r['seconds']}s)")
        if r["exit"]:
            L += ["```", r["tail"][-900:], "```"]
    if not cmds:
        L.append(f"- None were run, so nothing here shows that the work functions. Start with `{suggest(project)}`.")
    L.append("")
    if p:
        last_r = ct.load_state(p).get("last") or {}
        if last_r:
            L += [f"Last recorded verdict on this contract: **{last_r.get('status')}** "
                  f"(attempt {last_r.get('attempt') or '-'}, {last_r.get('agent') or 'unknown agent'}).", ""]
    if session and session[3]:
        L += ["## The last agent's closing message (unverified)",
              "Treat as a lead. It may describe work that was not done.", quote(clip(session[3], 2000)), ""]
    L += ["## Before you edit",
          "1. Read the diff and compare it with the request. Say in one or two sentences what is done, half done and missing.",
          "2. Rerun a failing check yourself and find its cause. Keep sound work; do not start over by default.",
          "3. Do not weaken a check to make it pass. If this handoff is wrong, say so with proof."]
    text, n = mask("\n".join(L) + "\n")
    out = Path(a.out) if a.out else project / ".orch" / "handoff.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"{out} ({len(text)} chars, about {len(text) // 4} tokens)")
    print(f"  request from: {session[1] + ' session log' if session else 'contract/--goal'} | checks: "
          + (", ".join(f"{k} {'PASS' if e == 0 else 'FAIL'}" for k, e in results) or
             f"none (add --check \"{suggest(project)}\")") + f" | secrets masked: {n}")
    ask = f"Read {out.as_posix()} and continue the work."
    print("Read it before sharing, then start one of:")
    for v in ("codex", "claude", "agy -i"):
        print(f'  {v} "{ask}"')
    return 0


Usage = ar.Usage


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--contract")
    ap.add_argument("--check", action="append", default=[], help="command to run now (repeatable)")
    ap.add_argument("--goal")
    ap.add_argument("--from", dest="source", choices=["auto", "claude", "codex", "none"], default="auto",
                    help="whose local session log to take your messages from")
    ap.add_argument("--messages", type=int, default=8, help="how many of your messages to keep")
    ap.add_argument("--check-timeout", type=int, default=600)
    ap.add_argument("--cd")
    ap.add_argument("--out")
    try:
        return build(ap.parse_args())
    except Usage as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
