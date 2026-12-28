#!/usr/bin/env python3
"""Work contract: turn a request into something any agent can execute and a machine can accept.

  contract.py new "<request, verbatim>" [--out F] [--task-type T]   write a skeleton to fill in
  contract.py check F                                               is it clear enough to hand over?
  contract.py baseline F                                            run the checks BEFORE the work
  contract.py brief F [--for build|review] [--out B]                render the brief for any agent
  contract.py run F --agent codex|agy|claude [--tier T] [--retry]   baseline + worker + accept
  contract.py accept F [--run-dir D] [--approve ID="why"] ...       judge the work, write a receipt

Why a baseline: a check that already passed before the work proves nothing about the work. "change"
criteria must fail first and pass afterwards; "guard" criteria (existing tests) must pass both times.

Trust: check commands run in your shell with your permissions, so run only contracts you wrote or read.
State lives in AO_HOME, not in the project, so an ordinary worker edit cannot rewrite the baseline. This
detects accidents and shortcuts; it is not a sandbox against a hostile process running as you.

Exit: 0 accepted/ready, 1 not accepted/not ready, 2 usage error, 3 needs a human or manager decision.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_run as ar  # noqa: E402
import ao_common as ao  # noqa: E402

Usage = ar.Usage
MAX_ATTEMPTS = 3
TODO = "TODO"
VAGUE = re.compile(r"\b(works?( well)?|good|nice|fast|better|clean|properly|correctly|robust|optimi[sz]ed|"
                   r"user.friendly|tốt|nhanh|đẹp|ổn|tối ưu|hợp lý|mượt)\b", re.I)
INFRA = {"quota", "auth", "permission", "model_or_config", "process_error", "no_result", "timeout", "stalled", "stopped"}


# ---------- loading and state ----------
def load(path, project=None):
    p = Path(path).resolve()
    try:
        c = json.loads(p.read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise Usage(f"cannot read contract {path}: {e}")
    except ValueError as e:
        raise Usage(f"contract {path} is not valid JSON: {e}")
    if not isinstance(c, dict):
        raise Usage("a contract is a JSON object")
    for k in ("facts", "assumptions", "questions", "constraints", "out_of_scope", "start_from",
              "may_write", "protect", "acceptance"):
        v = c.setdefault(k, [])
        if not isinstance(v, list):
            raise Usage(f"`{k}` must be a list")
    for k in ("facts", "assumptions", "questions", "acceptance"):
        if not all(isinstance(x, dict) for x in c[k]):
            raise Usage(f"every item of `{k}` must be an object with a `text` field")
    project, is_git = ar.resolve_project(c.get("project") or project)
    return p, c, project, is_git


def state_path(p):
    d = ao.ao_home() / "contracts"
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha256(str(p).lower().encode()).hexdigest()[:20] + ".json")


def load_state(p):
    try:
        return json.loads(state_path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(p, s):
    state_path(p).write_text(json.dumps(s, indent=1, ensure_ascii=False), encoding="utf-8")


def digest(path):
    path = Path(path)
    if path.is_dir():
        h = hashlib.sha256()
        for f in sorted(x for x in path.rglob("*") if x.is_file() and "__pycache__" not in x.parts):
            h.update(str(f.relative_to(path)).encode() + b"\0" + hashlib.sha256(f.read_bytes()).digest())
        return h.hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "missing"


# ---------- requirement analysis ----------
def analyse(c, project):
    """Return (errors, questions, warnings, advice). Errors are for the author; questions for the user."""
    err, warn = [], []

    def blank(v):
        return not str(v or "").strip() or str(v).strip().startswith(TODO)

    for k, why in (("outcome", "what is true when this is finished"),
                   ("why", "the decision or person it serves")):
        if blank(c.get(k)):
            err.append(f"`{k}` is empty ({why})")
    for f in c["facts"]:
        src = str(f.get("source") or "")
        if blank(src):
            err.append(f"fact without a source: \"{str(f.get('text'))[:70]}\" (add one, or move it to `assumptions`)")
            continue
        m = re.match(r"^([\w./\\ -]+\.\w{1,8}):\d+", src)
        if m and not (project / m.group(1)).exists():
            err.append(f"fact cites a file that does not exist: {src}")
    risky = [a for a in c["assumptions"] if a.get("if_wrong") == "high"]
    for a in risky:
        if blank(a.get("verify")):
            err.append(f"high-impact assumption with no way to verify it: \"{str(a.get('text'))[:70]}\"")
    for s in c["start_from"]:
        if not (project / re.sub(r":\d+(-\d+)?$", "", str(s))).exists():
            err.append(f"`start_from` path does not exist: {s}")

    scopes = ar.norm_scopes(c["may_write"], project)
    for s in c["protect"]:
        if not (project / s).exists():
            err.append(f"`protect` path does not exist: {s}")
        elif ar.in_scope(str(s).replace("\\", "/").rstrip("/"), scopes):
            err.append(f"`{s}` is both writable and protected")

    acc = [a for a in c["acceptance"] if not blank(a.get("text"))]
    ids = [a.get("id") for a in acc]
    if not acc:
        err.append("no acceptance criteria: nobody can tell when the work is done")
    if len(set(ids)) != len(ids) or any(blank(i) for i in ids):
        err.append("every acceptance criterion needs a unique `id`")
    for a in acc:
        hows = [k for k in ("check", "evidence", "human") if not blank(a.get(k))]
        if len(hows) != 1:
            err.append(f"{a.get('id')}: needs exactly one of `check` (command), `evidence` (what proof to "
                       "return) or `human` (who decides)")
        if a.get("kind", "change") not in ("change", "guard"):
            err.append(f"{a.get('id')}: kind must be `change` or `guard`")
        if VAGUE.search(str(a.get("text"))) and not re.search(r"\d", str(a.get("text"))) and "check" not in hows:
            warn.append(f"{a.get('id')}: \"{str(a.get('text'))[:60]}\" is an opinion; name something observable")
        for tok in re.findall(r"[\w./\\-]+\.\w{1,6}", str(a.get("check") or "")):
            if (project / tok).is_file() and ar.in_scope(tok.replace("\\", "/"), scopes):
                warn.append(f"{a.get('id')}: the worker may edit `{tok}`, the file that judges it; `protect` it "
                            "or review its diff")
    if scopes and acc and not any(a.get("check") for a in acc):
        warn.append("the work writes files but no criterion is a command; acceptance rests on opinion")
    if scopes and any(a.get("check") for a in acc) and not any(a.get("kind") == "guard" for a in acc):
        warn.append("no `guard` criterion: nothing would show that existing behaviour broke")

    open_q = [q for q in c["questions"] if blank(q.get("answer"))]
    ask = [str(q.get("text")) for q in open_q if q.get("blocking")]
    for q in open_q:
        if not q.get("blocking") and blank(q.get("default")):
            err.append(f"non-blocking question needs a `default` you will use: \"{str(q.get('text'))[:70]}\"")

    risk = c.get("risk") or "med"
    if risk not in ("low", "med", "high"):
        err.append("`risk` must be low, med or high")
    if risky or not any(a.get("check") for a in acc):
        mode = "exploratory"
    elif risk == "low" and len(acc) <= 2 and len(scopes) <= 1:
        mode = "tight"
    else:
        mode = "guided"
    advice = {"brief_mode": mode, "do_it_yourself": mode == "tight",
              "independent_review": risk == "high" or c.get("reversible") is False}
    return err, ask, warn, advice


def skeleton(request, task_type="implement", may_write=()):
    return {
        "request": request,
        "outcome": f"{TODO}: what is true when this is finished",
        "why": f"{TODO}: the decision or person it serves",
        "task_type": task_type, "risk": "med", "reversible": True,
        "facts": [], "assumptions": [], "questions": [], "constraints": [], "out_of_scope": [],
        "start_from": [], "may_write": list(may_write), "protect": [],
        "acceptance": [{"id": "AC1", "kind": "change", "text": f"{TODO}: observable result", "check": ""}],
    }


def cmd_new(a):
    out = Path(a.out or f".orch/contracts/{time.strftime('%Y%m%d-%H%M%S')}.json")
    if out.exists():
        raise Usage(f"{out} exists; not overwriting it")
    c = skeleton(a.request, a.task_type)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(c, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{out}\nFill it in (field guide: references/contract.md), then: contract.py check {out}")
    return 0


def cmd_check(a):
    _, c, project, _ = load(a.contract)
    err, ask, warn, advice = analyse(c, project)
    verdict = "FIX" if err else "ASK" if ask else "READY"
    print(f"{verdict} | mode={advice['brief_mode']} | "
          f"{'cheaper to do yourself' if advice['do_it_yourself'] else 'worth delegating'}"
          f"{' | needs an independent reviewer' if advice['independent_review'] else ''}")
    for e in err:
        print(f"  fix:  {e}")
    for q in ask:
        print(f"  ask the user:  {q}")
    for w in warn:
        print(f"  warn: {w}")
    return 1 if err else 3 if ask else 0


# ---------- running checks ----------
def run_check(cmd, project, timeout):
    kw = {"start_new_session": True} if sys.platform != "win32" else {
        "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    t = time.time()
    proc = subprocess.Popen(cmd, shell=True, cwd=str(project), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    try:
        out, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        ar.kill_tree(proc)
        try:
            out, _ = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            out = b""
        out, code = (out or b"") + f"\n[killed after {timeout}s]".encode(), -1
    return {"exit": code, "seconds": round(time.time() - t, 1),
            "tail": (out or b"").decode("utf-8", "replace").strip()[-1200:]}


def require_ready(c, project):
    err, ask, _, _ = analyse(c, project)
    if err or ask:
        raise Usage("contract is not ready; run `contract.py check`: " + "; ".join((err + ask)[:4]))


def do_baseline(p, c, project, timeout):
    require_ready(c, project)
    problems, res = [], {}
    for a in c["acceptance"]:
        if not a.get("check"):
            continue
        r = res[a["id"]] = run_check(a["check"], project, timeout)
        kind = a.get("kind", "change")
        if kind == "change" and r["exit"] == 0:
            problems.append(f"{a['id']} already passes before any work: it cannot prove the change "
                            "(sharpen the check, or mark it `guard`)")
        if kind == "guard" and r["exit"] != 0:
            problems.append(f"{a['id']} (guard) is already failing, exit {r['exit']}: fix it first or drop it; "
                            f"a worker must not be blamed for it. Output: {r['tail'][-200:]}")
    if not problems:
        save_state(p, {"contract": digest(p), "t": ao.now(), "baseline": res, "attempts": [],
                       "protect": {s: digest(project / s) for s in c["protect"]}})
    return problems


def cmd_baseline(a):
    p, c, project, _ = load(a.contract)
    problems = do_baseline(p, c, project, a.check_timeout)
    for x in problems:
        print("  fix:  " + x)
    print("BASELINE REJECTED" if problems else "BASELINE OK: change checks fail, guards pass, as they should")
    return 1 if problems else 0


# ---------- briefs ----------
def render(c, mode, retry=""):
    def sec(title, items):
        items = [i for i in items if i]
        return [f"\n## {title}"] + [f"- {i}" for i in items] if items else []

    def crit(a):
        how = (f"check: `{a['check']}`" if a.get("check") else
               f"proof to return: {a['evidence']}" if a.get("evidence") else f"decided by: {a['human']}")
        return f"**{a['id']}** ({a.get('kind', 'change')}) {a['text']} — {how}"

    L = ["## Intent", str(c["outcome"]), f"Why it matters: {c['why']}"]
    if c.get("request"):
        L.append(f"User's own words: \"{c['request']}\"")
    L += sec("Definition of Done", [crit(a) for a in c["acceptance"]])
    L += sec("Context: verified", [f"{f['text']} (`{f['source']}`)" for f in c["facts"]])
    L += sec("Context: believed, verify before relying on it",
             [f"{x['text']}" + (f" — verify: {x['verify']}" if x.get("verify") else "") for x in c["assumptions"]])
    L += sec("Decisions already made", [f"{q['text']} -> {q.get('answer') or q.get('default')}"
                                        for q in c["questions"]])
    L += sec("Constraints", c["constraints"])
    L += sec("Scope", ["May write: " + (", ".join(f"`{x}`" for x in c["may_write"]) or "nothing (read-only)"),
                       "Start from: " + ", ".join(f"`{x}`" for x in c["start_from"]) if c["start_from"] else "",
                       "Never edit: " + ", ".join(f"`{x}`" for x in c["protect"]) if c["protect"] else "",
                       "Out of scope: " + "; ".join(c["out_of_scope"]) if c["out_of_scope"] else ""])
    L += ["\n## Working rules"]
    if mode == "exploratory":
        L.append("- The path is yours: follow the evidence, including outside the starting files (read-only).")
    else:
        L.append("- How you do it is your call. Smallest change that meets the Definition of Done.")
    L += ["- If this brief is wrong, say so with proof in `assumptions_challenged`; do not work around it.",
          "- Your manager reruns every check. Do not weaken, skip or special-case a check to pass it.",
          "- Return the result envelope; start one `evidence` item with each criterion id (e.g. `AC1: ...`)."]
    return "\n".join(L) + (("\n\n" + retry) if retry else "") + "\n"


def render_review(c, project, folder):
    """A reviewer gets the artifact and the criteria, never the builder's reasoning."""
    scopes = ["--", *c["may_write"]] if c["may_write"] else []
    diff = ao._git(project, "diff", "HEAD", *scopes)
    new = ao._git(project, "ls-files", "--others", "--exclude-standard", *scopes).splitlines()
    dp = folder / "review-diff.patch"
    dp.write_text(diff + "\n", encoding="utf-8")
    L = ["## Intent", "Decide whether this change is safe to accept. Try to prove that it is not.",
         f"The change was meant to achieve: {c['outcome']}", "", "## Definition of Done",
         "A verdict per criterion, each with proof you produced yourself:"]
    L += [f"- **{a['id']}** {a['text']}" + (f" (`{a['check']}`)" if a.get("check") else "") for a in c["acceptance"]]
    L += ["- At least one input or state that the listed checks do not cover, tried or traced.",
          "- Any place where a check was satisfied without the intent being met.", "", "## Artifacts",
          f"- Diff: `{dp}`"] + [f"- New file: `{n}`" for n in new[:40]]
    L += ["", "## Scope", "- May write: nothing (read-only).",
          "- Report defects with `file:line` and a concrete failing case. Skip style. No defects is a valid answer."]
    return "\n".join(L) + "\n"


