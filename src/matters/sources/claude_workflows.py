"""Workflows, pieced together from the places Claude Code leaves them.

A workflow is a script the assistant hands the Workflow tool. The call returns at once
with the run's id (`wf_…`); the script's `meta` names it and its phases. The run then
keeps a record of itself, `<session>/workflows/<run id>.json` (status, what it returned,
its figures), its agents keep their journals in `<session>/subagents/workflows/<run
id>/`, each with the phase it ran in, and a `<task-notification>` tells the session
how it ended. Only paths inside the session's own folder are ever read.
"""

import contextlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any

from matters.clock import moment
from matters.session import AgentRun, Phase, ToolCall, WorkflowRun
from matters.sources.claude_agents import AgentFile, Evidence, Notices, first_number

WORKFLOW_TOOLS = frozenset({"Workflow"})
MAX_SCRIPT = 524_288  # the tool's own limit on a script

_META = re.compile(r"export\s+const\s+meta\s*=\s*\{")
_STRING = r"""'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)"|`((?:[^`\\]|\\.)*)`"""
_ESCAPES = {"n": "\n", "t": "\t"}


@dataclass(frozen=True)
class Meta:
    """What a script says about itself in `export const meta = {...}`: a pure literal,
    so its strings can be read without running anything."""

    name: str = ""
    description: str = ""
    phases: tuple[Phase, ...] = ()

    @classmethod
    def of(cls, script: str) -> "Meta":
        body = _literal(script)
        if not body:
            return cls()
        phases_at = re.search(r"\bphases\s*:\s*\[", body)
        phases_body = _bracketed(body, phases_at.end() - 1, "[", "]") if phases_at else ""
        outside = body.replace(phases_body, "") if phases_body else body
        phases = tuple(
            Phase(title, _field(item, "detail"))
            for item in re.findall(r"\{[^{}]*\}", phases_body)
            if (title := _field(item, "title"))
        )
        return cls(_field(outside, "name"), _field(outside, "description"), phases)


