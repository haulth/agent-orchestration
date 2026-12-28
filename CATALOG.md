# Command reference

`<s>` is the skill's `scripts` folder. Start with `SKILL.md`; this file is for looking up commands.

## Talk: a continuing conversation (read-only)
```bash
python <s>/talk.py ask --to codex|agy|claude "message" --context "..."|@file [--thread NAME] [--angle "..."] [--file F] [--with-chat N | --user-said "..."] [--skill S]
python <s>/talk.py panel "question" --context @file --ask "codex: angle" --ask "agy: angle" [same options]
python <s>/talk.py ask --to codex "..." --attach <session id>    # continue a session you started in that CLI
python <s>/talk.py ask --to codex "..." --new                    # start over, carrying the last answer
python <s>/talk.py list
```

`--context` is required when a thread starts and optional afterwards (new information).

## Supervise: background work that reports back
```bash
python <s>/supervise.py start talk.py|contract.py|agent_run.py <its arguments>
python <s>/supervise.py watch JOB [--for 540]    # exit 0 done, 1 failed or lost, 3 quiet: decide, 4 still working
python <s>/supervise.py stop JOB [--salvage]     # --salvage asks for what it has first
python <s>/supervise.py list
```
`talk.py`, `contract.py run` and `agent_run.py run` also take `--stall SECONDS` (default 600, 0 = never stop an idle run).

## Contract: requirement to accepted result
```bash
python <s>/contract.py new "<request>" [--out F] [--task-type implement|review|research|debug|draft-doc]
python <s>/contract.py check F                          # exit 0 ready, 1 fix it, 3 ask the user
python <s>/contract.py baseline F                       # change checks must fail, guards must pass
python <s>/contract.py brief F [--for build|review] [--out B]
python <s>/contract.py run F --agent codex|claude|agy [--tier T] [--model M] [--skill S] [--timeout S]
python <s>/contract.py run F --agent X --retry          # same agent resumes; another agent takes over
python <s>/contract.py accept F [--run-dir D] [--approve ID="what you checked"] [--resolve-pending "why"]
```
Writes `F.brief.md` and `F.receipt.json` next to the contract. Exit: 0 accepted, 1 not accepted, 2 usage, 3 needs a decision.

## Handoff: continue in another agent
```bash
python <s>/handoff.py [--check "npm test"] [--contract F] [--goal "..."] [--from auto|claude|codex|none]
```

## Report: what the tokens bought
```bash
python <s>/agent_run.py report [--days 30] [--project P] [--redact] [--json]
python <s>/agent_run.py stats                           # acceptance per task type, agent and tier
python <s>/agent_run.py verdict <run_dir> accept|revise|escalate|rollback|takeover --note "..."
```

## Routing and discovery (no tokens)
```bash
python <s>/route.py --task-type review --risk high --builder codex   # the manager is detected
python <s>/route.py --task-type design --manager agy --single-host      # or --same-model
python <s>/route.py --list-models | --list-skills
python <s>/discover.py [--quick]
```

## Single worker without a contract
```bash
python <s>/agent_run.py run --agent codex|claude|agy --brief B.md --name slug --task-type review --mode read \
       [--context-file F] [--skill S] [--tier frontier] [--timeout 900]
python <s>/agent_run.py run --agent codex --brief B.md --mode write --may-write src/auth/ [--worktree]
python <s>/agent_run.py run --agent codex --brief delta.md --resume <session_id>
```
Codex also takes `--search`; Claude takes `--bare` and `--max-budget-usd 0.50`.

## Several packages
```bash
python <s>/anatomy.py init --goal "..." --invariant "PORT=8080" --pkg "name:mode:depends:may_write:skills:outputs" --out .orch/plan.json [--contracts]
python <s>/anatomy.py audit .orch/plan.json
python <s>/agent_run.py batch .orch/plan.json [--wip N] [--auto-amend]   # --audit only checks the plan
python <s>/anatomy.py amend .orch/plan.json --set "KEY<=250" --reason "..." --evidence "bench.py:42 -> 235ms"
python <s>/anatomy.py inspect .orch/plan.json
```
`--contracts` writes one contract per package to fill in (`"contract": "path.json"` in the plan). Scope and brief then come
from the contract. After each wave its checks run; dependents of work that is not accepted are skipped. Fix or decide, then run
the same batch again: accepted packages are kept, failed ones are retried.

## Skills a worker needs
Pass one you already have with `--skill <name>`. If none fits, search, then ask the user before installing:
```bash
python <s>/skill_sandbox.py search <query> --min-stars 50
python <s>/skill_sandbox.py install <owner/repo> --subpath <dir> --name <slug> --approved-by-user
python <s>/skill_sandbox.py list | remove <slug> | purge
```

## Native commands worth knowing
- Codex: `codex review --uncommitted`, `codex review --base main`
- Claude Code: `Agent(...)` with `isolation: "worktree"`, `SendMessage`, `claude -p --output-format json`
- Antigravity: `invoke_subagent(...)`, `send_message(...)`, `agy -p`, `agy -i`

## Result envelope (`assets/result.schema.json`)
Required: `status` (done, partial, blocked, stopped), `summary`, `deliverables`, `evidence`, `risks`, `next_action`.
Optional: `confidence`, `assumptions_challenged`, `open_questions`, `handoff_notes`, `truth_amendments`.
Evidence needs an anchor: `file:line`, `command -> output`, a measured number or a source link.