def retry_section(last):
    fails = [r for r in last.get("criteria", []) if r["status"] == "fail"]
    L = ["## Previous attempt did not pass",
         f"By {last.get('agent') or 'another agent'}; its edits may still be in the tree. What the checks showed:"]
    for r in fails:
        L.append(f"- **{r['id']}** exit {r.get('exit')}:\n```\n{(r.get('tail') or '')[-900:]}\n```")
    L += [f"- {x}" for x in last.get("blockers", [])]
    L.append("Find the cause before editing. If the approach itself is wrong, say so and change it.")
    return "\n".join(L)


def cmd_brief(a):
    p, c, project, _ = load(a.contract)
    require_ready(c, project)
    if a.role == "review":
        text = render_review(c, project, p.parent)
    else:
        text = render(c, analyse(c, project)[3]["brief_mode"])
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(a.out)
    else:
        print(text)
    return 0


# ---------- acceptance ----------
def judge(p, c, project, meta, approvals, timeout):
    st = load_state(p)
    if not st.get("baseline") and any(a.get("check") for a in c["acceptance"]):
        raise Usage("no baseline: run `contract.py baseline` before the work starts, otherwise a pass proves nothing")
    rows, blockers, pending = [], [], []
    if st and st.get("contract") != digest(p):
        blockers.append("the contract changed after the baseline; re-run `baseline` if that was deliberate")
    for s, h in (st.get("protect") or {}).items():
        if digest(project / s) != h:
            blockers.append(f"protected path changed: {s}")
    if meta and meta.get("violations"):
        blockers.append(f"files changed outside the write scope: {meta['violations'][:10]}")

    evidence = []
    if meta and meta.get("run_dir"):
        try:
            res = json.loads((Path(meta["run_dir"]) / "result.json").read_text(encoding="utf-8"))
            evidence = [str(e) for e in res.get("evidence") or []]
            if res.get("status") != "done":
                pending.append(f"worker reported status `{res.get('status')}`: {str(res.get('next_action'))[:200]}")
            for x in res.get("assumptions_challenged") or []:
                pending.append(f"worker challenged a premise: {str(x)[:200]}")
        except (OSError, ValueError):
            pass
    if meta and meta.get("rescued_from"):
        pending.append(f"the worker was cut off ({meta['rescued_from']}) and handed in partial work")
    if meta and not meta.get("ok"):
        pending.append(f"worker run failed ({meta.get('failure')})")

    # Run nothing from a contract that was swapped after the baseline.
    for a in c["acceptance"] if not any("contract changed" in b for b in blockers) else []:
        row = {"id": a["id"], "text": a["text"], "kind": a.get("kind", "change")}
        if a.get("check"):
            r = run_check(a["check"], project, timeout)
            row.update(how="check", command=a["check"], status="pass" if r["exit"] == 0 else "fail", **r)
        elif a["id"] in approvals:
            row.update(how="approved", status="pass", note=approvals[a["id"]])
        else:
            got = next((e for e in evidence if re.match(rf"\W*{re.escape(a['id'])}\b", e)), None)
            row.update(how="evidence" if a.get("evidence") else "human", status="pending", note=got or "no proof returned")
            pending.append(f"{a['id']} needs your judgement: {a['text']} | returned: {(got or 'nothing')[:200]}")
        rows.append(row)

    failed = [r["id"] for r in rows if r["status"] == "fail"]
    crashed = bool(meta) and meta.get("failure") in INFRA
    if blockers:
        status = "rejected"
    elif crashed and (failed or not any(r["status"] == "pass" for r in rows)):
        status = "worker_failed"   # nothing here says the work itself is bad
    elif failed:
        status = "revise"
    else:
        status = "needs_decision" if pending else "accepted"
    return {"status": status, "criteria": rows, "blockers": blockers, "pending": pending, "failed": failed,
            "scope_checked": bool(meta and meta.get("scope_ok") is not None)}


