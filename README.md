# GroceryAssist

An AI customer support agent for a **fictional** online grocery store.

**Status:** Phase 1 (data) is done: the [data pipeline](#data-pipeline) works. The
features below are planned, not built yet.

## Planned features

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

On 24 questions that played no part in writing the instructions, the small local
model (`llama3.2:3b`) scored:

| Questions | Right |
|---|---|
| Covered by a policy: right source and facts | 10 of 12 |
| Not covered: says there is no policy | 12 of 12 |

One of the two mistakes named the right source but stated the rule wrongly, so a
source alone does not prove an answer is right. Gemini and Groq are not measured yet.

Longer messages with a story around the question are harder: 8 of 12 covered and 8 of
12 not covered. We also built a version that rewords the search and tries again. It
made up more answers, so it is off: see
[ADR 0004](docs/adr/0004-do-not-search-again-by-default.md). Scores can move by a
question between runs.

## Order and product lookups

```bash
uv run python -m groceryassist.store orders --customer 135
uv run python -m groceryassist.store orders --customer 135 --order 5000
uv run python -m groceryassist.store products "oat milk"
```

These use the read-only database user. Someone else's order looks the same as one
that does not exist.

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
