# ADR 0004: Do not search again by default

- **Status:** Accepted
- **Date:** 2026-12-25

## Context

Sometimes no section we find fits the question. The AI could reword the search and
try again, which is often called agentic RAG. We built this with a limit of two
extra searches and compared it with the simple version.

## Decision

Keep the simple version: one search, one answer. The repeat search stays in the code
as an option, `extra_searches`, which is 0 by default.

Final scores with the local model, `llama3.2:3b`. "Messy" messages have a story
around the question:

| Questions | One search | Up to two more |
|---|---|---|
| Plain, covered by a policy | 11 of 12 | 10 of 12 |
| Plain, not covered | 12 of 12 | 12 of 12 |
| Messy, covered by a policy | 8 of 12 | 8 of 12 |
| Messy, not covered | 8 of 12 | 6 of 12 |
| Average seconds when not covered | 0.6 | 1.2 to 1.7 |

- The right section was already in the first five for 11 of the 12 messy covered
  questions. The model chose the wrong one, which another search cannot fix.
- When no policy fits, each extra search is another chance to make something up.

## Alternatives

- **Also showing the model the reworded question:** on the practice questions, it
  answered 3 of 12 uncovered ones instead of 1, and got no more right.
- **Removing the code:** simpler, but a larger model may choose sections better, and
  we want to measure that with the same questions.

## Consequences

- Answers are quicker and use fewer free requests.
- The local model still makes up answers to messy questions, so it is a backup and
  not good enough for real customers alone.
- Measure again with Gemini and Groq:
  `uv run python -m evals.policy_answers messy_final --extra-searches 2`.
- The sets are small and answers vary slightly between runs, so a difference of one
  question means little.
