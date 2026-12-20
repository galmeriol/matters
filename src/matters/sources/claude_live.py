"""Which Claude Code sessions run now, from `claude agents --json`.

That command is Claude Code's interface for scripts: it prints every active session,
interactive or in the background, with its process and how it stands (busy, idle,
waiting) and exits. Its answer is kept for a moment, since every page asks.
"""

import json
import shutil
import subprocess
import time
from collections.abc import Callable
from typing import Any

from matters.waiting import Running

TTL = 2.0  # seconds an answer is reused: pages ask on every request
TIMEOUT = 5.0


class ClaudeAgents:
    def __init__(
        self,
        claude: str | None = None,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.claude = claude or shutil.which("claude")
        self._run = run
        self._clock = clock
        self._kept: tuple[float, dict[str, Running]] | None = None

    def running(self) -> dict[str, Running]:
        if self._kept and self._clock() - self._kept[0] < TTL:
            return self._kept[1]
        found = self._ask()
        self._kept = (self._clock(), found)
        return found

    def forget(self) -> None:
        self._kept = None

    def _ask(self) -> dict[str, Running]:
        """Nothing when Claude Code isn't installed or doesn't answer: matters then shows
        what the journals say and nothing more."""
        if not self.claude:
            return {}
        try:
            done = self._run(
                [self.claude, "agents", "--json"],
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
                check=False,
            )
            listed = json.loads(done.stdout) if done.returncode == 0 else []
        except (OSError, subprocess.SubprocessError, ValueError):
            return {}
        return {r.session_id: r for item in _items(listed) if (r := _running(item))}


def _items(listed: Any) -> list[dict[str, Any]]:
    if isinstance(listed, dict):
        listed = listed.get("sessions", [])
    return [item for item in listed if isinstance(item, dict)] if isinstance(listed, list) else []


def _running(item: dict[str, Any]) -> Running | None:
    session_id, pid = item.get("sessionId"), item.get("pid")
    if not isinstance(session_id, str) or not isinstance(pid, int) or isinstance(pid, bool):
        return None
    return Running(
        session_id=session_id,
        pid=pid,
        status=str(item.get("status") or ""),
        waiting_for=str(item.get("waitingFor") or ""),
        needs=str(item.get("needs") or ""),
        name=str(item.get("name") or ""),
    )
