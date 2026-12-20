"""One workflow's run: what it was for, each phase with the agents that ran in it and what
each reported, what the whole run returned, and the script itself. In the drawer beside
the turns, or as a page."""

from datetime import datetime
from html import escape
from urllib.parse import quote

from matters.clock import now
from matters.session import Session, WorkflowRun
from matters.web.frame import layout, rail
from matters.web.icons import icon
from matters.web.library import Library, agent_href, project_href
from matters.web.markdown import render_markdown
from matters.web.text import ago, clip, first_line
from matters.web.work_views import FlowView, RunView

REPORT_PREVIEW = 400  # characters of an agent's report shown under its line


def workflow_page(
    library: Library, session: Session, flow: WorkflowRun, at: datetime | None = None
) -> str:
    head, body = _parts(FlowView(session, flow, at or now()))
    main = f'<header class="masthead">{head}</header><div class="agent-page">{body}</div>'
    return layout(flow.name, rail(library, f"/s/{session.id}", current=session), main)


def workflow_panel(
    library: Library, session: Session, flow: WorkflowRun, at: datetime | None = None
) -> str:
    head, body = _parts(FlowView(session, flow, at or now()))
    return f"""<div class="panel-head">{head}<button type="button" class="panel-close" aria-label="Close">✕</button></div>
<div class="panel-body agent-page">{body}</div>"""


def _parts(view: FlowView) -> tuple[str, str]:
    session, flow = view.session, view.flow
    project = session.project
    turn = session.started_in().get(flow.id)
    back = f"/s/{quote(session.id)}" + (f"#t{turn}" if turn else "")
    where = f"turn {turn}" if turn else "the session"
    facts = " · ".join(escape(f) for f in view.facts)
    head = f"""<p class="kicker"><a href="{escape(project_href(project))}">{escape(project.name or str(project))}</a>
    <span><a href="/s/{quote(session.id)}">{escape(clip(first_line(session.headline), 60))}</a></span></p>
  <p class="agent-head inline">{icon("workflow")}<span>Workflow</span><span class="agent-kind">{escape(flow.name)}</span>
    <span class="agent-state {view.state}">{escape(view.word)}</span></p>
  <h1>{escape(clip(view.title, 140))}</h1>
  <p class="dek">{facts}</p>{_running(view)}
  <p class="resume"><a href="{escape(back)}">Back to {where}</a>
    <a class="panel-only" href="{escape(view.href)}" target="_blank">Open as a page</a></p>"""
    sections = [_phases(view)]
    if flow.error:
        sections.append(
            f'<section class="agent-part"><h2 class="label">{"Why it failed" if flow.agents else "Why it didn&rsquo;t start"}</h2>'
            f'<p class="flow-error">{escape(flow.error)}</p></section>'
        )
    if flow.result:
        sections.append(
            f'<section class="agent-part"><h2 class="label">What it returned</h2>'
            f'<div class="agent-report-full md">{render_markdown(flow.result, project)}</div></section>'
        )
    elif view.is_running:
        sections.append(
            '<p class="quiet agent-part">Still at work: what it returns comes back when its last '
            "phase ends. Refresh to see the agents it has started since.</p>"
        )
    elif not flow.finished:
        sections.append(
            '<p class="quiet agent-part">Nothing says how it ended: its agents went quiet before '
            "it reported, so it was stopped or the session ended first.</p>"
        )
    if flow.script:
        script = render_markdown(f"```js\n{flow.script}\n```", project)
        sections.append(
            f'<section class="agent-part"><details class="flow-script"><summary class="label">The script</summary>'
            f'<div class="md">{script}</div></details></section>'
        )
    return head, "".join(sections)


def _phases(view: FlowView) -> str:
    """Each phase, with what every agent in it was for, how it went and what it said."""
    session, at = view.session, view.at
    parts = []
    for phase, agents in view.flow.stages:
        rows = []
        for run in agents:
            agent = RunView(session, run, at)
            said = clip(first_line(run.report), REPORT_PREVIEW) if run.report else ""
            rows.append(
                f'<li class="{agent.state}"><div class="agent-row"><a class="agent" href="{escape(agent_href(session, run.id))}" data-panel>'
                f"{escape(agent.title)}</a></div>"
                f'<p class="agent-facts">{" · ".join(escape(f) for f in [agent.word, *agent.facts[:3]])}</p>'
                + (f'<p class="flow-said">{escape(said)}</p>' if said else "")
                + "</li>"
            )
        listed = (
            f'<ul class="agent-list">{"".join(rows)}</ul>'
            if rows
            else f'<p class="quiet">{view.no_agents.capitalize()}.</p>'
        )
        detail = f' <span class="quiet">{escape(phase.detail)}</span>' if phase.detail else ""
        parts.append(
            f'<section class="agent-part flow-stage"><h2 class="label">{escape(phase.title or "Unphased")}'
            f' <span class="n">{len(agents)}</span>{detail}</h2>{listed}</section>'
        )
    return "".join(parts)


def _running(view: FlowView) -> str:
    if not view.is_running or not (latest := view.flow.last_at):
        return ""
    quiet = (view.at - latest).total_seconds()
    return (
        f'<p class="ended live"><b>Running</b><span class="pulse" aria-hidden="true"></span>'
        f'Last move <time class="ago" datetime="{latest.isoformat()}">{ago(quiet)}</time>'
        f' <a class="refresh" href="{escape(view.href)}" data-refresh>{icon("refresh")}Refresh</a></p>'
    )
