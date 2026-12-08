from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ClarifyingQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        min_length=3, description="One concise question for the user.")
    suggested_options: list[str] = Field(
        min_length=2,
        max_length=6,
        description="Short, mutually exclusive answer options.",
    )


class QueryAnalysis(BaseModel):
    """The single structured response the LLM must return for every user turn."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["clear", "ambiguous", "out_of_scope"]
    ambiguities_detected: list[str] = Field(default_factory=list)
    clarifying_questions: list[ClarifyingQuestion] = Field(
        default_factory=list)
    sql_query: str | None = Field(
        default=None,
        description="A single read-only SELECT or WITH statement. Only when status is 'clear'.",
    )
    explanation: str = Field(min_length=1)

    @model_validator(mode="after")
    def _enforce_status_consistency(self) -> "QueryAnalysis":
        sql = (self.sql_query or "").strip()

        if self.status == "clear":
            if not sql:
                raise ValueError(
                    "status='clear' requires a non-empty sql_query.")
            self.sql_query = sql
            self.clarifying_questions = []

        elif self.status == "ambiguous":
            if not self.clarifying_questions:
                raise ValueError(
                    "status='ambiguous' requires at least one clarifying_question.")
            self.sql_query = None

        else:  # out_of_scope
            self.sql_query = None
            self.clarifying_questions = []

        return self
