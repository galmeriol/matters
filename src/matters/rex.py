"""Rex's terminal panes, through the `rex` command line.

Rex lists its sessions and the blocks (panes) in each; a terminal block reports the
process in its foreground, its screen as text, and takes typed input. matters only
ever asks a running Rex: `--autostart=false` keeps it from starting one.
"""

import contextlib
import json
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

from matters.terminal import AnswerError, Pane

TIMEOUT = 5.0
TERMINAL = "com.superlogical.terminal"  # the creator of Rex's terminal blocks


class RexTerminal:
    name = "Rex"

    def __init__(
        self,
        rex: str | None = None,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self.rex = rex or shutil.which("rex")
        self._run = run
        self._found: dict[int, Pane] = {}  # pid -> the pane it was last found in

    def available(self) -> bool:
        return self.rex is not None

    def pane_of(self, pid: int) -> Pane | None:
        """The pane whose foreground process is `pid`: where it was last found, if it is
        still there, else the first such pane in any session."""
        if (kept := self._found.get(pid)) and self._foreground(kept.group, kept.id) == pid:
            return kept
        self._found.pop(pid, None)
        with contextlib.suppress(AnswerError):  # Rex isn't running, or won't answer
            for group in self._groups():
                for block in self._terminals(group):
                    if self._foreground(group, block) == pid:
                        self._found[pid] = Pane(block, group, pid)
                        return self._found[pid]
        return None

    def screen(self, pane: Pane) -> str:
        shown = self._method(pane.group, pane.id, "format", {"format": "text"})
        return str(shown.get("content") or "") if isinstance(shown, dict) else ""

    def type(self, pane: Pane, keys: str) -> None:
        self._method(pane.group, pane.id, "write", {"data": keys})

    def _groups(self) -> list[str]:
        listed = self._call("ls", "--json")
        sessions = listed.get("sessions", []) if isinstance(listed, dict) else []
        return [
            str(s["session_id"]) for s in sessions if isinstance(s, dict) and s.get("session_id")
        ]

    def _terminals(self, group: str) -> list[str]:
        listed = self._call("block", "ls", "-s", group, "--json", "--short=false")
        blocks = listed.get("blocks", []) if isinstance(listed, dict) else []
        return [
            str(b["block_id"])
            for b in blocks
            if isinstance(b, dict) and b.get("block_id") and b.get("creator_name") == TERMINAL
        ]

    def _foreground(self, group: str, block: str) -> int | None:
        with contextlib.suppress(AnswerError):
            shown = self._method(group, block, "process")
            foreground = shown.get("foreground") if isinstance(shown, dict) else None
            pid = foreground.get("pid") if isinstance(foreground, dict) else None
            return pid if isinstance(pid, int) else None
        return None

    def _method(
        self, group: str, block: str, method: str, args: dict[str, Any] | None = None
    ) -> Any:
        request = {"session_id": group, "block_id": block, "method": method, "args": args or {}}
        return self._call("api", "call", "-s", group, "block.method", json.dumps(request))

    def _call(self, *args: str) -> Any:
        if not self.rex:
            raise AnswerError("Rex isn't installed here.")
        try:
            done = self._run(
                [self.rex, *args, "--autostart=false"],
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise AnswerError(f"Rex didn't answer: {error}") from error
        if done.returncode != 0:
            raise AnswerError(f"Rex refused: {(done.stderr or done.stdout).strip()[:300]}")
        try:
            return json.loads(done.stdout) if done.stdout.strip() else {}
        except ValueError as error:
            raise AnswerError("Rex answered in a shape matters doesn't read.") from error
