# GroceryAssist

An AI customer support agent for a **fictional** online grocery store.

**Status:** Phase 1 (data). The features below are planned, not built yet.

## Planned features

- Answer policy questions and show the source
- Check orders, search products and change delivery slots
- Refund under $50 by the rules; $50 or more needs human approval
- Predict late deliveries and tag complaints
- Hand hard cases to a person

## Synthetic data

```bash
uv run python -m data_pipeline.generate
```

This writes customers, products, orders, order items, complaints and refunds to
`data/raw/`. The same `--seed` always gives the same files. Deliveries are late
more often in evening slots, over long distances and for big orders. A few
broken rows are added on purpose to test the quality checks; `--bad-rows 0`
turns them off.

With the [database running](docs/setup.md#8-start-the-database), check the files
and load them:

```bash
uv run python -m data_pipeline.load
```

Good rows go to the store tables. Bad rows go to `rejected_rows` with a reason,
and a quality report is printed. Each run replaces the previous data. If more
than 10% of any table is bad, nothing is loaded.

Then build the summary tables, including late-delivery rate and refund rate by
day and by delivery slot:

```bash
uv run --env-file .env dbt build --project-dir dbt --profiles-dir dbt
```

[Airflow](docs/setup.md#9-schedule-the-pipeline-with-airflow) can run all three
steps every morning.

## Docs

- [Development setup](docs/setup.md)
- [Design doc](docs/design.md)
- [Architecture decisions](docs/adr/)
- [Learning log](LEARNING.md)
- [Changelog](CHANGELOG.md)

All data in this project is synthetic.

## License

[MIT](LICENSE)