@dataclass(frozen=True)
class WorkflowEvidence:
    """Everything known about one run, each fact from its most direct witness: the
    notice, then the run's record, then the call and its result, then the script."""

    call: ToolCall
    folder: Path  # the session's own folder, beside its journal
    notices: Notices

    @property
    def outcome(self) -> dict[str, Any]:
        return self.call.outcome

    @property
    def run_id(self) -> str:
        return str(self.outcome.get("runId") or self.call.input.get("resumeFromRunId") or "")

    @property
    def notice(self) -> dict[str, str]:
        return self.notices.about(self.call.id, str(self.outcome.get("taskId") or ""))

    @cached_property
    def record(self) -> dict[str, Any]:
        """The run's record of itself; empty until it writes one, or for an old version."""
        if not _is_run_id(self.run_id):
            return {}
        with contextlib.suppress(OSError, ValueError):
            loaded = json.loads(
                (self.folder / "workflows" / f"{self.run_id}.json").read_text(encoding="utf-8")
            )
            if isinstance(loaded, dict):
                return loaded
        return {}

    @cached_property
    def script(self) -> str:
        """The script as sent, or as saved when the call named a saved one."""
        if given := self.call.input.get("script") or self.record.get("script"):
            return str(given)[:MAX_SCRIPT]
        saved = self._inside(self.outcome.get("scriptPath") or self.call.input.get("scriptPath"))
        if saved and saved.suffix == ".js" and saved.is_file():
            with contextlib.suppress(OSError, UnicodeDecodeError):
                return saved.read_text(encoding="utf-8")[:MAX_SCRIPT]
        return ""

    @cached_property
    def meta(self) -> Meta:
        return Meta.of(self.script)

    def agents(self) -> list[AgentRun]:
        """Its agents in the order they started, from wherever their journals are."""
        given = self._inside(self.outcome.get("transcriptDir"))
        places = [given] if given else []
        if _is_run_id(self.run_id):
            places += [
                self.folder / "subagents" / "workflows" / self.run_id,
                self.folder / "workflows" / self.run_id,
            ]
        files = next((found for p in places if (found := AgentFile.all_in(p))), [])
        runs = [Evidence.for_file(f, self.notices).to_run() for f in files]
        return sorted(runs, key=_started)

    def to_run(self) -> WorkflowRun:
        record, notice, outcome, meta = self.record, self.notice, self.outcome, self.meta
        phases = meta.phases or _phases(record.get("phases"))
        return WorkflowRun(
            id=self.run_id or self.call.id,
            call_id=self.call.id,
            name=str(
                record.get("workflowName")
                or outcome.get("workflowName")
                or meta.name
                or self.call.input.get("name")
                or "workflow"
            ),
            description=str(record.get("summary") or outcome.get("summary") or meta.description),
            phases=phases,
            agents=tuple(self.agents()),
            status=self.status,
            result=self.result,
            error=self.error,
            started_at=self.call.finished_at,
            duration_ms=first_number(notice.get("duration_ms"), record.get("durationMs")),
            tokens=first_number(notice.get("subagent_tokens"), record.get("totalTokens")) or None,
            agent_count=first_number(notice.get("agent_count"), record.get("agentCount")),
            script=self.script,
        )

    @property
    def status(self) -> str:
        if found := self.notice.get("status") or str(self.record.get("status") or ""):
            return found
        if self.call.is_error or self.outcome.get("error"):
            return "failed"
        return str(self.outcome.get("status") or "")

    @property
    def error(self) -> str:
        """Why it could not start, or failed, in the tool's own words."""
        if found := self.record.get("error") or self.outcome.get("error"):
            return str(found)
        return (self.call.result or "") if self.call.is_error else ""

    @property
    def result(self) -> str:
        """What the script returned: whole from the run's record, else as the notice
        relayed it (which may be cut short)."""
        returned = self.record.get("result")
        if isinstance(returned, str) and returned:
            return returned
        if returned not in (None, "", {}, []):
            return "```json\n" + json.dumps(returned, indent=2, ensure_ascii=False) + "\n```"
        return self.notice.get("result") or ""

    def _inside(self, value: Any) -> Path | None:
        """A path the record names, only if it lies inside the session's own folder."""
        if not isinstance(value, str) or not value:
            return None
        path = Path(value)
        with contextlib.suppress(OSError, ValueError):
            if path.resolve().is_relative_to(self.folder.resolve()):
                return path
        return None


def workflows(calls: list[ToolCall], session_file: Path, notices: Notices) -> list[WorkflowRun]:
    """Every workflow the session ran, in the order it started them."""
    folder = session_file.with_suffix("")
    return [WorkflowEvidence(call, folder, notices).to_run() for call in calls]


def _started(run: AgentRun) -> datetime:
    """When an agent started: its first record (times are compared, not their text)."""
    first = moment(run.entries[0].at) if run.entries else None
    return first or datetime.min.replace(tzinfo=UTC)


def _is_run_id(value: str) -> bool:
    return bool(re.fullmatch(r"wf_[a-z0-9-]{6,}", value))


def _phases(value: Any) -> tuple[Phase, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        Phase(str(p.get("title")), str(p.get("detail") or ""))
        for p in value
        if isinstance(p, dict) and p.get("title")
    )


def _literal(script: str) -> str:
    """The body of the meta object literal, braces included."""
    start = _META.search(script)
    return _bracketed(script, start.end() - 1, "{", "}") if start else ""


def _bracketed(source: str, start: int, opener: str, closer: str) -> str:
    """From the bracket at `start` to the one that closes it, skipping strings."""
    depth, i, quote = 0, start, ""
    while i < len(source):
        char = source[i]
        if quote:
            if char == "\\":
                i += 1
            elif char == quote:
                quote = ""
        elif char in "'\"`":
            quote = char
        elif char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return source[start : i + 1]
        i += 1
    return ""


def _field(body: str, name: str) -> str:
    found = re.search(rf"\b{name}\s*:\s*(?:{_STRING})", body)
    if not found:
        return ""
    raw = next(g for g in found.groups() if g is not None)
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), raw)
