"""Answering a waiting session from matters: the dialog read off its terminal's screen,
keys typed only into the pane that still runs it, and only when the screen is what the
page showed; and the page and the rail that show what waits on you."""

import json
import re
import subprocess
from html import unescape
from typing import Any

import pytest

from matters.rex import RexTerminal
from matters.sources.claude_code import ClaudeCode
from matters.terminal import (
    ENTER,
    PASTE_END,
    PASTE_START,
    AnswerError,
    Answering,
    Dialog,
    Option,
    Pane,
    clean,
    typed_in_prompt,
)
from matters.waiting import Running
from matters.web.app import Viewer, _from_page
from tests.fakes import FIXTURES, FakePresence, FakeTerminal

PANE = Pane("block:1", "session:1", 42)
PERMISSION = """
⏺ Bash(rm -rf build/)

 Bash command

   rm -rf build/
   Remove the build output

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again for rm commands in /tmp/flows
   3. No, and tell Claude what to do differently (esc)
"""
PICKED_2 = PERMISSION.replace(" ❯ 1. Yes", "   1. Yes").replace("   2. Yes,", " ❯ 2. Yes,")
PROMPT = """⏺ Done: the tests pass.

────────────────────────────────────────────────
❯\xa0{typed}
────────────────────────────────────────────────
  ? for shortcuts
"""
ANSWER_WITH_A_LIST = """⏺ Three steps:
  1. Read the file
  2. Change it
  3. Run the tests
"""


def answering(*screens: str, status: str = "waiting", **panes: Pane) -> Answering:
    terminal = FakeTerminal({42: PANE} | {int(k[1:]): v for k, v in panes.items()}, *screens)
    presence = FakePresence(Running("s6", 42, status))
    return Answering(terminal, presence, pause=0, sleep=lambda _: None)


def typed(answer: Answering) -> list[str]:
    assert isinstance(answer.terminal, FakeTerminal)
    return answer.terminal.typed


def test_a_dialog_is_read_off_the_screen_with_the_option_under_the_cursor() -> None:
    dialog = Dialog.read(PERMISSION)
    assert dialog is not None and dialog.title == "Do you want to proceed?"
    assert dialog.options[0] == Option(1, "Yes", chosen=True)
    assert dialog.options[2].label == "No, and tell Claude what to do differently (esc)"
    moved = Dialog.read(PICKED_2)
    assert moved is not None and dialog.same_as(moved)
    assert moved.chosen is not None and moved.chosen.number == 2


def test_a_numbered_list_in_an_answer_is_not_a_dialog() -> None:
    assert Dialog.read(ANSWER_WITH_A_LIST) is None
    assert Dialog.read(PROMPT.format(typed="")) is None
    two_cursors = PERMISSION.replace("   2. Yes,", " ❯ 2. Yes,")
    assert Dialog.read(two_cursors) is None


def test_the_prompt_box_is_read_as_what_is_typed_in_it() -> None:
    assert typed_in_prompt(PROMPT.format(typed="")) == ""
    assert typed_in_prompt(PROMPT.format(typed="half a thought")) == "half a thought"
    assert typed_in_prompt(PERMISSION) is None


def test_choosing_presses_the_number_then_enter_once_the_screen_shows_it_chosen() -> None:
    answer = answering(PERMISSION, PICKED_2, "⏺ Running…")
    assert answer.choose("s6", 2, "Yes, and don't ask again for rm commands in /tmp/flows")
    assert typed(answer) == ["2", ENTER]


def test_a_dialog_that_takes_the_number_alone_gets_no_enter() -> None:
    answer = answering(PERMISSION, "⏺ Running…")
    answer.choose("s6", 1, "Yes")
    assert typed(answer) == ["1"]


def test_a_dialog_that_changed_since_the_page_was_drawn_is_left_alone() -> None:
    answer = answering(PERMISSION)
    with pytest.raises(AnswerError, match="changed"):
        answer.choose("s6", 2, "Yes, and don't ask again for git commands")
    with pytest.raises(AnswerError, match="No dialog"):
        answering(PROMPT.format(typed="")).choose("s6", 1, "Yes")
    assert typed(answer) == []


def test_a_key_that_shows_no_effect_is_not_followed_by_enter() -> None:
    answer = answering(PERMISSION)  # pressing 2 changes nothing on screen
    with pytest.raises(AnswerError, match="didn't show"):
        answer.choose("s6", 2, "Yes, and don't ask again for rm commands in /tmp/flows")
    assert typed(answer) == ["2"]


def test_nothing_is_typed_into_a_pane_that_no_longer_runs_the_session() -> None:
    class Moved(FakeTerminal):
        looks = 0

        def pane_of(self, pid: int) -> Pane | None:
            self.looks += 1
            return PANE if self.looks == 1 else None  # gone by the time keys would go

    moved = Moved({42: PANE}, PERMISSION)
    answer = Answering(moved, FakePresence(Running("s6", 42, "waiting")), pause=0)
    with pytest.raises(AnswerError, match="no longer runs"):
        answer.choose("s6", 1, "Yes")
    assert moved.typed == []


