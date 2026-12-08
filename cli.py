"""Interactive terminal client. Run with: python cli.py"""
from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
from rich.syntax import Syntax
from rich.table import Table

from src.config import ConfigError
from src.engine import ClarificationEngine, Conversation, Outcome

console = Console()
MAX_DISPLAY_ROWS = 20
EXIT_WORDS = {"exit", "quit", "q"}


def _fmt(value) -> str:
    return "NULL" if value is None else str(value)


def run_step(engine: ClarificationEngine, conv: Conversation) -> Outcome:
    with console.status("[cyan]Thinking...[/cyan]"):
        try:
            return engine.step(conv)
        except Exception as exc:
            return Outcome(kind="error", message=f"{type(exc).__name__}: {exc}")


def ask_clarifications(engine: ClarificationEngine, conv: Conversation, outcome: Outcome) -> None:
    console.print(Panel("I need a few details before I can write the query.",
                        border_style="yellow"))
    for item in outcome.ambiguities:
        console.print(f"  • {item}")

    answers: list[str] = []
    for i, q in enumerate(outcome.questions, start=1):
        console.print(f"\n[bold]{i}. {q.question}[/bold]")
        options = list(q.suggested_options)
        for j, option in enumerate(options, start=1):
            console.print(f"   {j}) {option}")
        other_index = len(options) + 1
        console.print(f"   {other_index}) Other (type my own)")

        choices = [str(n) for n in range(1, other_index + 1)]
        pick = int(Prompt.ask("   Choose", choices=choices, default="1"))

        if pick == other_index:
            answer = ""
            while not answer:
                answer = Prompt.ask("   Your answer").strip()
        else:
            answer = options[pick - 1]
        answers.append(answer)

    engine.submit_answers(conv, answers)


def render_outcome(outcome: Outcome) -> None:
    if outcome.kind == "result":
        console.print(Syntax(outcome.sql or "", "sql",
                      theme="ansi_dark", word_wrap=True))
        table = Table(show_header=True, header_style="bold cyan")
        for col in outcome.columns:
            table.add_column(str(col))
        for row in outcome.rows[:MAX_DISPLAY_ROWS]:
            table.add_row(*[_fmt(v) for v in row])
        console.print(table)

        hidden = len(outcome.rows) - MAX_DISPLAY_ROWS
        notes = []
        if hidden > 0:
            notes.append(f"{hidden} more row(s) not shown")
        if outcome.truncated:
            notes.append("result truncated at the row cap")
        notes.append(f"{outcome.total_ms:.0f} ms total")
        notes.append(f"{outcome.db_ms:.0f} ms in DB")
        notes.append(f"SQL attempts: {outcome.sql_attempts}")
        console.print(f"[dim]{' | '.join(notes)}[/dim]")
        if outcome.explanation:
            console.print(f"[dim]{outcome.explanation}[/dim]")
    elif outcome.kind == "out_of_scope":
        console.print(
            Panel(outcome.message, title="Out of scope", border_style="yellow"))
    else:
        console.print(
            Panel(outcome.message, title="Error", border_style="red"))
        if outcome.sql:
            console.print(Syntax(outcome.sql, "sql",
                          theme="ansi_dark", word_wrap=True))


def main() -> None:
    try:
        engine = ClarificationEngine()
    except ConfigError as exc:
        console.print(f"[red]Configuration error:[/red] {exc}")
        raise SystemExit(1)
    except Exception as exc:
        console.print(
            f"[red]Could not start:[/red] {type(exc).__name__}: {exc}")
        raise SystemExit(1)

    console.print(Panel("Ask a question about the shop data. Type 'exit' to quit.",
                        title="Text-to-SQL Clarifier", border_style="cyan"))

    while True:
        try:
            raw = console.input(
                "[bold magenta]question>[/bold magenta] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            break

        if not raw:
            continue
        if raw.lower() in EXIT_WORDS:
            break

        conv = engine.start(raw)
        outcome = run_step(engine, conv)
        while outcome.kind == "clarify":
            ask_clarifications(engine, conv, outcome)
            outcome = run_step(engine, conv)
        render_outcome(outcome)
        console.print()


if __name__ == "__main__":
    main()