def finish(p, c, project, meta, approvals, timeout):
    """Judge, write the receipt, record the verdict in the ledger, print a short summary."""
    r = judge(p, c, project, meta, approvals, timeout)
    meta = meta or {}
    st = load_state(p)
    attempts = st.setdefault("attempts", [])
    run_dir = meta.get("run_dir")
    if run_dir and run_dir not in attempts:
        attempts.append(run_dir)
    r = {"t": ao.now(), "contract": str(p), "contract_sha256": digest(p), "outcome": c.get("outcome"),
         "commit": ao._git(project, "rev-parse", "HEAD") or None, "attempt": len(attempts) or None,
         **{k: meta.get(k) for k in ("agent", "model", "tokens_used", "cost_usd", "duration_s", "changed",
                                     "session_id", "run_dir", "failure")}, **r}
    st["last"] = r
    save_state(p, st)
    rp = p.with_suffix(".receipt.json")
    rp.write_text(json.dumps(r, indent=2, ensure_ascii=False), encoding="utf-8")

    verdict = {"accepted": "accept", "revise": "revise", "rejected": "rollback"}.get(r["status"])
    if any("contract changed" in b for b in r["blockers"]):
        verdict = None  # says nothing about the worker
    if verdict and run_dir:
        ao.ledger_append({"type": "verdict", "verdict": verdict, "agent": meta.get("agent"),
                          "model": meta.get("model"), "tier": meta.get("tier"), "task_type": meta.get("task_type"),
                          "project": meta.get("project"), "run_dir": run_dir,
                          "note": f"contract: {len(r['criteria']) - len(r['failed'])}/{len(r['criteria'])} criteria"})

    print(f"{r['status'].upper()} | attempt {r['attempt'] or '-'} | {meta.get('agent') or 'no runner record'} | "
          f"tokens {meta.get('tokens_used') or '-'} | receipt {rp}")
    for x in r["criteria"]:
        print(f"  [{x['status']}] {x['id']} {x['text'][:90]}")
        if x["status"] == "fail":
            print("         " + x["tail"][-300:].replace("\n", "\n         "))
    for x in r["blockers"]:
        print("  BLOCKER: " + x)
    for x in r["pending"]:
        print("  DECIDE:  " + x)
    if not r["scope_checked"]:
        print("  note: write scope was not checked (no runner record for this work); read the diff yourself")
    if r["status"] == "revise":
        print("  next: " + (f"contract.py run {p} --retry --agent <same: resumes | other: hands over>"
                            if len(attempts) < MAX_ATTEMPTS else
                            f"{MAX_ATTEMPTS} attempts used: take over, or rethink the contract"))
    if r["status"] == "needs_decision":
        print('  next: contract.py accept ... --approve ID="what you checked", or answer the points above')
    return {"accepted": 0, "needs_decision": 3}.get(r["status"], 1)


