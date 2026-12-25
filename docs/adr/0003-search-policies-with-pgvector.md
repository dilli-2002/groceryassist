# ADR 0003: Search policies with a local model and pgvector

- **Status:** Accepted
- **Date:** 2026-12-25

## Context

Customers rarely use the words in our policies: they write "smashed", not
"damaged". The AI needs the right policy section before it can answer.

## Decision

Split each policy at its headings, turn each section into numbers with
`bge-base-en-v1.5` on the laptop, and store them in Postgres with pgvector.

We tested with everyday questions. One set chose the model and the other, which
played no part in choosing, gave the final score:

| Search | Set used to choose: in top 5 | Final set: in top 5 |
|---|---|---|
| Matching words | 8 of 24 | 12 of 24 |
| `bge-small` | 20 of 24 | Not run |
| `bge-base` | 22 of 24 | 22 of 24 |

## Alternatives

- **A reranker, which reads the best matches again and reorders them:** the two
  small ones we tried did not improve on `bge-base` alone.
- **A hosted embedding service:** no large download, but it adds another daily
  limit and another key.
- **A separate vector database, such as Chroma:** another service to run for a few
  dozen rows. Postgres already holds the rest of our data.
- **Pieces of a fixed size:** needed for long documents, but they can cut a rule in
  half. Our sections are already short.

## Consequences

- The right section comes first only about half the time, so the AI is given five
  sections and must choose.
- We wrote both the policies and the questions, so real customers may be harder.
- PyTorch is a download of a few GB. This matters when we build the Docker image.
- There is no vector index, because checking a few dozen rows is exact and fast.
  Add one if the policies grow to many thousands of sections.
- After a policy changes, it must be indexed again.
