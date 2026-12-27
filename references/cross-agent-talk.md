# Talking to other agents

The value comes from what you do before the call. An agent that receives the user's sentence unchanged gives you a second
copy of what you would have said.

## From the user's question to the right angles

1. **Say what they are really after.** "Make it faster" may mean the page, the build or the monthly bill. Look it up if you
   can; ask the user only if the readings lead to different work.
2. **Find what you are unsure of.** That is what is worth another agent's tokens. If nothing is, answer directly.
3. **Give each agent a different job.** Useful contrasts: cause and alternatives; build it and break it; this file and the
   rest of the project; the ideal design and the smallest fix; the user's view and the operator's view.
4. **Pass the question, the user's words and the files.** Leave out your own theory, or label it as one to attack. An agent
   told the answer tends to agree with it.

| The user asks | One way to split it |
|---|---|
| "Why does login fail sometimes?" | Codex: reproduce or trace it. agy: what else changed or behaves this way in the project |
| "Which database should we use?" | One argues from the queries in the code, one looks for what would make us regret it |
| "Is this plan good?" | One agent, clean context: "what would make this fail?" |
| "Rename this variable" | Nobody. Do it |

These are examples. Invent the split that fits.

## What a new session needs

Write it as if to a capable colleague who just walked in. Cover what applies:

- **Situation and goal:** what is happening, what the user wants to be true, why now.
- **Facts, with source:** `file:line`, a command and its output, a number. Mark guesses as guesses.
- **Already tried or ruled out,** and how you know. This prevents the most common useless answer.
- **Limits and decisions already made:** what may not change, and what the user has chosen.
- **What the answer is for,** so the agent knows how deep to go.

Point at files instead of pasting them. Do not dump the whole conversation: it hides the few facts that matter.

## Who tends to suit what

Starting points only, because models change. `route.py --list-models` shows what is installed, and `agent_run.py stats`
shows who has actually been accepted on your work.

- **Codex:** tracing logic, stubborn bugs, checking a method or a calculation.
- **Antigravity (agy):** reading widely across files, images and UI. Name the files: open-ended reviews have used hundreds
  of thousands of tokens.
- **Claude:** design, weighing trade-offs, long reasoning, writing.

## Going back and forth

- Reply with the disagreement, not a recap: "agy measured 40 ms there, you said 400. Which of us is wrong?"
- Settle facts by running something. Settle preferences by asking the user. Do not count votes.
- Stop when a further turn would not change what you do. Two rounds are usually enough.
- When the talk ends in work, write a contract and use the thread's conclusion as a sourced fact.

## What makes it cheap, and what does not

- A follow-up skips the setup and the re-reading, but the session's history is processed again on every turn. How much that
  costs depends on the CLI. One small real test (2026-12-27, two files, different questions, so not a benchmark):

  | | First turn | Follow-ups |
  |---|--:|--:|
  | Codex (`gpt-5.6-luna`) | 30,622 tokens | 8,731 |
  | agy (its default model) | 81,331 tokens | 72,991 and 78,366 |

  So follow up freely with Codex. With agy, resume for continuity, not savings: put more into one good question.
- Do not ask a read-only thread to write something. agy ends the turn without an answer when a tool is refused.
- Keep one topic per thread (`--thread db`). Use `--new` after a change of subject or when the tool warns you.
- Share a file with `--file`; a later turn mentions it again only if it changed.
- Every call spends that vendor's quota. Tell the user before starting something large.
- `--with-chat` sends the user's messages to another vendor. Secrets are masked on a best-effort basis; do not use it for
  private conversations.

Threads are read-only. A resumed Codex session is pinned to its read-only sandbox by the runner.