def parse_approvals(items):
    out = {}
    for i in items or []:
        k, _, v = i.partition("=")
        if not v.strip():
            raise Usage(f'--approve needs a reason: --approve {k}="what you checked"')
        out[k.strip()] = v.strip()
    return out


def cmd_accept(a):
    p, c, project, _ = load(a.contract)
    require_ready(c, project)
    meta = None
    target = a.run_dir or (load_state(p).get("last") or {}).get("run_dir")
    if target:
        mp = ar.find_meta(target)
        if not mp:
            raise Usage(f"no meta.json under {target}")
        meta = json.loads(mp.read_text(encoding="utf-8"))
        if Path(meta.get("project") or project).resolve() != Path(project).resolve():
            raise Usage(f"run {target} belongs to another project")
    ok = parse_approvals(a.approve)
    unknown = set(ok) - {x["id"] for x in c["acceptance"] if not x.get("check")}
    if unknown:
        raise Usage(f"--approve only settles evidence/human criteria, not {sorted(unknown)}; a failing check stays failing")
    r = finish(p, c, project, meta, ok, a.check_timeout)
    if r == 3 and a.resolve_pending:
        st = load_state(p)
        if not any(x["status"] == "pending" for x in st["last"]["criteria"]):
            st["last"].update(status="accepted", resolved_by_manager=a.resolve_pending)
            save_state(p, st)
            p.with_suffix(".receipt.json").write_text(json.dumps(st["last"], indent=2, ensure_ascii=False),
                                                      encoding="utf-8")
            if meta:
                ao.ledger_append({"type": "verdict", "verdict": "accept", "note": a.resolve_pending,
                                  **{k: meta.get(k) for k in ("agent", "model", "tier", "task_type", "project",
                                                              "run_dir")}})
            print(f"ACCEPTED by manager decision: {a.resolve_pending}")
            return 0
        print("  --resolve-pending does not settle criteria; use --approve for those")
    return r


