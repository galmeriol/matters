"""A running session that waits on you, at the top of its page: what it is waiting on (the
question with its options, the call it wants to make, or your next ask), and, when
matters can reach the terminal it runs in, the way to answer it from here."""

from dataclasses import dataclass, field
from datetime import datetime
from html import escape
from urllib.parse import quote

from matters.clock import now
from matters.terminal import Dialog, Look
from matters.waiting import Waiting
from matters.web.icons import icon
from matters.web.text import ago, clip, first_line

SCREEN_LINES = 24  # lines of its terminal shown under a dialog

WHAT = {
    "question": "asked you a question",
    "permission": "asks permission",
    "dialog": "has a dialog open",
    "turn": "finished its turn: the next ask is yours",
}


@dataclass(frozen=True)
class WaitingView:
    waiting: Waiting
    look: Look | None = None  # its terminal now, when matters could look
    terminal: str = "terminal"  # what the panes it types into are called
    at: datetime = field(default_factory=now)

    def to_html(self) -> str:
        w = self.waiting
        since = ""
        if w.since:
            seconds = max(0.0, (self.at - w.since).total_seconds())
            since = f' · <time class="ago" datetime="{w.since.isoformat()}">{ago(seconds)}</time>'
        turn = f' · <a href="#t{w.turn}">Turn {w.turn}</a>' if w.turn else ""
        return f"""<section class="waiting wait-{w.kind}" id="waiting" aria-label="Waiting for you">
  <p class="waiting-head">{icon("waiting")}<b>Waiting for you</b><span>{WHAT[w.kind]}{since}{turn}</span></p>
  {self.asked()}{self.answer()}
</section>"""

    def asked(self) -> str:
        """What the journal says it waits on."""
        w = self.waiting
        if w.kind == "question":
            return "".join(
                f"""<div class="asked">{f'<span class="asked-header">{escape(q.header)}</span>' if q.header else ""}
  <p class="asked-text">{escape(q.text)}{' <span class="quiet">(pick any)</span>' if q.multiple else ""}</p>
  <ul class="asked-options">{"".join(f"<li><b>{escape(label)}</b>{f' <span class=quiet>{escape(clip(meaning, 200))}</span>' if meaning else ''}</li>" for label, meaning in q.options)}</ul></div>"""
                for q in w.questions
            )
        if w.kind == "permission":
            target = f" <code>{escape(clip(w.target, 400))}</code>" if w.target else ""
            return f'<p class="asked-text">It wants to use <b>{escape(w.tool)}</b>{target}</p>'
        if w.kind == "dialog":
            needs = w.running.needs or w.running.waiting_for or "an answer in its terminal"
            return f'<p class="asked-text">It needs: {escape(needs)}</p>'
        answer = next((t.answer for t in reversed(w.session.turns) if t.answer), None)
        if answer and answer.text:
            closing = clip(first_line(answer.text.strip().splitlines()[-1]), 240)
            return f'<p class="asked-text quiet">It ended with: <q>{escape(closing)}</q></p>'
        return ""

    def answer(self) -> str:
        """The way to answer from here, or where to answer instead."""
        look, w = self.look, self.waiting
        if look is None:
            return '<p class="answer-where quiet">Answer it in its terminal.</p>'
        if look.pane is None:
            return (
                '<p class="answer-where quiet">It runs in a terminal matters can&rsquo;t reach (not a '
                f"{escape(self.terminal)} pane), so answer it there.</p>"
            )
        if dialog := look.dialog:
            return self.choices(dialog) + self.screen()
        if look.can_ask:
            return self.ask()
        if w.is_dialog:
            return (
                '<p class="answer-where quiet">Its terminal shows no dialog now: it may have been '
                'answered there. <a href="" data-refresh>Look again</a></p>' + self.screen()
            )
        return (
            '<p class="answer-where quiet">Its prompt box isn&rsquo;t empty (or isn&rsquo;t on screen), so '
            "matters won&rsquo;t type into it: send from its terminal.</p>" + self.screen()
        )

    def choices(self, dialog: Dialog) -> str:
        session = self.waiting.session
        buttons = "".join(
            f'<button type="submit" name="choose" value="{o.number}"{" class=primary" if o.chosen else ""} data-busy="Answering…">'
            f'<span class="key">{o.number}</span>{escape(clip(o.label, 140))}</button>'
            f'<input type="hidden" name="label-{o.number}" value="{escape(o.label)}">'
            for o in dialog.options
        )
        return f"""<form class="answer" method="post" action="/s/{quote(session.id)}/answer">
  <p class="answer-title">{escape(dialog.title)}</p>
  <div class="answer-options">{buttons}</div>
  <p class="answer-how quiet">As its {escape(self.terminal)} pane shows it now. matters presses the
    option's number there, as you would, once it has checked the dialog is still this one.</p>
</form>"""

    def ask(self) -> str:
        session = self.waiting.session
        return f"""<form class="answer ask" method="post" action="/s/{quote(session.id)}/answer">
  <label for="words" class="answer-title">Your next ask</label>
  <textarea id="words" name="words" rows="3" required placeholder="Typed into its prompt box and sent, as if at the keyboard"></textarea>
  <p class="answer-actions"><button type="submit" class="primary" data-busy="Sending…">Send to the session</button>
    <span class="quiet">into its {escape(self.terminal)} pane</span></p>
</form>"""

    def screen(self) -> str:
        if not self.look or not self.look.screen.strip():
            return ""
        lines = self.look.screen.rstrip().splitlines()[-SCREEN_LINES:]
        return (
            '<details class="answer-screen"><summary>What its terminal shows</summary>'
            f"<pre>{escape(chr(10).join(lines))}</pre></details>"
        )


@dataclass(frozen=True)
class Note:
    """What an answer from here did, shown once on the page it comes back to."""

    text: str
    failed: bool = False

    def to_html(self) -> str:
        state = "failed" if self.failed else "done"
        return f'<p class="answer-note {state}" id="answered" role="status">{escape(self.text)}</p>'
