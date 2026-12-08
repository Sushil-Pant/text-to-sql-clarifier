# Engineering Decisions

Three choices shaped this project. For each one I describe the alternatives, why I chose what I did, and what it costs.

---

## 1. Pydantic-validated structured output instead of raw JSON or regex parsing

**Decision.** Every LLM turn must return one JSON object that validates against a Pydantic v2 model, `QueryAnalysis`. The model's JSON Schema is injected into the system prompt, and the reply is validated with `model_validate_json`. On a validation failure, the client sends the validation error back and retries once. Cross-field rules, such as "`clear` requires non-empty `sql_query`" and "`ambiguous` requires at least one question", are enforced by a model validator.

**Why.**
- Prompt-and-regex parsing fails in silent ways. A model that writes "Sure! Here's the JSON:" before the object, or returns a `status` of `"Clear"`, breaks the parser in a way that is hard to notice in tests.
- The validator turns the status rules into code. Without it, a `clear` reply with no SQL would pass a naive parser and fail later with a confusing error.
- Pydantic's error messages are specific enough to feed back to the model, so the one-retry path works.

**Trade-offs considered.**
- **Provider-native schema enforcement** (constrained decoding) would be stronger, because the model cannot emit invalid JSON at all. I did not use it as the main path because the free tiers I wanted to support (Gemini, Groq, OpenAI) differ in which schema features they accept. JSON mode plus client-side validation works the same way on all three.
- **Cost of this choice:** the guarantee is weaker. Valid JSON can still contain a wrong answer. A failed validation also costs a second API call and extra latency, and a free-tier rate limit can turn that into a failed turn.
- **What I accepted:** I treat validation as the safety net, not the proof of correctness. Correctness is measured by the benchmark's execution comparison.

---

## 2. Dynamic `information_schema` introspection instead of hardcoded DDL in the prompt

**Decision.** At startup, `SchemaIntrospector` reads tables, columns, types, nullability, primary and foreign keys, column comments from `pg_description`, and three sample rows per table. It renders a compact text schema and sends it with every request. A read-only session is used for all introspection queries.

**Why.**
- **The comments carry the business meaning.** The ambiguities this project is built around (`gross_amount` vs `net_amount`, `created_at` vs `shipped_at`, the meaning of each order status) are documented in `COMMENT ON COLUMN`. Reading them from the database means the prompt cannot drift from the schema, and the model gets the definitions the database owner wrote.
- **A schema change is a database change, not a code change.** Adding a table or column only requires updating `init.sql`. The prompt rebuilds at startup.
- **Sample rows show the data shape.** For example, the model sees that `status` is lowercase and that `country` holds two-letter codes. That reduces wrong string literals in filters.

**Trade-offs considered.**
- **Hardcoded DDL in the system prompt** is simpler and predictable, and the prompt is fixed, so it can be tuned once and cached. I rejected it because the schema and the prompt would have to be kept in sync by hand, and the comments would live in two places.
- **Cost of introspection:** the prompt grows with the schema. This is fine for six tables. With 200 tables it would need table selection (retrieving only relevant tables) before the LLM call.
- **Sample rows are a privacy risk.** In a real deployment, sample values could expose personal data to a third-party LLM. The demo data is synthetic, but the design should be revisited before pointing it at production data. `MAX_SAMPLE_VALUE_CHARS` limits how much of each value is sent.
- **Comment quality is now a dependency.** A bad comment leads to a bad answer, and the code cannot detect that. I accepted this because the alternative is a prompt that cannot see the definitions at all.

---

## 3. Single-call classification and SQL generation instead of a multi-agent chain

**Decision.** One LLM call per turn decides the status, and if the status is `clear`, writes the SQL in the same response. The only extra call is the one-shot repair after a PostgreSQL syntax or column error. The clarification loop reuses the same call with the answers added to the context.

**Why.**
- **Latency.** A chain of a classifier, a query writer, and a critic would make at least three sequential calls per question. Each call adds network time on a free tier, and the benchmark measures this directly.
- **Cost and rate limits.** Free-tier requests per minute are the binding constraint, not money. One call per turn leaves room for the clarification loop and the benchmark to run.
- **Shared context.** The model decides whether a question is ambiguous with the schema and the SQL it would write in view. A separate classifier would decide without knowing what the query would need, which can cause it to flag questions that a reasonable query would answer, or let through questions that need clarification.

**Trade-offs considered.**
- **Multi-agent chain** (classifier, then SQL writer, then reviewer) would allow each step to use a smaller prompt, be tested on its own, and run a separate check on the SQL. I did not choose it for this version because of latency and rate limits. It is the right next step if the single-call accuracy shows a specific weak point, such as strong detection with poor SQL.
- **Cost of this choice:** one prompt does two jobs. A model that rates a question as `clear` has no second opinion on its SQL, so a wrong query can reach the user. The guardrails catch unsafe and syntactically broken SQL, but not SQL that runs and returns the wrong numbers.
- **How I check it:** the benchmark separates these failure modes. Ambiguity Detection Accuracy measures the classification, and SQL Execution Accuracy measures the query. If the first is high and the second is low, the multi-agent split becomes the obvious experiment.