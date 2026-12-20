"""Workflows: read from the call that started one, its record, its notice and its agents'
journals; shown in the turn that ran it, in the index, and as a run of its own."""

import json
import re
import shutil
from html import unescape
from pathlib import Path

import pytest

from matters.session import Phase, Session, ToolCall
from matters.sources.claude_agents import Notices
from matters.sources.claude_code import ClaudeCode
from matters.sources.claude_workflows import Meta, WorkflowEvidence
from matters.web.app import Viewer
from tests.fakes import FIXTURES

ROOT = FIXTURES / "claude-workflows"
DONE, REFUSED = "wf_3f9a1c2b7d4e", "wf_9c8b7a6d5e4f"


@pytest.fixture
def session() -> Session:
    (found,) = ClaudeCode(root=ROOT).sessions()
    return found


@pytest.fixture
def viewer() -> Viewer:
    return Viewer([ClaudeCode(root=ROOT)])


def page(viewer: Viewer, path: str, query: str = "") -> str:
    response = viewer.route(path, query)
    assert response.status == "200 OK", response.status
    return response.body


def text(html: str) -> str:
    return unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


def test_a_script_says_what_it_is_without_being_run() -> None:
    script = """export const meta = {
      name: 'triage', description: "Sort the {open} issues, then [rank] them",
      phases: [{ title: `Sort`, detail: 'by label' }, { title: 'Rank' }],
    }
    await agent('ignored: name: "not this"')"""
    meta = Meta.of(script)
    assert (meta.name, meta.description) == ("triage", "Sort the {open} issues, then [rank] them")
    assert meta.phases == (Phase("Sort", "by label"), Phase("Rank"))


def test_a_script_without_a_meta_literal_says_nothing() -> None:
    assert Meta.of("const x = 1") == Meta()
    assert Meta.of("export const meta = {name: 'cut short") == Meta()


def test_a_finished_workflow_is_read_with_its_phases_agents_and_result(session: Session) -> None:
    flow = session.workflow(DONE)
    assert flow is not None
    assert (flow.name, flow.description, flow.status, flow.state) == (
        "haiku-review",
        "Draft two haiku, then pick the better one",
        "completed",
        "done",
    )
    assert (flow.agent_count, flow.tokens, flow.duration_ms) == (3, 56866, 9100)
    stages = [(phase.title, [a.description for a in agents]) for phase, agents in flow.stages]
    assert stages == [("Draft", ["draft:ink", "draft:paper"]), ("Review", ["review"])]
    assert '"winner": "ink"' in flow.result and flow.script.startswith("export const meta")


def test_a_workflow_the_tool_refused_reads_as_failed_with_its_reason(session: Session) -> None:
    flow = session.workflow(REFUSED)
    assert flow is not None
    assert flow.failed and flow.state == "failed" and not flow.agents
    assert flow.error.startswith("workflow scripts must be deterministic")
    assert [p.title for p in flow.phases] == ["Count"]  # from the script, as it never ran


def test_workflows_belong_to_the_turns_that_ran_them(session: Session) -> None:
    assert [[f.id for f in session.workflows_in(t)] for t in session.turns] == [[DONE], [REFUSED]]
    assert session.started_in() == {DONE: 1, REFUSED: 2}
    assert session.spawned_in() == {"b1": 1, "b2": 1, "b3": 1}
    agent, flow = session.agent("b3"), session.workflow_of("b3")
    assert agent is not None and agent.phase == "Review"
    assert flow is not None and flow.id == DONE


def test_workflow_agents_never_leak_into_the_session_or_its_subagents(session: Session) -> None:
    assert not session.agents
    assert all("Dry ink bleeds slow" not in e.text for e in session.entries)


