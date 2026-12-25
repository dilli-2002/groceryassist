# ADR 0002: Use LiteLLM with three free models

- **Status:** Accepted
- **Date:** 2026-12-25

## Context

The project must stay free. Free AI services have daily limits, change their
models often, and sometimes fail.

## Decision

Call every model through LiteLLM, in this order: Gemini, Groq, then a small model
on the laptop. If one fails, is too slow or has no key, the next one answers. The
order is a setting, and the switching is a short loop in our own code.

## Alternatives

- **One provider's own library:** less code, but no backup, and changing provider
  means changing code.
- **LiteLLM's Router:** has more features, such as sharing load between keys. We
  do not need them, and our own loop is easier to read and test.

## Consequences

- A backup model may give weaker answers, so every answer records its model.
- Google may use free Gemini requests to improve its products. This is acceptable
  only because all our data is made up.
- Free limits are small. In December 2026, Groq allowed each model 100 requests a day,
  and one customer message needs two or more. So we added a second Groq model, which
  has its own limit, before the laptop's.
- LiteLLM is a large dependency and slow to import. Its version is pinned.