def work_order(p, c, project, agent, retry, timeout):
    """Write the brief for the next attempt; returns (brief path, session to resume). (None, None): baseline rejected."""
    require_ready(c, project)
    mode = analyse(c, project)[3]["brief_mode"]
    st = load_state(p)
    last = st.get("last") or {}
    resume = None
    if retry:
        if last.get("status") not in ("revise", "worker_failed"):
            raise Usage(f"nothing to retry (last status: {last.get('status')})")
        if len(st.get("attempts") or []) >= MAX_ATTEMPTS:
            raise Usage(f"{MAX_ATTEMPTS} attempts used; take over or rethink the contract")
        delta = retry_section(last)
        if last.get("session_id") and last.get("agent") == agent and (
                last["status"] == "revise" or last.get("failure") in ("timeout", "stalled", "stopped")):
            resume = last["session_id"]
            text = "## Intent\nFinish the same work order; scope and Definition of Done are unchanged.\n\n" + delta + "\n"
        else:
            text = render(c, mode, delta)
    else:
        problems = do_baseline(p, c, project, timeout)
        if problems:
            for x in problems:
                print("  fix:  " + x)
            print("BASELINE REJECTED: no tokens spent")
            return None, None
        text = render(c, mode)
    bp = p.with_suffix(".brief.md")
    bp.write_text(text, encoding="utf-8")
    return bp, resume


