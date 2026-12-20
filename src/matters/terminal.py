"""Answering a session from here, by typing into the terminal it runs in, as you would.

A session that waits on you waits in a terminal. matters doesn't speak to Claude Code:
it finds the pane whose foreground process is that session, reads its screen, and types
there. For a dialog, it presses the number of the option you picked, then Enter once
the screen shows that option chosen; for your next ask, it types your words and Enter.
Before every keystroke it checks the pane still runs that session, so nothing is ever
typed into a shell, and it refuses when the screen isn't what the page showed you.

Role: Terminal
    name: str
    available() -> bool
    pane_of(pid) -> Pane | None     the pane whose foreground process is pid
    screen(pane) -> str             what the pane shows, as text
    type(pane, keys) -> None        type as if at the keyboard
"""

import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from matters.errors import MattersError
from matters.waiting import Presence, Running

MAX_WORDS = 20_000  # characters typed for one ask
ENTER = "\r"
PASTE_START, PASTE_END = "\x1b[200~", "\x1b[201~"  # bracketed paste: newlines stay text
DIALOG_LINES = 40  # a dialog sits at the bottom of the screen

_OPTION = re.compile(
    r"^\s*(?P<cursor>[\u276f\u203a\u25b8])?\s*(?P<n>[1-9])[.)]\s+(?P<label>\S.*?)\s*$"
)
_RULE = re.compile(r"^\s*[─━═-]{8,}\s*$")
_PROMPT = re.compile(r"^\s*[\u276f>][\s\xa0]?(?P<typed>.*)$")  # \u276f: the prompt mark
# Every control character but newline and tab, C1 included (\x9b starts an escape
# sequence in some terminals): typed words must never end a paste or move the cursor.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")


class AnswerError(MattersError):
    """An answer could not be typed; the message says why and what to do instead."""


@dataclass(frozen=True, slots=True)
class Pane:
    """A terminal pane, and the process in its foreground when it was found."""

    id: str
    group: str  # what holds it in the terminal app (a Rex session)
    pid: int


@runtime_checkable
class Terminal(Protocol):
    """Role: the terminal panes sessions run in, to read and to type into."""

    @property
    def name(self) -> str: ...

    def available(self) -> bool: ...

    def pane_of(self, pid: int) -> Pane | None: ...

    def screen(self, pane: Pane) -> str: ...

    def type(self, pane: Pane, keys: str) -> None: ...


class NoTerminal:
    """No terminal matters can type into: dialogs are shown, and answered where they run."""

    name = "terminal"

    def available(self) -> bool:
        return False

    def pane_of(self, pid: int) -> Pane | None:
        return None

    def screen(self, pane: Pane) -> str:
        return ""

    def type(self, pane: Pane, keys: str) -> None:
        raise AnswerError("No terminal to type into: answer in the session's own terminal.")


@dataclass(frozen=True, slots=True)
class Option:
    number: int
    label: str
    chosen: bool = False  # the option the dialog's cursor is on


@dataclass(frozen=True, slots=True)
class Dialog:
    """A dialog as its terminal shows it: a title and numbered options, one of them under
    the cursor. Read from the screen, not the journal, so it is exactly what you would
    see, including options the journal never records ("Yes, and don't ask again")."""

    title: str
    options: tuple[Option, ...]

    @classmethod
    def read(cls, screen: str) -> "Dialog | None":
        """The dialog at the bottom of a screen: the last run of options numbered from 1,
        with the cursor on one of them. A numbered list in an answer has no cursor."""
        lines = screen.rstrip().splitlines()[-DIALOG_LINES:]
        found: list[tuple[int, Option]] = []
        for at, line in enumerate(lines):
            if not (match := _OPTION.match(line)):
                continue
            option = Option(int(match["n"]), match["label"], bool(match["cursor"]))
            if option.number == 1:
                found = []
            if not found or (option.number == found[-1][1].number + 1 and at - found[-1][0] <= 5):
                found.append((at, option))
        options = tuple(option for _, option in found)
        if len(options) < 2 or options[0].number != 1 or sum(o.chosen for o in options) != 1:
            return None
        return cls(_title_above(lines, found[0][0]), options)

    def option(self, number: int) -> Option | None:
        return next((o for o in self.options if o.number == number), None)

    @property
    def chosen(self) -> Option | None:
        return next((o for o in self.options if o.chosen), None)

    def same_as(self, other: "Dialog | None") -> bool:
        """The same question with the same options, wherever the cursor is."""
        labels = [o.label for o in self.options]
        return (
            other is not None
            and other.title == self.title
            and [o.label for o in other.options] == labels
        )


def typed_in_prompt(screen: str) -> str | None:
    """What is typed in the session's prompt box now ("" when empty); None when no
    prompt box shows: the box is the line under a rule that starts with the prompt mark."""
    lines = screen.rstrip().splitlines()
    for above, line in zip(reversed(lines[:-1]), reversed(lines[1:]), strict=True):
        if _RULE.match(above) and (match := _PROMPT.match(line)):
            return match["typed"].replace("\xa0", " ").strip()
    return None


