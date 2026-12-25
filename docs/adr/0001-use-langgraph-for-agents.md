# ADR 0001: Use LangGraph for agents

- **Status:** Accepted
- **Date:** 2026-12-24

## Context

A refund conversation has several steps, may need a retry, and must pause for
human approval when the amount is $50 or more.

## Decision

Use LangGraph. Its graphs have explicit state and can pause and resume.

## Alternatives

- **CrewAI:** quicker to prototype, but less control over each step.
- **One large prompt:** simple, but cannot reliably enforce the steps or limits.

## Consequences

- Each step can be tested and traced separately.
- There is more to learn and more code than with a single prompt.
- Pausing needs saved state, which will live in Postgres. Refunds do this without
  pausing the chat: see [ADR 0005](0005-keep-waiting-refunds-in-the-database.md).
