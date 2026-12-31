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
| Refund of $50 or more, added up for each order | Waits for a person; the tool's database user cannot approve |
| All refund rules | Checked in code, never by the AI |
| Database access | Lookups use a read-only user; the refund tool's user can only add refunds; the API never uses the owner |
| Staff decisions | Their database user can only approve or decline a waiting refund, never change its amount |
| Misuse | 30 messages an hour for each customer or demo visitor, and 10 sign-in attempts every 15 minutes for each address |
| Personal details | Phone, email, card, Medicare and tax file numbers are hidden before the AI or our records see them |
| Emergencies and threats | Fixed replies written by us, never by the AI |
| Other AI apps | The MCP server only has lookups, for one fixed customer |
| Sign-in | One password for each person, stored as an Argon2id hash; the API cannot change accounts |
| Secrets | Kept in `.env` and GitHub Secrets |

## Open questions

- Changing a delivery slot writes to the database, but the current plan says
  only the refund tool may write. Decide this before building the slot tool.
- Sign-in attempts are counted by internet address. Behind a proxy, everyone could seem to
  share one address. Check this before putting it online.