@dataclass(frozen=True, slots=True)
class Look:
    """A running session as its terminal shows it now; no pane when matters can't find
    the terminal it runs in."""

    running: Running
    pane: Pane | None = None
    screen: str = ""

    @property
    def dialog(self) -> Dialog | None:
        return Dialog.read(self.screen) if self.pane else None

    @property
    def can_ask(self) -> bool:
        """Your next ask can be typed: its turn is done and its prompt box is empty."""
        return (
            self.pane is not None
            and self.running.status == "idle"
            and self.dialog is None
            and typed_in_prompt(self.screen) == ""
        )


@dataclass
class Answering:
    """Looks at a running session's terminal, and answers it there."""

    terminal: Terminal
    presence: Presence
    pause: float = 0.15  # seconds between a key and looking at what it did
    patience: int = 10  # looks before giving up on the screen showing a key's effect
    sleep: Callable[[float], None] = field(default=time.sleep)

    def look(self, session_id: str) -> Look | None:
        """What it shows now; None when it isn't running. A terminal that fails to
        answer is one matters can't reach: looking never fails the page."""
        running = self.presence.running().get(session_id)
        if running is None:
            return None
        try:
            pane = self.terminal.pane_of(running.pid) if self.terminal.available() else None
            return Look(running, pane, self.terminal.screen(pane) if pane else "")
        except AnswerError:
            return Look(running)

    def choose(self, session_id: str, number: int, label: str) -> str:
        """Pick an option of the dialog it shows, if the dialog is still the one you saw:
        press its number, then Enter once the screen shows it chosen (some dialogs take
        the number alone)."""
        running, pane = self._reach(session_id)
        dialog = Dialog.read(self.terminal.screen(pane))
        if dialog is None:
            raise AnswerError(
                "No dialog shows in its terminal now: it may have been answered there."
            )
        option = dialog.option(number)
        if option is None or option.label != label:
            raise AnswerError(
                "The dialog changed since this page was drawn: look again before answering."
            )
        self._type(running, pane, str(number))
        for _ in range(self.patience):
            self.sleep(self.pause)
            now = Dialog.read(self.terminal.screen(pane))
            if not dialog.same_as(now):
                return f"Chose “{label}”."
            if now and now.chosen and now.chosen.number == number:
                self._type(running, pane, ENTER)
                return f"Chose “{label}”."
        raise AnswerError(
            f"Pressed {number}, but its terminal didn't show “{label}” chosen. "
            "Look at the terminal: nothing else was pressed."
        )

    def ask(self, session_id: str, words: str) -> str:
        """Type your next ask into its prompt box, and send it."""
        text = clean(words)
        if not text:
            raise AnswerError("There was nothing to send.")
        running, pane = self._reach(session_id)
        if running.status != "idle":
            raise AnswerError(
                "It isn't waiting for your next ask now: it's working, or a dialog is open."
            )
        screen = self.terminal.screen(pane)
        if Dialog.read(screen):
            raise AnswerError("A dialog is open in its terminal: answer that first.")
        typed = typed_in_prompt(screen)
        if typed is None:
            raise AnswerError("Its prompt box isn't on screen, so nothing was typed.")
        if typed:
            raise AnswerError(
                "Something is already typed in its prompt box: send or clear it in the terminal."
            )
        self._type(running, pane, f"{PASTE_START}{text}{PASTE_END}" if "\n" in text else text)
        self.sleep(self.pause)
        self._type(running, pane, ENTER)
        return "Sent."

    def _reach(self, session_id: str) -> tuple[Running, Pane]:
        self.presence.forget()  # answer what it is doing now, not a moment ago
        running = self.presence.running().get(session_id)
        if running is None:
            raise AnswerError("That session isn't running any more.")
        if not self.terminal.available():
            raise AnswerError(
                f"matters can't reach {self.terminal.name} panes here: answer in its terminal."
            )
        pane = self.terminal.pane_of(running.pid)
        if pane is None:
            raise AnswerError(
                f"It doesn't run in a {self.terminal.name} pane matters can find: "
                "answer in its terminal."
            )
        return running, pane

    def _type(self, running: Running, pane: Pane, keys: str) -> None:
        """Type, once the pane is seen to still run that session."""
        now = self.terminal.pane_of(running.pid)
        if now is None or now.id != pane.id:
            raise AnswerError("Its terminal no longer runs that session, so nothing was typed.")
        self.terminal.type(pane, keys)


def clean(words: str) -> str:
    """Your words as they can be typed: no control characters, newlines kept."""
    text = unicodedata.normalize("NFC", words.replace("\r\n", "\n")).strip()
    return _CONTROL.sub("", text)[:MAX_WORDS]


def _title_above(lines: list[str], first: int) -> str:
    """The dialog's question: the nearest line of words above its first option."""
    for line in reversed(lines[:first]):
        words = line.strip()
        if words and not _RULE.match(line):
            return words
    return ""
