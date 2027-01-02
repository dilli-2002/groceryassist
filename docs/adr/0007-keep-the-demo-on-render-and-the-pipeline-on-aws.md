# ADR 0007: Keep the demo on Render and the pipeline on AWS

- **Status:** Accepted
- **Date:** 2027-01-02

## Context

The demo must stay online for free while people look at it. AWS is the cloud that most job ads
name, but a free AWS account closes after six months, or when its credits are used.

## Decision

The demo runs on Render, with its database on Neon. AWS gets the part that suits it: a file
arrives in S3, and Lambda checks and loads it. Terraform describes all of it, so it can be
created when needed and removed again.

## Alternatives

- **Everything on AWS:** the demo would disappear with the free account.
- **AWS by hand:** quicker once, but nobody could review it or make it again.
- **A server that waits for files:** simpler code, but it costs money while it does nothing.

## Consequences

- The demo does not depend on AWS.
- Two ways can fill the same database. Each load replaces everything in one transaction, so
  the last one wins and they cannot mix.
- The database password is saved by hand, because Terraform would keep it readable in its
  state file.
