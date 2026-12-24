"""Read-only notebook helpers, mounted only in the local research lab."""

from fastapi import APIRouter, Depends, Request

from cagent_os.interfaces.http.routes_notebook import principal
from cagent_os.research.contracts import Identifier
from cagent_os.research.notebook_lookup import Draft, Lookup, lookup, triage
from cagent_os.research.portfolio import related_to

from . import research_responses as out

router = APIRouter(prefix="/api/v2/research/notebook", tags=["notebook"])


@router.post(
    "/{task_id}/lookup",
    response_model=out.EvidenceLookup,
    response_model_exclude_unset=True,
)
def lookup_lines(
    task_id: Identifier, body: Lookup, request: Request, owner: str = Depends(principal)
):
    lab = request.app.state
    with lab.research_store._lock:
        state = lab.notebook.read(owner, task_id)
        instrument = lab.research_store.get_task(owner, task_id, compact=True)["spec"][
            "instrument"
        ]
        intake = lab.portfolio.read(owner)
    # Use the exact version, not a copy of the text in each notebook.
    combined = [
        {**item, "id": f"inbox:{item['id']}"}
        for item in intake["inbox"]
        if item["is_latest"] and related_to(item, task_id, instrument)
    ]
    combined.extend(state["sources"])
    combined.sort(key=lambda s: s["at"], reverse=True)
    return {
        "version": state["version"],
        "portfolio_version": intake["version"],
        **lookup(combined, body),
    }


@router.post(
    "/{task_id}/triage",
    response_model=out.SuggestedGrade,
    response_model_exclude_unset=True,
)
def recommend(
    task_id: Identifier, body: Draft, request: Request, owner: str = Depends(principal)
):
    task = request.app.state.notebook.store.get_task(owner, task_id, compact=True)
    return triage(task["spec"], body)
