# Changelog

Versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Chats and limits are saved in the database, so a restart does not lose them. This needs a
  new database user: see [the setup guide](docs/setup.md)
- Every person has their own password instead of a shared one. `TEST_CUSTOMER_PASSWORD` and
  `STAFF_PASSWORD` are gone: make accounts with `python -m groceryassist.accounts`
- The API runs within 512 MB of memory, because policy search no longer needs PyTorch. Index
  the policies again after updating: `python -m groceryassist.policy_search --index`

### Added

- The agent remembers what a customer asks it to, also in later chats. The chat page shows and
  deletes these notes, and can start a new chat
- A supervisor with specialist agents, off by default: `SEVERAL_AGENTS=true`
- "Try the demo" signs visitors in as a made-up customer
- A live demo: <https://groceryassist.onrender.com>
- Terraform code for AWS: a store file in S3 is checked and loaded by Lambda
- Everything to put the demo online for free: [the setup guide](docs/setup.md#18-put-the-demo-online)

## [0.1.0] - 2026-12-27

The first version. It runs on one computer, with free AI models and made-up data.

### Added

- README, license, design doc and first architecture decision record
- Development setup guide
- Python package with settings checked at startup
- Linting, formatting and type checks before every commit
- All checks and tests run on GitHub for every pull request
- Synthetic data generator with repeatable output
- Postgres in Docker with the store tables and a read-only user
- Versioned database changes with Alembic
- Data quality checks, a loader and a quality report
- Synthetic refunds, with a database rule that refunds of $50 or more need a person
- dbt models for late-delivery rate and refund rate
- Daily Airflow job that runs the whole pipeline, with retries
- One command for the whole pipeline
- Structured logs with passwords hidden
- VS Code debug settings
- One function to ask Gemini, Groq or a local model, with automatic backup
- Six store policies, with tests that they match the code
- Search the store policies by meaning, with a test set of everyday questions
- Policy answers that name their source, or say that no policy covers the question
- Optional repeat search with a limit, off by default because it lowered the score
- Read-only lookups for a customer's own orders and the store's products
- An agent that chooses between policy answers, orders and products, with a step limit
- Refunds with every rule checked in code, and a command for a person to decide large ones
- A web API for chats that remember earlier messages, and for staff to decide refunds
- An MCP server that shares read-only lookups with other AI apps
- Guardrails that hide personal details and refuse unsafe or off-topic messages
- Limits on messages and sign-in attempts, and a limited database user for staff
- One command that scores every AI test and compares it with the last saved scores
- A second Groq model as a backup, with its own free daily limit
- Test coverage, and a test of a whole refund from sign-in to staff approval
- Refunds accept everyday product names, such as "salmon"
- A Docker image, so one command starts the API and the database
- A chat page with replies that appear while they are written, and a page for staff
- Monitoring with Langfuse, which never sends what people wrote
- The cost of a reply in the AI scores, and a check on GitHub that they did not get worse
- Faster first replies, a time limit for a whole reply, and rest for models that just failed

[Unreleased]: https://github.com/dilli-2002/groceryassist/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/dilli-2002/groceryassist/releases/tag/v0.1.0
