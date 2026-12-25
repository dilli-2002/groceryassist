# ADR 0005: Keep waiting refunds in the database, not in a paused chat

- **Status:** Accepted
- **Date:** 2026-12-26

## Context

A refund of $50 or more waits up to 3 days for a person. ADR 0001 expected the
LangGraph agent to pause its whole run and continue after the decision.

## Decision

Pause the refund, not the chat. The refund tool saves a row with the status
`waiting`, and tells the customer that a person will decide. A person approves or
declines that row with a separate command.

The rules are ordinary code. The AI only passes on the order, the reason and the
items. The tool has its own database user, which can add refunds but cannot change
them or mark one as approved by a person.

## Alternatives

- **LangGraph's `interrupt`, with the run saved in Postgres:** built for this, but the
  customer could not ask anything else for up to 3 days. The decision would also be
  stored twice, in the saved run and in the refunds table, and the two could disagree.
  It suits short waits, such as asking the customer to confirm.
- **Letting the AI decide from the policies:** it missed the 48-hour limit in testing.

## Consequences

- The customer is not told about the decision yet. They can ask about the order, and
  the agent shows the refund's status. The chat page should show it by itself.
- Refunds on one order are added up, so splitting a large one still needs a person.
- Refunds on different orders are not added up, and no one checks if a small claim is
  true. A real store would also watch for customers who claim often.
- No real money moves: `paid` is only a status.