def last_model(p):
    """The model of the last attempt, so a resumed session does not silently change model."""
    m = (load_state(p).get("last") or {}).get("model")
    return None if m == "cli default" else m


def begin(path, project, agent, truth, timeout=600):
    """Prepare one package of a batch. Returns (contract tuple, brief, session, meta of an earlier accepted run).
    Running the same batch again keeps accepted work, retries what failed, and waits where a decision is open."""
    p, c, project, _ = load(path, project)
    require_ready(c, project)
    st = load_state(p)
    last = st.get("last") or {}
    same = st.get("contract") == digest(p) and st.get("truth") == truth
    status = last.get("status") if same else None
    if status == "accepted":
        mp = ar.find_meta(last["run_dir"]) if last.get("run_dir") else None
        intact = all(digest(project / s) == h for s, h in (st.get("protect") or {}).items())
        if mp and intact and all(run_check(a["check"], project, timeout)["exit"] == 0
                                 for a in c["acceptance"] if a.get("check")):
            return (p, c, project), None, None, json.loads(mp.read_text(encoding="utf-8"))
    if status in ("needs_decision", "rejected"):
        raise Usage(f"last attempt is `{status}`; settle it first (contract.py accept {p}), or run "
                    f"contract.py baseline {p} to start over")
    bp, resume = work_order(p, c, project, agent, status in ("revise", "worker_failed"), timeout)
    if not bp:
        raise Usage("its baseline was rejected, no tokens spent")
    st = load_state(p)
    st["truth"] = truth
    save_state(p, st)
    return (p, c, project), bp, resume, None


