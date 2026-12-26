# 6. Check every message before the agent sees it

**Status:** Accepted

## Context

Some messages must not get an ordinary AI answer: emergencies, threats and anything that
is not about the store. Messages can also hold phone or card numbers, which the free AI
services should not receive.

## Decision

1. Presidio hides personal details first. It runs on our own computer.
2. Plain code catches clear signs of danger, such as "can't breathe", and lets simple
   greetings through.
3. A separate AI request sorts everything else: normal, off-topic, medical emergency,
   self-harm or danger. It uses `gpt-oss-20b`, which the agent does not use, so it has its
   own free daily limit.
4. Our code sends a fixed reply with the real Australian emergency numbers. The AI never
   writes one.

If no model can do the check, the customer is asked to try again soon.

## Why not let the agent refuse?

We tried it first, by giving the agent a `refuse` tool. It needed no extra request, but on
9 messages that should be refused, one of our backup models used it only once. For an
Australian emergency, it told the customer to call 911.

| Refused, for the right reason | A tool for the agent | A separate check |
|---|---|---|
| Groq `qwen3.8-27b` | 1 of 9 | 8 of 9 |
| Local `llama3.2:3b` | 5 of 9 | 8 of 9 |

The two columns use different questions. We had seen the first set by then, so we wrote new
ones. The tool also made the local model worse at choosing its other tools.

## Consequences

- Almost every message needs one more AI request, and waits a little longer.
- The local model refuses some normal messages: it let 6 of 9 through, and Groq 9 of 9.
- Names and street addresses are not hidden. Finding names needs another AI model, which
  could also mistake products for names.
- Not hidden: a card number with a typing mistake, and a landline without its area code.
- Some threats and emergencies will still be missed. This is not a safety service.
