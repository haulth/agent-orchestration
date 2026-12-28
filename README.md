# agent-orchestration

**Let Claude Code, Codex and Antigravity work together, with real context and checked results. Any of them can lead.**

## Install

```bash
npx github:haulth/agent-orchestration
```

Restart your agent, then just ask:

> Ask Codex and agy why checkout is slow, then give me your own conclusion.

> Give this to Codex. Accept it only if the tests prove it.

> I'm about to hit my limit. Prepare a handoff for Codex.

Needs Node 18+, Python 3.8+ and at least one of the three CLIs, logged in.

## What it does

| | |
|---|---|
| **Consult** | Gives each agent a different angle, then continues the same session instead of starting over. A new session without context is refused. |
| **Delegate** | Runs your checks before and after the work. A check that already passed proves nothing, so the run stops before spending tokens. |
| **Supervise** | Reports progress, warns when an agent goes quiet, stops one that hangs and recovers what it had. |
| **Hand off** | Writes one file with your own words, the git state and fresh check results. The last agent's claims are marked unverified. |
| **Report** | Shows what your agent tokens bought: failures, accepted work and runs nobody judged. |

## Use it from the terminal

```bash
npm install -g github:haulth/agent-orchestration

ao-skill ask --to codex "Why does login fail?" --context @notes.md --file src/auth.py
ao-skill ask --to codex "It also fails with a fresh token. Does that change your answer?"
ao-skill start contract.py run work.json --agent codex   # background job; prints an id
ao-skill watch JOB
ao-skill handoff --check "npm test"
ao-skill report
```

All commands: [CATALOG.md](CATALOG.md). Work contracts: [references/contract.md](references/contract.md).

## Good to know

- Every call uses that agent's own quota. In one small test, a Codex follow-up took 8,731 tokens after a first turn of 30,622;
  agy follow-ups cost about as much as its first turn.
- Consultations are read-only. Work that changes files is limited to the paths you allow, and anything outside is reported.
- Secrets are masked on a best-effort basis. Read a handoff before sharing it.
- Passing checks show that your checks passed, not that they were enough.

MIT
