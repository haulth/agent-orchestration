# Borrowed skills

Other people have written excellent skills. This project does not copy them: copies go stale and lose their authors' updates.
Look for an installed one first (`route.py --list-skills`), lend it with `--skill <name>`, and ask the user before
installing anything new (`skill_sandbox.py`). Reviewed 2026-12-27; check that a path still exists before you rely on it.

| Need | Skill | Worth borrowing | Watch for |
|---|---|---|---|
| Hard bug, slow code | `mattpocock/skills` `skills/engineering/diagnosing-bugs` | Build a signal that goes red on this bug before theorising | Skip its phases for an obvious bug |
| Bug with several failed fixes | `obra/superpowers` `skills/systematic-debugging` | Root cause first, evidence at each boundary | Written as absolute law; overkill for small fixes |
| Vague request, talking to the user | `mattpocock/skills` `skills/productivity/grilling` | Questions in rounds, each with a recommended answer; look up facts yourself | For you, not a worker: it waits for replies |
| Tests that mean something | `mattpocock/skills` `skills/engineering/tdd` | Test behaviour at public seams | Asks the user to confirm the seams |
| Design question a sketch would settle | `mattpocock/skills` `skills/engineering/prototype` | Throwaway code that answers one question | Mark it as throwaway |
| Facts from documentation | `mattpocock/skills` `skills/engineering/research` | Primary sources only, every claim cited | Starts its own agent; a worker should not |
| Web page behaviour | `anthropics/skills` `skills/webapp-testing` | Ready Playwright helpers | Needs Playwright installed |
| Interface that does not look generic | `anthropics/skills` `skills/frontend-design` | Visual direction | The project's design system wins |
| Threat model | `openai/skills` `skills/.curated/security-threat-model` | Threats tied to evidence in the repo | Only when a threat model was asked for |

## Keep the model smart

- One skill per worker. Two sets of rules compete, and both are re-read on every turn.
- Lend a skill for knowledge or tools the model lacks. For ordinary reasoning, a clear goal beats a procedure.
- Skills that say MUST and ALWAYS were tuned for a person at the keyboard. The runner tells workers to take what helps, to put
  the work order first, and to choose a default where the skill would wait for approval.
- If the result with a skill is no better than without it, stop using it.
- Popular is not the same as safe: in December 2026, thousands of malicious skills were reported on a public registry. Read a
  skill before installing it.
