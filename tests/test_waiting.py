"""What waits on you: which sessions run now (from `claude agents --json`), and, from the
journal, on what each waits: a question, a permission, a dialog, or your next ask."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from matters.session import Entry, Session, SourceRef, ToolCall
from matters.sources.claude_live import ClaudeAgents
from matters.waiting import Question, Running, Waiting, target_of, waiting_in

ASKED = {
    "questions": [
        {
            "question": "Which database should the cache use?",
            "header": "Cache",
            "options": [
                {"label": "SQLite", "description": "one file, no server"},
                {"label": "Redis"},
            ],
        },
        {"question": "Ship it today?", "multiSelect": True, "options": [{"label": "Yes"}]},
    ]
}


def step(name: str, given: dict[str, Any], result: str | None = None) -> Entry:
    return Entry("tool", "", SourceRef(Path("x"), 1), tool=ToolCall(name, given, result))


def stopped_at(*steps: Entry, sid: str = "s", ended: str | None = None) -> Session:
    ask = Entry("ask", "go", SourceRef(Path("x"), 1))
    return Session(sid, "claude", Path("/p"), (ask, *steps), ended_at=ended)


def running(status: str, sid: str = "s", **more: str) -> Running:
    return Running(sid, 42, status, **more)


def test_a_busy_session_or_one_not_running_waits_on_nobody() -> None:
    session = stopped_at(step("AskUserQuestion", ASKED))
    assert Waiting.of(session, running("busy")) is None
    assert Waiting.of(session, None) is None


def test_a_question_waits_with_its_options() -> None:
    found = Waiting.of(stopped_at(step("AskUserQuestion", ASKED)), running("waiting"))
    assert found is not None and found.kind == "question" and found.is_dialog
    first, second = found.questions
    assert first == Question(
        "Which database should the cache use?",
        "Cache",
        (("SQLite", "one file, no server"), ("Redis", "")),
    )
    assert second.multiple and found.headline == "2 questions"


def test_a_call_with_nothing_back_is_a_permission_while_a_dialog_is_open() -> None:
    session = stopped_at(step("Bash", {"command": "rm -rf build/"}))
    found = Waiting.of(session, running("waiting"))
    assert found is not None and found.kind == "permission"
    assert (found.tool, found.target, found.headline) == (
        "Bash",
        "rm -rf build/",
        "permission: Bash",
    )


def test_a_dialog_the_journal_cant_explain_says_what_claude_code_says() -> None:
    session = stopped_at(step("Read", {"file_path": "/p/a.py"}, "ok"))
    found = Waiting.of(session, running("waiting", waiting_for="sandbox request"))
    assert found is not None and (found.kind, found.headline) == ("dialog", "sandbox request")


def test_an_idle_session_waits_for_your_next_ask() -> None:
    found = Waiting.of(stopped_at(step("Read", {"file_path": "/a"}, "ok")), running("idle"))
    assert found is not None and (found.kind, found.headline, found.is_dialog) == (
        "turn",
        "your turn",
        False,
    )


def test_open_dialogs_come_first_then_finished_turns_newest_first() -> None:
    old_turn = stopped_at(step("Read", {}, "ok"), sid="a", ended="2026-12-01T09:00:00Z")
    new_turn = stopped_at(step("Read", {}, "ok"), sid="b", ended="2026-12-01T10:00:00Z")
    dialog = stopped_at(step("Bash", {"command": "ls"}), sid="c", ended="2026-12-01T08:00:00Z")
    busy = stopped_at(sid="d")
    now = {
        "a": running("idle", "a"),
        "b": running("idle", "b"),
        "c": running("waiting", "c"),
        "d": running("busy", "d"),
    }
    order = [w.session.id for w in waiting_in([old_turn, new_turn, dialog, busy], now)]
    assert order == ["c", "b", "a"]


def test_a_call_is_named_by_what_it_acts_on() -> None:
    assert target_of(ToolCall("Read", {"file_path": "/p/a.py"})) == "/p/a.py"
    assert target_of(ToolCall("WebFetch", {"url": "https://x.test"})) == "https://x.test"
    assert target_of(ToolCall("Task", {"description": "look"})) == "look"


def listed(stdout: str, code: int = 0) -> Any:
    calls: list[list[str]] = []

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, code, stdout, "")

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_claude_agents_lists_the_sessions_that_run_now() -> None:
    out = json.dumps(
        [
            {"pid": 7, "sessionId": "s1", "status": "waiting", "waitingFor": "input needed",
             "needs": "choose: allow or deny", "name": "cv"},
            {"pid": 8, "sessionId": "s2", "status": "idle"},
            {"pid": "x", "sessionId": "bad"},
            {"pid": True, "sessionId": "bool"},
            "junk",
        ]
    )  # fmt: skip
    run = listed(out)
    found = ClaudeAgents(claude="/bin/claude", run=run).running()
    assert found == {
        "s1": Running("s1", 7, "waiting", "input needed", "choose: allow or deny", "cv"),
        "s2": Running("s2", 8, "idle"),
    }
    assert run.calls == [["/bin/claude", "agents", "--json"]]


def test_claude_agents_keeps_its_answer_a_moment_and_forgets_it_on_request() -> None:
    run, now = listed("[]"), [0.0]
    agents = ClaudeAgents(claude="/bin/claude", run=run, clock=lambda: now[0])
    agents.running()
    now[0] = 1.0
    agents.running()  # a second later: kept
    assert len(run.calls) == 1
    now[0] = 5.0
    agents.running()  # seconds later: asked again
    agents.forget()
    agents.running()  # told to forget: asked again at once
    assert len(run.calls) == 3


def test_claude_agents_that_fail_or_are_missing_mean_nothing_runs() -> None:
    assert ClaudeAgents(claude="/bin/claude", run=listed("not json")).running() == {}
    assert ClaudeAgents(claude="/bin/claude", run=listed("[]", code=1)).running() == {}

    def broken(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(args, 5)

    assert ClaudeAgents(claude="/bin/claude", run=broken).running() == {}
    agents = ClaudeAgents(run=listed("[]"))
    agents.claude = None  # not installed
    assert agents.running() == {}


def test_the_inbox_names_a_few_and_counts_the_rest() -> None:
    from matters.web.frame import INBOX_ROWS, inbox

    sessions = [stopped_at(sid=f"s{n}") for n in range(INBOX_ROWS + 3)]
    found = waiting_in(sessions, {s.id: running("idle", s.id) for s in sessions})
    html = inbox(found)
    assert html.count("<li ") == INBOX_ROWS and "and 3 more" in html
    # A kind is never a bare class: "turn" is also every turn on the page, styled and
    # stepped through by j and k.
    classes = {c for names in re.findall(r'class="([^"]*)"', html) for c in names.split()}
    assert not classes & {"turn", "question", "permission", "dialog"}
    asking = stopped_at(step("Bash", {"command": "ls"}), sid="q")
    mixed = waiting_in(
        [asking, *sessions[:2]],
        {"q": running("waiting", "q")} | {s.id: running("idle", s.id) for s in sessions[:2]},
    )
    assert ">1 of 3</span>" in inbox(mixed)
