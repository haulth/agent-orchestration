# Work contract

One JSON file that holds the request, what is known, and how the result will be judged. It is vendor neutral: the same
file produces the builder's brief, the reviewer's brief, the retry, the handover to another agent and the receipt.

## Fields

| Field | Put here | Common mistake |
|---|---|---|
| `request` | The user's words, unchanged | Rewriting them, which hides your interpretation |
| `outcome` | What is true when it is finished | Listing activities ("refactor X") |
| `why` | The decision or person it serves | Leaving it out, so the worker cannot make trade-offs |
| `facts` | `{text, source}`: `file:line`, command and output, link, or "user" | Writing code facts from memory |
| `assumptions` | `{text, if_wrong: low/high, verify}` | Filing a guess under facts |
| `questions` | `{text, blocking, default, answer}` | Asking what you could look up |
| `may_write`, `protect` | Paths the worker may change; paths it must not touch, such as the tests that judge it | Letting the worker edit its own exam |
| `constraints`, `out_of_scope`, `start_from` | Limits, exclusions, first files to read | Prescribing the steps |
| `risk`, `reversible` | low/med/high; `false` if hard to undo | |
| `acceptance` | See below | "Works well" |

## Acceptance criteria

Each has `id`, `text`, `kind`, and exactly one way to be judged:

- `check`: a command; exit 0 means pass. `kind: "change"` must fail before the work and pass after. `kind: "guard"` must
  pass both times.
- `evidence`: the proof the worker must return. You judge it with `--approve ID="what you checked"`.
- `human`: who decides. Use it for taste, wording and policy.

Add one criterion for the case most likely to be missed: empty input, the second run, the user without permission.

## Three kinds of work

```json
{"request": "totals are wrong for refunds", "outcome": "Refunds reduce the invoice total", "why": "Finance closes on Friday",
 "task_type": "implement", "risk": "med",
 "facts": [{"text": "total() ignores negative lines", "source": "src/invoice.py:41"}],
 "assumptions": [{"text": "Refund lines are stored as negative amounts", "if_wrong": "high", "verify": "read fixtures/refund.json"}],
 "may_write": ["src/invoice.py"], "protect": ["tests/"],
 "acceptance": [
   {"id": "AC1", "kind": "change", "text": "100 minus a 30 refund is 70", "check": "python -m pytest -q tests/test_refund.py"},
   {"id": "AC2", "kind": "guard", "text": "Existing invoices are unchanged", "check": "python -m pytest -q tests/test_invoice.py"}]}
```

Research: no `may_write`. Criteria use `evidence`, for example "three independent sources with links and dates", plus one
that asks for the strongest finding against the conclusion.

Writing: `may_write` is the document. Mix a `check` for what a command can see (links resolve, under 800 words) with a
`human` criterion for whether it reads well.

## Verdicts

| Status | Meaning | Next |
|---|---|---|
| `accepted` | Every check passed on rerun and nothing is waiting | Integrate |
| `revise` | A check failed | `run --retry` |
| `needs_decision` | Checks pass, but a criterion needs judgement, the worker challenged a premise, or its run ended badly | `--approve` or `--resolve-pending` |
| `rejected` | A protected path or the contract changed, or files were written outside the scope | Inspect the diff; nothing is reverted for you |
| `worker_failed` | Quota, login, crash or time limit; says nothing about the work itself | Retry with another agent |

## Limits

- It proves the listed checks passed, not that the list was complete.
- Without a runner record (native subagents), write scope is not checked and the receipt says so.
- The baseline is stored outside the project so shortcuts are noticed. It does not contain a hostile process.