def test_your_next_ask_is_typed_and_sent_when_the_prompt_box_is_empty() -> None:
    answer = answering(PROMPT.format(typed=""), status="idle")
    assert answer.ask("s6", "  run the tests again \x1b[201~\x07 ") == "Sent."
    assert typed(answer) == ["run the tests again [201~", ENTER]


def test_several_lines_are_pasted_so_newlines_dont_send_early() -> None:
    answer = answering(PROMPT.format(typed=""), status="idle")
    answer.ask("s6", "first\r\nsecond")
    assert typed(answer) == [f"{PASTE_START}first\nsecond{PASTE_END}", ENTER]


@pytest.mark.parametrize(
    ("screen", "status", "why"),
    [
        (PROMPT.format(typed="half a thought"), "idle", "already typed"),
        (PROMPT.format(typed=""), "busy", "isn't waiting"),
        (PERMISSION, "idle", "dialog is open"),
        ("no prompt box here", "idle", "isn't on screen"),
    ],
)
def test_an_ask_is_refused_unless_the_session_is_ready_for_it(
    screen: str, status: str, why: str
) -> None:
    answer = answering(screen, status=status)
    with pytest.raises(AnswerError, match=why):
        answer.ask("s6", "hello")
    assert typed(answer) == []


def test_answers_need_a_running_session_in_a_pane_matters_can_find() -> None:
    with pytest.raises(AnswerError, match="isn't running"):
        Answering(FakeTerminal({}), FakePresence()).ask("s6", "hi")
    with pytest.raises(AnswerError, match="can't reach"):
        Answering(FakeTerminal({}, available=False), FakePresence(Running("s6", 42, "idle"))).ask(
            "s6", "hi"
        )
    with pytest.raises(AnswerError, match="doesn't run in a Rex pane"):
        Answering(FakeTerminal({}), FakePresence(Running("s6", 42, "idle"))).ask("s6", "hi")


def test_typed_words_lose_every_control_character() -> None:
    assert clean("a\x1b[31mb\x9bc\u2028d\te\nf\x00") == "a[31mbcd\te\nf"


# Rex, through its command line


