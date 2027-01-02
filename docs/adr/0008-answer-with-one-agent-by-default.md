# ADR 0008: Answer with one agent by default

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

A supervisor with specialists is a common design for AI agents. Each specialist has shorter
instructions and fewer tools, which could help with messages that ask for several things. We
built it and compared it with our single agent on such messages.

## Decision

One agent answers by default. `SEVERAL_AGENTS=true` turns the team on.

The model was `gpt-oss-120b`. Seven final questions were answered by both, and all refunds were
right:

| | One agent | Supervisor and specialists |
|---|---|---|
| Answered every part correctly | 6 of 7 | 7 of 7 |
| Repeated itself | 0 | 2 |
| Small-model calls for each message | 1 | 2 |

One question more can be luck. The team's answers were longer, and twice said the same thing
again. The eighth question is left out, because the free daily limit ended the team's run. The
single agent got it right.

## Alternatives

- **The team by default:** one more call for each message, to check who should work on it. Our
  free plan allows 100 small-model calls a day, so it could answer half as many customers.
- **An AI that joins the parts into one text:** no repetition, but it could change an amount.
  Our code joins them instead.
- **An escalation specialist:** the refund rules already decide when a person must check, and
  rules cannot be talked out of it.

## Consequences

- Only the refund specialist has the refund tool. Our code checks this too, so a tricked policy
  specialist still cannot make a refund.
- The supervisor can only answer with names from a list, so a customer cannot use it to pass
  instructions on.
- Without a supervisor, for example when its model is busy, one agent does everything.
- It is worth measuring again with a paid model, or if the single agent gets many more tools.