def test_paths_a_record_names_are_read_only_inside_the_session_s_folder(tmp_path: Path) -> None:
    folder = tmp_path / "s"
    (folder / "subagents" / "workflows").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "agent-x.jsonl").write_text("{}\n", encoding="utf-8")
    (elsewhere / "secret.js").write_text("export const meta = {name: 'leak'}", encoding="utf-8")
    call = ToolCall(
        "Workflow",
        {"name": "saved"},
        "launched",
        id="c1",
        outcome={
            "runId": "../../elsewhere",
            "transcriptDir": str(elsewhere),
            "scriptPath": str(elsewhere / "secret.js"),
        },
    )
    evidence = WorkflowEvidence(call, folder, Notices.from_records([]))
    assert evidence.record == {} and evidence.agents() == [] and evidence.script == ""
    assert evidence.to_run().name == "saved"


def test_the_notice_wins_over_the_record_for_how_it_ended(tmp_path: Path) -> None:
    root = tmp_path / "claude"
    shutil.copytree(ROOT, root)
    record = root / "-tmp-flows" / "s6" / "workflows" / f"{DONE}.json"
    stale = json.loads(record.read_text(encoding="utf-8")) | {"status": "running"}
    record.write_text(json.dumps(stale), encoding="utf-8")
    (session,) = ClaudeCode(root=root).sessions()
    flow = session.workflow(DONE)
    assert flow is not None and flow.status == "completed"


def test_a_turn_shows_its_workflow_as_a_card_with_its_phases(viewer: Viewer) -> None:
    html = page(viewer, "/s/s6")
    card = re.search(r'<aside class="agent-run workflow done".*?</aside>', html, re.S)
    assert card is not None
    words = text(card.group(0))
    assert "Workflow haiku-review done" in words
    assert "3 agents · 2 phases · 9.1 s · 57k tokens" in words
    assert "Draft draft:ink draft:paper" in words and "Review one judge, one sentence" in words
    assert f'href="/s/s6/workflows/{DONE}" data-panel' in card.group(0)
    assert 'href="/s/s6/agents/b3" data-panel' in card.group(0)
    refused = re.search(r'<aside class="agent-run workflow failed".*?</aside>', html, re.S)
    assert refused is not None and "Workflow tally didn't start" in text(refused.group(0))
    assert "Count never ran" in text(refused.group(0)) and "0 agents" not in refused.group(0)
    assert "Why: workflow scripts must be deterministic" in text(refused.group(0))


def test_the_index_and_the_glance_count_workflows(viewer: Viewer) -> None:
    html = page(viewer, "/s/s6")
    part = re.search(r'id="index-workflows".*?</section>', html, re.S)
    assert part is not None and 'data-tab="Workflows" data-count="2"' in html
    assert "haiku-review" in part.group(0) and 'href="#t2">2</a>' in part.group(0)
    assert "Workflows 2 3 agents in their phases 1 failed" in text(html)


def test_a_workflow_opens_as_a_page_and_in_the_drawer(viewer: Viewer) -> None:
    whole = text(page(viewer, f"/s/s6/workflows/{DONE}"))
    assert "Draft two haiku, then pick the better one" in whole
    assert "Draft 2 draft:ink done" in whole and "Review 1 one judge, one sentence" in whole
    assert "Dry ink bleeds slow" in whole  # what each agent said, in its line
    assert "What it returned" in whole and "The script" in whole
    panel = page(viewer, f"/s/s6/workflows/{DONE}", "panel=1")
    assert panel.startswith('<div class="panel-head">') and "<html" not in panel
    assert "Back to turn 1" in text(panel)
    refused = text(page(viewer, f"/s/s6/workflows/{REFUSED}"))
    assert "Why it didn\u2019t start" in refused and "Count 0 Never ran." in refused


def test_a_workflow_agent_names_the_workflow_and_phase_it_ran_in(viewer: Viewer) -> None:
    html = page(viewer, "/s/s6/agents/b3", "panel=1")
    assert f'in the workflow <a href="/s/s6/workflows/{DONE}" data-panel>haiku-review</a>' in html
    assert ", phase Review" in html


def test_an_unknown_workflow_is_404(viewer: Viewer) -> None:
    assert viewer.route("/s/s6/workflows/wf_nothing00", "").status == "404 Not Found"