def rex(answers: dict[str, Any]) -> tuple[RexTerminal, list[list[str]]]:
    """A Rex whose command line answers by method (or command), and the calls it got."""
    calls: list[list[str]] = []

    def run(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[1] == "api":
            asked = json.loads(args[6])
            key = f"{asked['block_id']}:{asked['method']}"
        else:
            key = " ".join(args[1:3])
        return subprocess.CompletedProcess(args, 0, json.dumps(answers.get(key, {})), "")

    return RexTerminal(rex="/bin/rex", run=run), calls


REX = {
    "ls --json": {"sessions": [{"session_id": "session:1"}]},
    "block ls": {
        "blocks": [
            {"block_id": "block:0", "creator_name": "com.superlogical.notes"},
            {"block_id": "block:9", "creator_name": "com.superlogical.terminal"},
            {"block_id": "block:1", "creator_name": "com.superlogical.terminal"},
        ]
    },
    "block:9:process": {"foreground": {"pid": 7}},
    "block:1:process": {"foreground": {"pid": 42}},
    "block:1:format": {"content": "the screen"},
}


def test_rex_finds_the_pane_a_process_runs_in_and_reads_its_screen() -> None:
    terminal, calls = rex(REX)
    pane = terminal.pane_of(42)
    assert pane == Pane("block:1", "session:1", 42)
    assert terminal.screen(pane) == "the screen"
    assert all(call[-1] == "--autostart=false" for call in calls)  # never starts Rex
    assert not any("block:0" in " ".join(call) for call in calls)  # only terminal panes


def test_rex_checks_a_pane_it_found_before_using_it_again() -> None:
    terminal, calls = rex(REX)
    terminal.pane_of(42)
    before = len(calls)
    assert terminal.pane_of(42) is not None and len(calls) == before + 1  # one look
    terminal, calls = rex(REX | {"block:1:process": {"foreground": {"pid": 99}}})
    assert terminal.pane_of(42) is None  # the session ended: a shell runs there now


def test_rex_types_as_the_keyboard_would() -> None:
    terminal, calls = rex(REX)
    terminal.type(Pane("block:1", "session:1", 42), "2")
    (call,) = calls
    asked = json.loads(call[6])
    assert (asked["method"], asked["args"]) == ("write", {"data": "2"})


def test_rex_failing_is_an_answer_error() -> None:
    def refuse(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "no such block")

    with pytest.raises(AnswerError, match="no such block"):
        RexTerminal(rex="/bin/rex", run=refuse).type(PANE, "1")
    assert RexTerminal(rex="/bin/rex", run=refuse).pane_of(42) is None  # Rex isn't running


def test_a_terminal_that_fails_while_looking_reads_as_one_out_of_reach() -> None:
    class Broken(FakeTerminal):
        def screen(self, pane: Pane) -> str:
            raise AnswerError("Rex didn't answer")

    answer = Answering(Broken({42: PANE}), FakePresence(Running("s6", 42, "idle")))
    look = answer.look("s6")
    assert look is not None and look.pane is None and not look.can_ask


# On the pages


ROOT = FIXTURES / "claude-workflows"


def viewer(*screens: str, status: str = "waiting", terminal: bool = True) -> Viewer:
    presence = FakePresence(Running("s6", 42, status, "input needed", name="flows-a1"))
    panes = FakeTerminal({42: PANE}, *screens, available=terminal)
    return Viewer([ClaudeCode(root=ROOT)], presence=presence, terminal=panes)


def text(html: str) -> str:
    return unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


def test_the_rail_lists_what_waits_on_you_and_marks_its_row() -> None:
    html = viewer(PERMISSION).route("/s/s6", "").body
    inbox = re.search(r'<section class="inbox".*?</section>', html, re.S)
    assert inbox is not None
    assert 'href="/s/s6#waiting"' in inbox.group(0)
    assert "Waiting for you 1 flows-a1 input needed" in text(inbox.group(0))
    assert '<i class="wait">waiting</i>' in html


def test_nothing_waits_when_nothing_runs() -> None:
    html = Viewer([ClaudeCode(root=ROOT)]).route("/s/s6", "").body
    assert 'class="inbox"' not in html and 'id="waiting"' not in html


def test_the_page_mirrors_the_dialog_with_a_button_per_option() -> None:
    html = viewer(PERMISSION).route("/s/s6", "").body
    banner = re.search(r'<section class="waiting wait-dialog".*?</section>', html, re.S)
    assert banner is not None
    form = banner.group(0)
    assert 'action="/s/s6/answer"' in form and "Do you want to proceed?" in form
    assert form.count('name="choose"') == 3
    assert 'name="label-3" value="No, and tell Claude what to do differently (esc)"' in form


def test_an_idle_session_offers_a_box_for_your_next_ask() -> None:
    html = viewer(PROMPT.format(typed=""), status="idle").route("/s/s6", "").body
    assert '<section class="waiting wait-turn"' in html
    assert '<textarea id="words" name="words"' in html
    busy_box = viewer(PROMPT.format(typed="half"), status="idle").route("/s/s6", "").body
    assert 'name="words"' not in busy_box and "prompt box isn\u2019t empty" in text(busy_box)


def test_without_a_terminal_to_reach_the_page_says_where_to_answer() -> None:
    html = viewer(PERMISSION, terminal=False).route("/s/s6", "").body
    assert "Answer it in its terminal." in text(html) and 'name="choose"' not in html


def test_an_answer_types_the_choice_and_comes_back_saying_so() -> None:
    app = viewer(PERMISSION, "⏺ Running…")
    form = {"choose": ["1"], "label-1": ["Yes"]}
    response = app.route("/s/s6/answer", "", "POST", form, from_page=True)
    assert response.status == "303 See Other"
    (location,) = [v for k, v in response.headers if k == "Location"]
    assert location.startswith("/s/s6?answered=") and location.endswith("#answered")
    assert isinstance(app.terminal, FakeTerminal) and app.terminal.typed == ["1"]
    path, query = location.split("#")[0].split("?")
    shown = app.route(path, query).body
    assert '<p class="answer-note done" id="answered" role="status">Chose “Yes”.</p>' in shown
    assert 'id="answered"' not in app.route(path, query).body  # once


def test_a_refused_answer_comes_back_with_why() -> None:
    app = viewer(PERMISSION)
    form = {"choose": ["2"], "label-2": ["Something else"]}
    location = dict(app.route("/s/s6/answer", "", "POST", form, from_page=True).headers)["Location"]
    path, query = location.split("#")[0].split("?")
    assert 'class="answer-note failed"' in app.route(path, query).body
    assert isinstance(app.terminal, FakeTerminal) and app.terminal.typed == []


def test_only_this_viewer_s_own_pages_can_answer() -> None:
    app = viewer(PERMISSION)
    form = {"choose": ["1"], "label-1": ["Yes"]}
    assert app.route("/s/s6/answer", "", "POST", form).status == "403 Forbidden"
    assert app.route("/s/s6/answer", "").status == "404 Not Found"  # never on a GET
    assert isinstance(app.terminal, FakeTerminal) and app.terminal.typed == []


def test_a_page_vouches_for_a_post_only_with_the_browser_s_word() -> None:
    def environ(**headers: str) -> Any:
        return {"HTTP_HOST": "127.0.0.1:8765", **headers}

    assert _from_page(environ(HTTP_SEC_FETCH_SITE="same-origin"))
    assert not _from_page(environ(HTTP_SEC_FETCH_SITE="cross-site"))
    assert not _from_page(environ(HTTP_SEC_FETCH_SITE="none"))  # typed in the address bar
    assert _from_page(environ(HTTP_ORIGIN="http://127.0.0.1:8765"))
    assert not _from_page(environ(HTTP_ORIGIN="http://evil.test"))
    assert not _from_page(environ())  # a script that says nothing
