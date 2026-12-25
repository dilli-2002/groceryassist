# GroceryAssist

An AI customer support agent for a **fictional** online grocery store.

**Status:** [the agent](#the-agent) answers questions about policies, orders and
products from the command line. Refunds, the chat page and the rest are not built yet.

## Features, built and planned

- Answer policy questions and show the source
- Check orders, search products and change delivery slots
- Refund under $50 by the rules; $50 or more needs human approval
- Predict late deliveries and tag complaints
- Hand hard cases to a person

## Data pipeline

After the [setup](docs/setup.md), one command builds the whole store:

```bash
uv run python -m data_pipeline.run
```

It runs these steps, and stops if one fails:

| Step | Command to run it alone | What it does |
|---|---|---|
| Prepare | `alembic upgrade head` | Creates any missing tables |
| Generate | `python -m data_pipeline.generate` | Writes synthetic customers, products, orders, order items, complaints and refunds to `data/raw/` |
| Check and load | `python -m data_pipeline.load` | Loads good rows, moves bad rows to `rejected_rows` with a reason, and prints a quality report |
| Summarise | `python -m data_pipeline.summaries` | Uses dbt to build late-delivery rate and refund rate by day and by delivery slot |

Start each command with `uv run`.

- The same `--seed` always gives the same files. Deliveries are late more often in
  evening slots, over long distances and for big orders.
- A few broken rows are added on purpose to test the quality checks. If more than
  10% of any table is bad, nothing is loaded.
- Logs are JSON, one object per line, with passwords hidden.
- [Airflow](docs/setup.md#9-schedule-the-pipeline-with-airflow) can run it every
  morning.

## Policy search

The AI will answer from the [store policies](policies/), so it must find the right
section even when customers use other words. On 24 questions that played no part in
choosing the model, the right section was in the top 5 results for 22, against 12
for ordinary word search.

```bash
uv run python -m groceryassist.policy_search "my eggs were smashed"
uv run python -m evals.policy_search  # measure it
```

It needs a [one-time setup](docs/setup.md#12-make-the-policies-searchable).

## Answers with sources

The AI answers only from the sections it finds, names the one it used, and says so
when no policy covers the question:

```bash
uv run python -m groceryassist.policy_answers "when will my refund arrive?"
uv run python -m evals.policy_answers final  # measure it
```

Final scores, on questions that played no part in writing the instructions. "Messy"
messages have a story around the question:

| Questions | Local `llama3.2:3b` | Groq `gpt-oss-120b` |
|---|---|---|
| Plain, covered by a policy | 11 of 12 | 12 of 12 |
| Plain, not covered | 12 of 12 | 12 of 12 |
| Messy, covered by a policy | 8 of 12 | 11 of 12 |
| Messy, not covered | 8 of 12 | 12 of 12 |

- Two of Groq's answers were first marked wrong because our marking did not accept
  "won't" as "not". We fixed the marking, and these scores include that.
- A source alone does not prove an answer is right: the local model once named the
  right source but stated the rule wrongly.
- Scores can move by a question between runs.
- With the local model, rewording the search and trying again made up more answers, so
  it is off: see [ADR 0004](docs/adr/0004-do-not-search-again-by-default.md).

## Order and product lookups

```bash
uv run python -m groceryassist.store orders --customer 135
uv run python -m groceryassist.store orders --customer 135 --order 5000
uv run python -m groceryassist.store products "oat milk"
```

These use the read-only database user. Someone else's order looks the same as one
that does not exist.

## The agent

It chooses which lookups a message needs, uses several if necessary, then answers:

```bash
uv run python -m groceryassist.agent --customer 135 "was my last order late?"
uv run python -m evals.agent final --model groq/openai/gpt-oss-120b --pause 20
```

- **It always stops:** after four rounds of lookups, it must answer.
- **It cannot switch customer:** the customer number comes from our code, and a tool
  call that tries to add one is refused.
- **It cannot change anything yet.** Refunds come next.

Final scores on 12 messages that played no part in writing the instructions:

| | Local `llama3.2:3b` | Groq `gpt-oss-120b` |
|---|---|---|
| Chose the right tools | 6 of 12 | 12 of 12 |
| Answer had the right facts | 5 of 12 | 12 of 12 |

Twelve messages is a small test, so this does not mean it is always right. The local
model is a last resort: it invented delivery times that are not in our policies.

**Known mistake:** asked about a late order from two months ago, Groq said a refund was
still possible. It read the late delivery policy but not the separate 48-hour limit. The
refund tool must check that limit in code, not leave it to the AI.

## Docs

- [Development setup](docs/setup.md)
- [Design doc](docs/design.md)
- [Architecture decisions](docs/adr/)
- [Store policies](policies/), made up for this project
- [Learning log](LEARNING.md)
- [Changelog](CHANGELOG.md)

All data in this project is synthetic.

## License

[MIT](LICENSE)
