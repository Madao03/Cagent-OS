"""Private feedback, separate from the member's daily strategy configuration."""

from fastapi import APIRouter, Depends, Request

from cagent_os.research import strategy_alerts, strategy_lesson

from .routes_notebook import principal

router = APIRouter(prefix="/api/v2/research/g2", tags=["strategy"])


@router.get("/lesson")
def lesson(request: Request, owner: str = Depends(principal)):
    return strategy_lesson.report(request.app.state.g2, owner)


@router.get("/lesson/missing")
def missing(request: Request, owner: str = Depends(principal)):
    return strategy_lesson.report(request.app.state.g2, owner, missing=True)


@router.post("/lesson/trial")
def trial(
    request: Request, cmd: strategy_lesson.TryWait, owner: str = Depends(principal)
):
    return strategy_lesson.try_wait(request.app.state.g2, owner, cmd)


@router.post("/lesson/decision")
def decide(
    request: Request, cmd: strategy_lesson.Choose, owner: str = Depends(principal)
):
    return strategy_lesson.decide(request.app.state.g2, owner, cmd)


@router.post("/lesson/feedback")
def note(
    request: Request, cmd: strategy_lesson.Feedback, owner: str = Depends(principal)
):
    return strategy_lesson.feedback(request.app.state.g2, owner, cmd)


@router.post("/triggers/ack")
def acknowledge(
    request: Request, cmd: strategy_alerts.Acknowledge, owner: str = Depends(principal)
):
    return strategy_alerts.acknowledge(request.app.state.g2, owner, cmd)
