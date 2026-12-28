#!/usr/bin/env python3
"""Keep an eye on delegated work. Works from any agent that can run a shell command.

  supervise.py start talk.py ask --to codex "..." --context @c.md     run any skill script in the background -> job id
  supervise.py watch JOB [--for 540]     sleep until it ends or goes quiet, at most N seconds
  supervise.py stop JOB [--salvage]      stop it; --salvage first asks the worker to hand in what it has
  supervise.py list

One `watch` normally covers the whole job: it costs you one turn however long it waits, so do not call it in short steps.
Nothing is written on a timer: a job holds an OS lock while it lives, and its status file changes at most once a minute.
watch exits: 0 finished well, 1 finished badly or lost, 3 quiet for too long: decide, 4 still working.

Even with nobody watching, a run that shows no sign of life is stopped (agent_run.py --stall, default 600 s) and asked
once for what it has, so a hang costs minutes and not the whole time limit.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ao_common as ao  # noqa: E402

HERE = Path(__file__).resolve().parent
SCRIPTS = {"talk.py", "contract.py", "agent_run.py"}
QUIET = int(os.environ.get("AO_QUIET") or 120)  # seconds without a sign of life before the manager is told
START_GRACE = 30  # seconds a new background process may take to appear
BEAT = 5          # seconds between looks at the worker; these only read file sizes and times
SAVE = 60         # least seconds between two writes of the status file
SHOW = 6000


def read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(p, d):
    p = Path(p)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        for _ in range(5):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:   # Windows: somebody is reading it this instant
                time.sleep(0.05)
        tmp.unlink()
    except OSError:
        pass


def _lock(f):
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def hold(path):
    """Lock a file for as long as this process lives. The system releases it however the process ends."""
    f = open(path, "a+b")
    for _ in range(50):
        try:
            _lock(f)
            break
        except OSError:
            time.sleep(0.05)
    return f


def is_held(path):
    try:
        with open(path, "r+b") as f:
            _lock(f)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def process_tree(pid):
    """{pid: CPU seconds} of a process and its descendants; None when it cannot be read."""
    try:
        if os.name == "nt":
            cmd = ["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | ForEach-Object { "
                   "\"$($_.ProcessId) $($_.ParentProcessId) $(($_.KernelModeTime + $_.UserModeTime) / 1e7)\" }"]
        else:
            cmd = ["ps", "-eo", "pid=,ppid=,time="]
        out = subprocess.run(cmd, capture_output=True, timeout=20, stdin=subprocess.DEVNULL).stdout.decode("utf-8", "replace")
        rows = {}
        for line in out.splitlines():
            a = line.split()
            if len(a) != 3:
                continue
            if ":" in a[2]:
                days, _, clock = a[2].rpartition("-")
                sec = 0.0
                for part in clock.split(":"):
                    sec = sec * 60 + float(part)
                sec += int(days or 0) * 86400
            else:
                sec = float(a[2].replace(",", "."))
            rows[int(a[0])] = (int(a[1]), sec)
        if pid not in rows:
            return None
        todo, seen = [pid], set()
        while todo:
            x = todo.pop()
            if x not in seen:
                seen.add(x)
                todo += [k for k, (parent, _) in rows.items() if parent == x]
        return {x: rows[x][1] for x in seen}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def tree_cpu(pid):
    tree = process_tree(pid)
    return None if tree is None else sum(tree.values())


def job_stopped():
    """True once the whole background job was told to stop, so nothing new starts in it."""
    jid = os.environ.get("AO_JOB")
    return bool(jid) and (jobs_dir() / jid / "STOP").exists()


def run_process(cmd, stdin, cwd, env, popen_kw, timeout, stall, attempt, info, signals, kill):
    """Run a worker while watching for signs of life: its output, plus the files in `signals`.
    Returns (stdout, stderr, returncode, reason); reason is '', 'timeout', 'stalled', 'stopped' or 'salvage'."""
    if job_stopped():
        return b"", b"", -1, "stopped"
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, **popen_kw)
    start = time.time()
    seen = {"t": start, "line": ""}
    buf = {"out": bytearray(), "err": bytearray()}

    def pump(stream, key):
        for chunk in iter(lambda: stream.read1(65536), b""):
            buf[key] += chunk
            seen["t"] = time.time()
            lines = [x for x in chunk.decode("utf-8", "replace").splitlines() if x.strip()]
            if lines:
                seen["line"] = lines[-1].strip()[:160]

    def feed():
        try:
            proc.stdin.write(stdin)
            proc.stdin.close()
        except OSError:
            pass
    threads = [threading.Thread(target=pump, args=(proc.stdout, "out"), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, "err"), daemon=True)]
    if stdin is not None:
        threads.append(threading.Thread(target=feed, daemon=True))
    for t in threads:
        t.start()

    live = ao.ao_home() / "live"
    live.mkdir(parents=True, exist_ok=True)
    lp = live / f"{proc.pid}-{int(start)}.json"
    sizes, reason, next_beat, next_say, cpu_mark, saved, was_quiet = {}, "", 0.0, start + 120, None, 0.0, None
    label = f"{info.get('agent')}:{info.get('name')}"
    try:
        while True:
            try:
                proc.wait(0.25)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.time()
            if now >= next_beat:
                next_beat = now + BEAT
                for f in (signals() if callable(signals) else signals):
                    try:
                        st = os.stat(f)
                        mark = (st.st_size, st.st_mtime_ns)
                    except OSError:
                        continue
                    if sizes.get(f) != mark:
                        sizes[f] = mark
                        seen["t"] = now
                silent = now - seen["t"]
                quiet = silent >= QUIET
                if quiet != was_quiet or (now - saved >= SAVE and seen["t"] > saved):
                    saved, was_quiet = now, quiet
                    write_json(lp, {**info, "job": os.environ.get("AO_JOB"), "pid": proc.pid, "run_dir": str(attempt),
                                    "started": start, "quiet": quiet, "signal": seen["t"], "line": seen["line"],
                                    "timeout": timeout})
                if now >= next_say:
                    next_say = now + 300
                    print(f"[{label}] {int(now - start)}s, last sign of life {int(silent)}s ago", file=sys.stderr, flush=True)
                if (attempt / "STOP").exists():
                    reason = "salvage" if "salvage" in (attempt / "STOP").read_text(errors="replace") else "stopped"
                    break
                if stall and silent >= stall:
                    # Silence can be a long test run. Only call it stuck when the process tree is idle too.
                    cpu = tree_cpu(proc.pid)
                    if cpu is not None and cpu_mark is not None and cpu - cpu_mark[1] < 0.02 * (now - cpu_mark[0]):
                        reason = "stalled"
                        break
                    cpu_mark = (now, cpu) if cpu is not None else None
                    next_beat = now + min(20, max(1, stall / 4))
                else:
                    cpu_mark = None
            if now - start >= timeout:
                reason = "timeout"
                break
        if reason:
            print(f"[{label}] {reason} after {int(time.time() - start)}s", file=sys.stderr, flush=True)
            kill(proc)
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
        for t in threads:
            t.join(15 if reason else 60)
    finally:
        try:
            lp.unlink()
        except OSError:
            pass
    return bytes(buf["out"]), bytes(buf["err"]), (-1 if reason else proc.returncode), reason


# ---------- jobs ----------
def jobs_dir():
    d = ao.ao_home() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_job(jid):
    d = jobs_dir() / re.sub(r"[^\w-]", "", jid)
    if not (d / "job.json").exists():
        raise SystemExit(f"error: no job {jid}; see supervise.py list")
    return d


def lives(jid):
    out = []
    for f in (ao.ao_home() / "live").glob("*.json"):
        r = read_json(f)
        if r and r.get("job") == jid:
            out.append(r)
    return out


def cmd_start(a):
    script, args = a.command[0], a.command[1:]
    if Path(script).name not in SCRIPTS:
        raise SystemExit(f"error: start runs one of {sorted(SCRIPTS)}, not {script}")
    ao.guard_worker()
    base = f"{time.strftime('%m%d-%H%M%S')}-{os.getpid() % 1000:03d}"
    d = jobs_dir() / base
    d.mkdir()
    write_json(d / "job.json", {"id": base, "t": ao.now(), "started": time.time(), "cwd": os.getcwd(),
                                "script": Path(script).name, "args": args})
    cmd = [sys.executable, str(Path(__file__).resolve()), "_exec", str(d)]
    env = dict(os.environ, AO_JOB=base, AO_HOME=str(ao.ao_home()), PYTHONIOENCODING="utf-8")
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, close_fds=True)
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:   # outlive the shell that started us, where the host allows it
            subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kw)
        except OSError:
            subprocess.Popen(cmd, creationflags=flags, **kw)
    else:
        subprocess.Popen(cmd, start_new_session=True, **kw)
    print(f"{base}\nnext: supervise.py watch {base}")
    return 0


def cmd_exec(a):
    d = Path(a.dir)
    j = read_json(d / "job.json")
    alive = hold(d / "alive")
    with open(d / "out.txt", "wb") as f:
        proc = subprocess.Popen([sys.executable, str(HERE / j["script"]), *j["args"]], cwd=j["cwd"],
                                stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        told = None
        while proc.poll() is None:
            time.sleep(1)
            if told is None and (d / "STOP").exists():
                told = time.time()
            # A running worker ends by itself and leaves its record. Anything else (a test suite) is ended here.
            if told and (time.time() - told > 20 or not lives(d.name) and time.time() - told > 3):
                for pid in process_tree(proc.pid) or {proc.pid: 0}:
                    try:
                        os.kill(pid, signal.SIGTERM if os.name == "nt" else signal.SIGKILL)
                    except OSError:
                        pass
                f.write(b"\n[stopped on request]\n")
        rc = proc.wait()
    if told and rc == 0:
        rc = 1
    write_json(d / "done.json", {"rc": rc, "t": time.time()})
    alive.close()
    return rc


def look(d):
    """(state, runs): done, lost, quiet, working."""
    jid = d.name
    if (d / "done.json").exists():
        return "done", []
    if not is_held(d / "alive") and ((d / "alive").exists() or time.time() - read_json(d / "job.json")["started"] > START_GRACE):
        return "done" if (d / "done.json").exists() else "lost", lives(jid)
    runs = lives(jid)
    return ("quiet" if any(r["quiet"] for r in runs) else "working"), runs


def describe(d, runs):
    now, j = time.time(), read_json(d / "job.json")
    print(f"{d.name} | {j['script']} | {int(now - j['started'])}s so far")
    for r in runs:
        print(f"  {r['agent']}:{r['name']} | running {int(now - r['started'])}s of {r['timeout']}s | "
              + (f"silent for {int(now - r['signal'])}s" if r["quiet"] else "active") + (f" | {r['line']}" if r.get("line") else ""))


def cmd_watch(a):
    d = find_job(a.job)
    end, pause = time.time() + a.seconds, 0.5
    while True:
        state, runs = look(d)
        if state in ("done", "lost"):
            break
        if state == "quiet":
            told = read_json(d / "told.json") or {}
            fresh = [r for r in runs if r["quiet"] and told.get(r["run_dir"]) != r["signal"]]
            if fresh or time.time() >= end:
                write_json(d / "told.json", {**told, **{r["run_dir"]: r["signal"] for r in fresh}})
                break
        if time.time() >= end:
            break
        time.sleep(min(pause, max(0.1, end - time.time())))
        pause = min(5, pause * 1.3)
    text = (d / "out.txt").read_text(encoding="utf-8", errors="replace") if (d / "out.txt").exists() else ""
    if state == "done":
        rc = read_json(d / "done.json")["rc"]
        print(f"{d.name} finished, exit {rc}\n" + (text if len(text) <= SHOW else f"[start cut; all of it in {d / 'out.txt'}]\n" + text[-SHOW:]))
        return 0 if rc == 0 else 1
    describe(d, runs)
    if state == "lost":
        print("LOST: the background process is gone (the host closed it, or the computer slept). Last output:\n" + text[-1500:])
        print(f"next: run it again in the foreground. Partial files, if any, are under {(read_json(d / 'job.json') or {}).get('cwd')}/.orch")
        return 1
    if state == "quiet":
        print("QUIET: nothing from the worker for a while. It may be thinking or stuck.\n"
              f"choose: watch again | supervise.py stop {d.name} --salvage (keep what it has) | stop it and give another "
              "agent the work (contract.py run --retry --agent X)")
        return 3
    print("next: watch it again only if you have nothing else to do")
    return 4


def cmd_stop(a):
    d = find_job(a.job)
    runs = lives(d.name)
    if (d / "done.json").exists():
        print("this job has already ended")
        return 0
    if a.salvage and not runs:
        print("no worker is running right now (it may be running checks); use plain `stop` to end the job")
        return 1
    if not a.salvage:
        (d / "STOP").write_text("stop", encoding="utf-8")
    for r in runs:
        try:
            Path(r["run_dir"], "STOP").write_text("salvage" if a.salvage else "stop", encoding="utf-8")
        except OSError as e:
            print(f"could not signal {r['agent']}: {e}")
    print(f"stopping the job, {len(runs)} worker(s) running" if not a.salvage else f"stopping {len(runs)} worker(s)" + (" and asking for what they have" if a.salvage else "")
          + f"\nnext: supervise.py watch {d.name}")
    return 0


def cmd_list(a):
    ds = sorted((d for d in jobs_dir().iterdir() if (d / "job.json").exists()), reverse=True)[:15]
    for d in ds:
        state, _ = look(d)
        j = read_json(d / "job.json")
        rc = (read_json(d / "done.json") or {}).get("rc")
        print(f"{d.name} | {state}{'' if rc is None else f' (exit {rc})'} | {j['script']} {' '.join(j['args'])[:70]!r} | {j['cwd']}")
    if not ds:
        print("no jobs yet")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("command", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_start)
    s = sub.add_parser("_exec")
    s.add_argument("dir")
    s.set_defaults(fn=cmd_exec)
    s = sub.add_parser("watch", aliases=["status"])
    s.add_argument("job")
    s.add_argument("--for", dest="seconds", type=float, default=540)
    s.set_defaults(fn=cmd_watch)
    s = sub.add_parser("stop")
    s.add_argument("job")
    s.add_argument("--salvage", action="store_true")
    s.set_defaults(fn=cmd_stop)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    a = ap.parse_args()
    if a.cmd == "start" and not a.command:
        ap.error("start needs a script, for example: start talk.py ask ...")
    return a.fn(a)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
