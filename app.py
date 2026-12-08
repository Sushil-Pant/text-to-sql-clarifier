import os

import pandas as pd
import streamlit as st

# Copy Streamlit Cloud secrets into environment variables before src/ is imported.
# Locally there is no secrets file, so this is skipped and .env is used instead.
try:
    for key, value in st.secrets.items():
        os.environ.setdefault(key, str(value))
except Exception:
    pass

from src.config import ConfigError  # noqa: E402
from src.engine import ClarificationEngine, Outcome  # noqa: E402

st.set_page_config(page_title="Text-to-SQL Clarifier", layout="wide")
st.title("Text-to-SQL with a Clarification Engine")
st.caption("Ambiguous questions get clarified before any SQL runs.")


@st.cache_resource(show_spinner="Connecting and introspecting the schema...")
def get_engine() -> ClarificationEngine:
    return ClarificationEngine()


try:
    engine = get_engine()
except ConfigError as exc:
    st.error(str(exc))
    st.stop()
except Exception as exc:
    st.error(f"Could not start the engine: {type(exc).__name__}: {exc}")
    st.stop()

state = st.session_state
state.setdefault("conv", None)
state.setdefault("outcome", None)
state.setdefault("turn", 0)


def advance(conv) -> None:
    """Run one engine step and store the outcome. Errors become UI messages."""
    try:
        with st.spinner("Thinking..."):
            state.outcome = engine.step(conv)
    except Exception as exc:
        state.outcome = Outcome(
            kind="error", message=f"{type(exc).__name__}: {exc}")
    state.turn += 1


# ----- input ---------------------------------------------------------------

with st.form("ask"):
    question = st.text_input("Ask a question about the shop data",
                             placeholder="Show me our top customers")
    if st.form_submit_button("Ask") and question.strip():
        state.conv = engine.start(question)
        advance(state.conv)
        st.rerun()

if state.conv is None:
    st.stop()

outcome: Outcome | None = state.outcome

# ----- clarification round -------------------------------------------------

if outcome and outcome.kind == "clarify":
    st.info("I need a few details before I can write the query.")
    if outcome.ambiguities:
        for item in outcome.ambiguities:
            st.write(f"- {item}")

    with st.form(f"clarify_{state.turn}"):
        answers: list[str] = []
        for i, q in enumerate(outcome.questions):
            options = list(q.suggested_options) + ["Other (type my own)"]
            choice = st.radio(q.question, options,
                              key=f"choice_{state.turn}_{i}")
            if choice.startswith("Other"):
                answers.append(st.text_input(
                    "Your answer", key=f"other_{state.turn}_{i}"))
            else:
                answers.append(choice)

        if st.form_submit_button("Continue"):
            if any(not a.strip() for a in answers):
                st.warning("Please fill in every 'Other' answer.")
            else:
                engine.submit_answers(state.conv, answers)
                advance(state.conv)
                st.rerun()
    st.stop()

# ----- final outcome -------------------------------------------------------

if outcome is None:
    st.stop()

if outcome.kind == "result":
    st.subheader("Result")
    if outcome.explanation:
        st.write(outcome.explanation)
    st.code(outcome.sql or "", language="sql")
    df = pd.DataFrame(outcome.rows, columns=outcome.columns)
    st.dataframe(df)
    note = (f"{len(outcome.rows)} row(s) shown"
            + (" (truncated)" if outcome.truncated else "")
            + f" | {outcome.total_ms:.0f} ms total | {outcome.db_ms:.0f} ms in DB"
            + f" | SQL attempts: {outcome.sql_attempts}")
    st.caption(note)
elif outcome.kind == "out_of_scope":
    st.warning(outcome.message)
else:
    st.error(outcome.message)
    if outcome.sql:
        st.code(outcome.sql, language="sql")

if st.button("Start over"):
    state.conv = None
    state.outcome = None
    st.rerun()
