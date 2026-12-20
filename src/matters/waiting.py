"""What each running session is doing now, and what it waits on you for.

The journal says what happened; it can't say whether a session is still open in a
terminal, or stopped at a question. A Presence asks the tool that runs the sessions
which of them have a process now, and how each stands: busy, idle (its turn is done,
so the next move is yours) or waiting (a dialog is open). The journal then says on
what: the question it asked, with its options, or the tool call it wants to make.

Role: Presence
    running() -> dict[session id, Running]
    forget() -> None      the next running() asks afresh (after an answer changed things)
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol, runtime_checkable

from matters.session import Session, ToolCall, Turn

QUESTION_TOOLS = frozenset({"AskUserQuestion"})

type WaitKind = Literal["question", "permission", "dialog", "turn"]

# What each kind is called in a line of the inbox, and on the page.
KIND_WORD: dict[WaitKind, str] = {
    "question": "question",
    "permission": "permission",
    "dialog": "a dialog",
    "turn": "your turn",
}


@dataclass(frozen=True, slots=True)
class Running:
    """A session with a process now, as the tool that runs it reports it."""

    session_id: str
    pid: int
    status: str  # "busy", "idle" (its turn is done), "waiting" (a dialog is open)
    waiting_for: str = ""  # in the tool's words: "input needed", "dialog open"…
    needs: str = ""  # what it needs from you, in the tool's words
    name: str = ""


@runtime_checkable
class Presence(Protocol):
    """Role: which sessions have a process now, and how each stands. Read-only."""

    def running(self) -> dict[str, Running]: ...

    def forget(self) -> None: ...


class Absent:
    """No way to know what runs now: every session reads as finished writing."""

    def running(self) -> dict[str, Running]:
        return {}

    def forget(self) -> None:
        pass


@dataclass(frozen=True, slots=True)
class Question:
    """One question a session asked you, with the options it offered."""

    text: str
    header: str = ""
    options: tuple[tuple[str, str], ...] = ()  # (label, what it means)
    multiple: bool = False

    @classmethod
    def all_in(cls, call: ToolCall) -> tuple["Question", ...]:
        asked = call.input.get("questions")
        if not isinstance(asked, list):
            return ()
        return tuple(cls.of(q) for q in asked if isinstance(q, dict) and q.get("question"))

    @classmethod
    def of(cls, asked: Mapping[str, Any]) -> "Question":
        options = asked.get("options")
        return cls(
            text=str(asked.get("question")),
            header=str(asked.get("header") or ""),
            options=tuple(
                (str(o.get("label")), str(o.get("description") or ""))
                for o in (options if isinstance(options, list) else [])
                if isinstance(o, dict) and o.get("label")
            ),
            multiple=bool(asked.get("multiSelect")),
        )


@dataclass(frozen=True, slots=True)
class Waiting:
    """A running session that can't go on without you, and on what."""

    session: Session
    running: Running
    kind: WaitKind
    turn: int  # the turn it stopped in
    call: ToolCall | None = None  # the call it stopped at, for a question or a permission

    @classmethod
    def of(cls, session: Session, running: Running | None) -> "Waiting | None":
        """Whether it waits on you: a dialog open on a question or a call, a dialog the
        journal can't explain, or a finished turn. A busy session waits on nobody."""
        if running is None or running.status not in ("idle", "waiting"):
            return None
        turns = session.turns
        last = turns[-1] if turns else None
        number = last.number if last else 0
        pending = _pending(last)
        if pending and pending.name in QUESTION_TOOLS:
            return cls(session, running, "question", number, pending)
        if running.status == "waiting":
            kind: WaitKind = "permission" if pending else "dialog"
            return cls(session, running, kind, number, pending)
        return cls(session, running, "turn", number)

    @property
    def is_dialog(self) -> bool:
        """A dialog is open: it waits on an answer, not on your next ask."""
        return self.kind != "turn"

    @property
    def questions(self) -> tuple[Question, ...]:
        return Question.all_in(self.call) if self.call and self.kind == "question" else ()

    @property
    def tool(self) -> str:
        return self.call.name if self.call else ""

    @property
    def target(self) -> str:
        """What the call it stopped at would act on: a command, a file, an address."""
        return target_of(self.call) if self.call else ""

    @property
    def headline(self) -> str:
        """In a few words, for the inbox: "question", "permission: Bash", "your turn"."""
        if self.kind == "permission" and self.tool:
            return f"permission: {self.tool}"
        if self.kind == "question" and len(self.questions) > 1:
            return f"{len(self.questions)} questions"
        if self.kind == "dialog" and self.running.waiting_for:
            return self.running.waiting_for
        return KIND_WORD[self.kind]

    @property
    def since(self) -> datetime | None:
        """When it stopped: the last thing it recorded."""
        return self.session.last_activity


def waiting_in(sessions: Sequence[Session], running: Mapping[str, Running]) -> list[Waiting]:
    """Every running session that waits on you: open dialogs first, then finished turns,
    each most recent first."""
    found = [w for s in sessions if (w := Waiting.of(s, running.get(s.id)))]
    found.sort(key=lambda w: w.since.timestamp() if w.since else 0.0, reverse=True)
    return sorted(found, key=lambda w: not w.is_dialog)


def target_of(call: ToolCall) -> str:
    """The one thing a call names: its command, file, address or search."""
    given = call.input
    for key in ("command", "file_path", "notebook_path", "url", "pattern", "query", "path"):
        if isinstance(found := given.get(key), str) and found:
            return found
    return str(given.get("description") or "")


def _pending(turn: Turn | None) -> ToolCall | None:
    """The call a turn stopped at: its last step, when nothing came back for it."""
    if turn is None or not turn.steps:
        return None
    last = turn.steps[-1]
    return last.tool if last.tool and last.tool.result is None else None
