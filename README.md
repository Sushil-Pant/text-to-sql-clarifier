# Text-to-SQL with a Clarification Engine

A Text-to-SQL app that checks whether a question is ambiguous before it writes any SQL. It asks short clarifying questions, runs only read-only SQL, and is benchmarked on a 20-question suite. Runs entirely on free-tier LLM APIs and a local Docker PostgreSQL.

## What I Built

Most naive Text-to-SQL tools guess. Ask "Show me our top customers" and the model has to pick a metric (revenue or order count), a time window (all-time or last 30 days), and a status filter (which orders count as real). A naive tool makes all three choices silently and returns a confident table that answers a question the user never asked.

This project changes the order of operations:

1. **Inspect the real schema.** The introspector reads tables, keys, column comments, and sample rows from PostgreSQL, so the model sees the business definitions (for example, that `net_amount` is revenue after discounts and that `gross_amount` is not).
2. **Classify before generating.** Each turn returns one structured object with a status of `clear`, `ambiguous`, or `out_of_scope`. Pydantic validators reject inconsistent replies, such as a `clear` status with no SQL.
3. **Ask, then answer.** If the status is `ambiguous`, the user gets up to three multiple-choice questions. Their answers go back into the context. After two rounds the model must commit to an interpretation and state its assumptions.
4. **Execute safely.** Generated SQL passes an AST check (one `SELECT` or `WITH` statement only), runs in a read-only transaction with a 5-second timeout, and is capped at 200 rows. If PostgreSQL reports a syntax or column error, the engine makes one repair attempt with the error text.

## Architecture Diagram

```mermaid
flowchart LR
    U([User]) -->|question| CE[Clarification Engine<br/>Pydantic QueryAnalysis]
    CE -->|clarifying questions| U
    U -->|answers| CE
    CE -->|needs schema context| SI[Schema Introspector<br/>information_schema + pg_description]
    SI -->|schema prompt| CE
    CE -->|candidate SQL| SG[SQL Guardrails<br/>sqlglot AST + read-only session + timeout]
    SG -->|validated query| PG[(PostgreSQL)]
    PG -->|rows or error| SG
    SG -->|error for one repair| CE
    SG -->|rows| U
```

## Results

Single benchmark run with `eval/benchmark.py` on 20 test cases (10 unambiguous, 10 ambiguous). Full per-case output is in `eval/results.md`.

**Provider and model:** Gemini, `gemini-2.5-flash`
**Run date:** 2026-12-07
**API failures:** 0 of 20

| Metric | Result | How it is measured |
|---|---|---|
| SQL Execution Accuracy | 100.0% (10/10) | Unambiguous cases whose result matches the reference SQL |
| Ambiguity Detection Accuracy | 85.0% (17/20) | First-turn classification: ambiguous questions flagged, unambiguous questions not flagged |
| Overall Query Success Rate | 85.0% (17/20) | Correct unambiguous answers plus correctly flagged ambiguous questions |
| Average Response Time | 8421 ms (median 1977 ms) | Mean and median first-turn latency, LLM calls included |
| Test Cases Run | 20 (10 unambiguous, 10 ambiguous) | Entries in `eval/test_cases.json` |

### Known misses

The model answered three ambiguous questions directly instead of asking for clarification:

- **A02**: "What was our revenue last month?" The model chose between `gross_amount` and `net_amount` without asking.
- **A06**: "Show me the most recent orders." The model did not ask how many orders to show.
- **A09**: "Total sales by country for last year." The model chose a sales definition and a time range without asking.

The response time average is inflated by a few slow clarification turns during provider rate-limit retries. The median is the more representative figure.

## Quickstart

### Prerequisites
- Docker and Docker Compose
- Python 3.11 or newer
- A free API key from at least one provider: [Gemini](https://aistudio.google.com/apikey), [Groq](https://console.groq.com/keys), or [OpenAI](https://platform.openai.com/api-keys)

### 1. Start PostgreSQL and seed the data

```bash
docker compose up -d
docker compose logs seed     # expect: "Seeded: 300 customers, 60 products, 3000 orders ..."
```

The seed runs once, on first volume creation. To rebuild the database after changing `db/init.sql`, run `docker compose down -v` first.

### 2. Configure `.env`

```bash
cp .env.example .env
```

Edit `.env`:
- Set `LLM_PROVIDER` to `gemini`, `groq`, or `openai`.
- Add the matching API key.
- Keep `POSTGRES_HOST=localhost` for runs on your machine.

### 3. Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 4. Verify each layer

```bash
python -m src.schema             # prints the introspected schema with comments and samples
python -m src.llm                # health check against your LLM provider
python -m src.executor           # static guardrail self-test, no API key needed
```

### 5. Run the app

```bash
streamlit run app.py             # web UI
python cli.py                    # terminal UI
```

Try "Show me our top customers" first. It should ask about the ranking metric and the time window before it writes SQL.

### 6. Run the benchmark

```bash
python eval/benchmark.py --delay 3        # --delay spaces out requests for free-tier limits
```

Results are written to `eval/results.md` and `eval/results.json`. Paste the summary table into the Results section above.

Useful flags:
- `--only clear` runs only the 10 unambiguous cases, a cheaper check on SQL accuracy.
- `--only ambiguous` runs only the 10 ambiguous cases, a cheaper check on detection.

## Project Layout

```text
src/        config, DB connection, schema introspector, LLM client, Pydantic models,
            SQL guardrails, clarification engine
db/         init.sql (schema and column comments), seed.py (deterministic data)
eval/       test_cases.json, benchmark.py, generated results
app.py      Streamlit UI
cli.py      rich terminal UI
```

See `DECISIONS.md` for the reasoning behind the main design choices.