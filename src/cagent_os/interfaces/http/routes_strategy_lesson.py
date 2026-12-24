"""Private feedback, separate from the member's daily strategy configuration."""

from fastapi import APIRouter, Depends, Request

from cagent_os.research import strategy_alerts, strategy_lesson

from . import research_responses as out
from .routes_notebook import principal

router = APIRouter(prefix="/api/v2/research/g2", tags=["strategy"])


@router.get("/lesson", response_model=out.Lesson, response_model_exclude_unset=True)
def lesson(request: Request, owner: str = Depends(principal)):
    return strategy_lesson.report(request.app.state.g2, owner)


@router.get(
    "/lesson/history",
    response_model=out.LessonHistory,
    response_model_exclude_unset=True,
)
def history(request: Request, owner: str = Depends(principal)):
    return strategy_lesson.history(request.app.state.g2, owner)


@router.get(
    "/lesson/missing", response_model=out.Lesson, response_model_exclude_unset=True
)
def missing(request: Request, owner: str = Depends(principal)):
    return strategy_lesson.report(request.app.state.g2, owner, missing=True)


@router.post(
    "/lesson/trial", response_model=out.TrialNumber, response_model_exclude_unset=True
)
def trial(
    request: Request, cmd: strategy_lesson.TryWait, owner: str = Depends(principal)
):
    return strategy_lesson.try_wait(request.app.state.g2, owner, cmd)


@router.post(
    "/lesson/decision", response_model=out.Adoption, response_model_exclude_unset=True
)
def decide(
    request: Request, cmd: strategy_lesson.Choose, owner: str = Depends(principal)
):
    return strategy_lesson.decide(request.app.state.g2, owner, cmd)


@router.post(
    "/lesson/feedback",
    response_model=out.FeedbackRevision,
    response_model_exclude_unset=True,
)
def note(
    request: Request, cmd: strategy_lesson.Feedback, owner: str = Depends(principal)
):
    return strategy_lesson.feedback(request.app.state.g2, owner, cmd)


@router.post(
    "/triggers/ack", response_model=out.TriggerAck, response_model_exclude_unset=True
)
def acknowledge(
    request: Request, cmd: strategy_alerts.Acknowledge, owner: str = Depends(principal)
):
    return strategy_alerts.acknowledge(request.app.state.g2, owner, cmd)
