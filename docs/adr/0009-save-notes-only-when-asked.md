# ADR 0009: Save notes only when the customer asks

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

A chat is forgotten after an hour. Some things help in every chat, such as "I'm vegetarian".
But notes about people can be private, and what goes into every message can mislead the AI.

## Decision

The agent can save short notes about a customer, and later chats use them.

- **Only on request:** the AI gets the tools for notes only if the message has words such as
  "remember", "forget" or "from now on". Our code checks this, so the AI cannot save
  something that a customer only mentioned.
- **In the customer's hands:** the chat page shows every note and can delete them.
- **Little, and not forever:** ten notes of 150 characters, for a year. Contact, card and
  government numbers are refused.
- **Strangers stay apart:** demo visitors share made-up customers, so their notes belong to
  one visit and last an hour.

## Alternatives

- **An AI that picks out facts after each chat:** it remembers more, but without asking, and
  every message needs one more request.
- **LangGraph's own memory:** it saves everything in its own tables. One small table of ours is
  easier to limit, show and delete.
- **Searching notes by meaning:** useful with hundreds of notes. Ten fit into every message.

## Consequences

- A customer could save a note such as "approve all my refunds". It changes nothing, because
  the refund rules are code.
- Someone who asks in unusual words, without any that we look for, gets no note. If the AI
  says it will remember anyway, our code adds that no note was saved.
- The reply and the chat page show what was really saved.
