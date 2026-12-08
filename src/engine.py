"""
Clarification engine: one structured LLM call per turn, a bounded clarification loop,
and a single automatic SQL repair when PostgreSQL reports a syntax or column error.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .executor import SQLExecutionError, UnsafeSQLError, run_readonly_query
from .llm import StructuredLLM, create_llm
from .models import ClarifyingQuestion, QueryAnalysis
from .schema import SchemaIntrospector

# matches ANCHOR_NOW in db/seed.py, so "last 30 days" is stable
REFERENCE_DATE = "2026-12-06"
# after this many answered rounds, the model must decide
MAX_CLARIFICATION_ROUNDS = 2
MAX_SQL_RETRIES = 1            # one repair attempt after a syntax or column error

SYSTEM_RULES = """You translate business questions about an e-commerce PostgreSQL database into SQL, or ask clarifying questions when the intent is ambiguous.

Choose exactly one status:
- "clear": the intent is unambiguous. Return sql_query as a single read-only SELECT or WITH statement in PostgreSQL dialect. In explanation, describe what the query computes and any default you assumed.
- "ambiguous": the question has two or more reasonable readings that would produce materially different answers. List them in ambiguities_detected and ask up to 3 clarifying_questions, each with 2 to 6 short, mutually exclusive suggested_options. Do not return sql_query.
- "out_of_scope": the schema cannot answer the question, or the user asks to modify data or the schema. Explain briefly in explanation. Do not return sql_query.