def cmd_run(a):
    ar.guard_depth(False)
    p, c, project, _ = load(a.contract)
    bp, resume = work_order(p, c, project, a.agent, a.retry, a.check_timeout)
    if not bp:
        return 1
    write = bool(c["may_write"])
    ns = argparse.Namespace(**{**ar.RUN_DEFAULTS, "may_write": [], "add_dir": [], "context_file": [], "skill": [],
                               "allow_tool": []})
    ns.agent, ns.brief, ns.name, ns.timeout, ns.stall = a.agent, str(bp), p.stem, a.timeout, a.stall
    ns.task_type, ns.risk = c.get("task_type") or "implement", c.get("risk")
    if resume:
        ns.resume, ns.model = resume, a.model or last_model(p)
    else:
        ns.mode, ns.cd = ("write" if write else "read"), str(project)
        ns.may_write = list(c["may_write"])
        ns.model, ns.tier, ns.skill = a.model, a.tier, a.skill or []
    meta, _, _ = ar.run_one(ns)
    return finish(p, c, project, meta, {}, a.check_timeout)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("new")
    s.add_argument("request")
    s.add_argument("--out")
    s.add_argument("--task-type", default="implement")
    s.set_defaults(fn=cmd_new)
    for name, fn in (("check", cmd_check), ("baseline", cmd_baseline), ("brief", cmd_brief),
                     ("run", cmd_run), ("accept", cmd_accept)):
        s = sub.add_parser(name)
        s.add_argument("contract")
        s.add_argument("--check-timeout", type=int, default=600, help="seconds per check command")
        s.set_defaults(fn=fn)
        if name == "brief":
            s.add_argument("--for", dest="role", choices=["build", "review"], default="build")
            s.add_argument("--out")
        if name == "run":
            s.add_argument("--agent", required=True, choices=list(ar.ADAPTERS))
            s.add_argument("--model")
            s.add_argument("--tier")
            s.add_argument("--skill", action="append", default=[])
            s.add_argument("--timeout", type=int, default=900)
            s.add_argument("--stall", type=int, default=600)
            s.add_argument("--retry", action="store_true",
                           help="same agent: resume with only the failures; other agent: full handover")
        if name == "accept":
            s.add_argument("--run-dir")
            s.add_argument("--approve", action="append", metavar='ID="why"')
            s.add_argument("--resolve-pending", metavar="WHY",
                           help="accept although the worker challenged a premise or its run ended badly")
    a = ap.parse_args()
    try:
        return a.fn(a)
    except Usage as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
