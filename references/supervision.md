# Supervising delegated work

Any agent can be the manager. The scripts detect who is calling (`AO_MANAGER` overrides it) and need only a shell.

## The loop

```bash
python <s>/supervise.py start talk.py ask --to codex "..." --context @c.md    # prints a job id at once
python <s>/supervise.py watch JOB                                             # sleeps until there is news
```

| `watch` says | Exit | What to do |
|---|---|---|
| finished | 0 or 1 | Read the report, check it, tell the user |
| working | 4 | The 9 minutes passed. Do other work, or watch once more |
| QUIET | 3 | No sign of life for 2 minutes. Decide: wait once more, salvage, or reassign |
| LOST | 1 | The background process died. Run it in the foreground |

Decide from the evidence: how long this kind of work should take, the last line it printed, whether files are changing. A long
test run is quiet and healthy. A small question that is still running after five minutes probably is not.

- Checking costs tokens: each call re-sends your conversation. Prefer, in this order: a native background task that notifies
  you; one long `watch`; never a loop of short ones. If your host cuts commands off earlier than 9 minutes, set `--for` just
  under that limit.
- `stop JOB` ends everything, including checks. `stop JOB --salvage` stops the worker and asks its session once for what it has. Prefer it to a plain `stop`.
- Then narrow the question, resume the same thread, or hand the work to another agent. Do not repeat the same call unchanged.
- Tell the user when something takes much longer than you said, and what you are doing about it.

## What happens without you

- A run with no output, no log activity and an idle process tree for 10 minutes is stopped (`--stall SECONDS`, 0 turns it off).
  Silent but busy processes are left alone.
- A stalled or timed-out run is asked once, for up to 3 minutes, to hand in what it has. The result is marked partial and a
  contract will not accept it without your decision. This costs one extra turn of that agent's quota.
- Signs of life come from the CLI's own output (Codex, Claude) or its log file (agy). A line saying it is alive does not say
  that it is making progress; judge that yourself.

## Disk use

Some agent CLIs have worn SSDs by rewriting a growing log on every poll. These scripts do not write on a timer. Liveness is an
OS lock, progress is read from file sizes and times, the small status file is written at most once a minute and only if
something changed, and each output is written once. The CLIs' own logs are theirs: keep `agy` at 1.5.31 or later.

## Managing from each agent

| Manager | Waiting | Watch for |
|---|---|---|
| Claude Code | Run the script itself as a background task and you are notified when it ends; or `start` and `watch` | |
| Codex | `start`, then one `watch` | Its sandbox may block the network. Ask the user to approve the command outside the sandbox. If the home folder is read-only, state is kept in `.orch/state` |
| Antigravity (agy) | Run the script as a background command if your session notifies you when it ends; otherwise `start`, then one `watch` | Headless `agy -p` cannot ask for shell permission, so the user must allow the command beforehand. Its chat log cannot be read: use `--user-said`, not `--with-chat` |
| Any other agent or a person | The same commands | Set `AO_MANAGER` if you want routing to prefer your own model |

If the sandbox kills background processes when a command ends, `watch` reports LOST. Use the foreground there: it prints a line
every five minutes and applies the same stall rules.

Your own subagents (`Agent`, `spawn_agent`, `invoke_subagent`) are not visible to these scripts. Apply the same judgement with
your own tools: check on them, message them, and replace them if they stop answering.

Workers do not start workers. If two agents both act as manager in one project, keep them on different files.
