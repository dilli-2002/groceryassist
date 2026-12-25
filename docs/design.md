# GroceryAssist design doc

**Status:** Draft

## Problem

Online grocery customers ask about late orders, damaged items, refunds and
delivery changes. Staff repeat the same lookups and policy checks each time.

## Goals

- Answer policy questions with a source
- Handle order, product, delivery-slot and refund requests
- Keep a person in control of larger refunds
- Measure quality with an evaluation set of 50+ questions

## Non-goals

- Real customers, payments or company data
- Paid services

## How a message flows

1. The chat UI sends a message to FastAPI.
2. Guardrails mask personal details and block unsafe or off-topic requests.
3. A LangGraph agent chooses the tools it needs.
4. Tools read orders and policies from Postgres and pgvector.
5. The reply streams back with its sources.

## Safety rules

| Rule | How it is enforced |
|---|---|
| Refund under $50 | Automatic if the policy rules pass |
| Refund of $50 or more | Pauses for human approval |
| Database access | Order, product and policy lookups use a read-only user |
| Secrets | Kept in `.env` and GitHub Secrets |

## Open questions

- Changing a delivery slot writes to the database, but the current plan says
  only the refund tool may write. Decide this before building the slot tool.
- A customer could split one $80 problem into two $40 requests, and both would be
  automatic. Decide whether to add up refunds per order before building the refund
  tool.
- The agent can miss a rule that is in another policy section, such as the 48-hour
  limit for refunds. The refund tool must check every rule in code. Decide how plain
  questions about refunds should get the same check.