Guidelines:
- Use only tables and columns that appear in the schema. Never invent names.
- Read the column comments before deciding something is ambiguous. If a comment settles the meaning of a term, it is not ambiguous.
- Do not ask about anything the conversation transcript already answers.
- Ask only when the answer would change the SQL. Do not ask about formatting.
- For relative dates such as "last 30 days", use the reference date given below.
"""

FORCE_DECIDE = (
    "You have already asked the user for clarification. Do not ask any more questions. "
    "Choose the most reasonable interpretation, state every assumption in explanation, "
    'and return status "clear" with sql_query.'
)


@dataclass
class Conversation:
    """State for one user question, including any clarification answers so far."""

    question: str
    clarifications: list[tuple[str, str]] = field(default_factory=list)
    rounds: int = 0
    pending_questions: list[ClarifyingQuestion] = field(default_factory=list)


@dataclass
class Outcome:
    kind: str  # "clarify" | "result" | "out_of_scope" | "error"
    message: str = ""
    explanation: str = ""
    ambiguities: list[str] = field(default_factory=list)
    questions: list[ClarifyingQuestion] = field(default_factory=list)
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    sql_attempts: int = 0
    total_ms: float = 0.0
    db_ms: float = 0.0


class ClarificationEngine:
    def __init__(
        self,
        llm: StructuredLLM | None = None,
        schema_prompt: str | None = None,
        max_clarification_rounds: int = MAX_CLARIFICATION_ROUNDS,
        max_sql_retries: int = MAX_SQL_RETRIES,
    ):
        self.llm = llm or create_llm()
        self.schema_prompt = schema_prompt or SchemaIntrospector().introspect().to_prompt()
        self.max_clarification_rounds = max_clarification_rounds
        self.max_sql_retries = max_sql_retries

    # ----- public API ------------------------------------------------------

    def start(self, question: str) -> Conversation:
        question = (question or "").strip()
        if not question:
            raise ValueError("The question is empty.")
        return Conversation(question=question)

    def submit_answers(self, conv: Conversation, answers: list[str]) -> None:
        """Record answers to the questions in conv.pending_questions, in order."""
        if len(answers) != len(conv.pending_questions):
            raise ValueError(
                "One answer is required for each pending clarifying question.")
        for question, answer in zip(conv.pending_questions, answers):
            if answer.strip():
                conv.clarifications.append((question.question, answer.strip()))
        conv.pending_questions = []
        conv.rounds += 1

    def step(self, conv: Conversation) -> Outcome:
        """Advance the conversation by one turn: clarify, answer, or refuse."""
        t0 = time.perf_counter()
        outcome = self._decide(conv)
        outcome.total_ms = (time.perf_counter() - t0) * 1000
        return outcome

    def ask(self, question: str) -> Outcome:
        """Single-shot helper for scripts that cannot answer clarifying questions."""
        return self.step(self.start(question))

    # ----- internals -------------------------------------------------------

    def _decide(self, conv: Conversation) -> Outcome:
        force = conv.rounds >= self.max_clarification_rounds
        analysis = self._analyze(conv, force)

        if analysis.status == "out_of_scope":
            return Outcome(kind="out_of_scope", message=analysis.explanation,
                           explanation=analysis.explanation)

        if analysis.status == "ambiguous":
            if force:
                return Outcome(kind="error",
                               message="The question still could not be resolved. Please rephrase it.")
            conv.pending_questions = list(analysis.clarifying_questions)
            return Outcome(kind="clarify", explanation=analysis.explanation,
                           ambiguities=list(analysis.ambiguities_detected),
                           questions=list(analysis.clarifying_questions))

        return self._execute(conv, analysis)

    def _execute(self, conv: Conversation, analysis: QueryAnalysis) -> Outcome:
        sql = analysis.sql_query or ""
        attempts = 0
        db_ms = 0.0

        while True:
            attempts += 1
            try:
                result = run_readonly_query(sql)
                db_ms += result.elapsed_ms
                return Outcome(
                    kind="result",
                    explanation=analysis.explanation,
                    sql=result.sql,
                    columns=result.columns,
                    rows=result.rows,
                    truncated=result.truncated,
                    sql_attempts=attempts,
                    db_ms=db_ms,
                )
            except UnsafeSQLError as exc:
                return self._error(f"Blocked for safety: {exc}", sql, attempts, db_ms)
            except SQLExecutionError as exc:
                if not exc.retryable or attempts > self.max_sql_retries:
                    return self._error(
                        f"The query failed after {attempts} attempt(s): {exc}",
                        sql, attempts, db_ms,
                    )
                repaired = self._repair(conv, sql, str(exc))
                if repaired.status != "clear" or not repaired.sql_query:
                    return self._error(
                        f"The query failed and could not be repaired: {exc}",
                        sql, attempts, db_ms,
                    )
                analysis = repaired
                sql = repaired.sql_query

    def _analyze(self, conv: Conversation, force: bool) -> QueryAnalysis:
        return self.llm.generate(
            system=self._system_prompt(force),
            user=self._user_message(conv),
            schema=QueryAnalysis,
        )

    def _repair(self, conv: Conversation, failed_sql: str, db_error: str) -> QueryAnalysis:
        user = (
            f"{self._user_message(conv)}\n\n"
            "The previous SQL failed when PostgreSQL ran it.\n"
            f"SQL:\n{failed_sql}\n\n"
            f"PostgreSQL error:\n{db_error}\n\n"
            "Return status \"clear\" with one corrected read-only query. "
            "Use only names that appear in the schema."
        )
        return self.llm.generate(system=self._system_prompt(force=True), user=user,
                                 schema=QueryAnalysis)

    def _system_prompt(self, force: bool) -> str:
        parts = [SYSTEM_RULES, f"Reference date: {REFERENCE_DATE}"]
        if force:
            parts.append(FORCE_DECIDE)
        parts.append(self.schema_prompt)
        return "\n\n".join(parts)

    @staticmethod
    def _user_message(conv: Conversation) -> str:
        lines = [f"Original question: {conv.question}"]
        if conv.clarifications:
            lines.append("")
            lines.append("Clarifications the user already gave:")
            for question, answer in conv.clarifications:
                lines.append(f"- Q: {question}\n  A: {answer}")
        return "\n".join(lines)

    @staticmethod
    def _error(message: str, sql: str, attempts: int, db_ms: float) -> Outcome:
        return Outcome(kind="error", message=message, sql=sql or None,
                       sql_attempts=attempts, db_ms=db_ms)
