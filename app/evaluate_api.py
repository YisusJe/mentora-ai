"""REST API to evaluate a class (C1d), hear the instructor's verdict, and view the solution once passed."""
from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.classes.evaluation import EvalRefused, read_solution_files, start_evaluation
from app.classes.review import ClassReview
from app.classes_api import CLASS_NOT_FOUND
from app.i18n import DEFAULT_LOCALE, t
from app.model_errors import AUDIO_FAILED, model_failure
from app.origin import require_origin
from app.prepare_api import NOT_READY, OPENABLE_STATUSES, _class_or_404, _course_and_technology, _detail, _require_docker

if TYPE_CHECKING:
    from app.main import Services

router = APIRouter()
EVALUATION_NOT_FOUND = t("eval.not_found", locale=DEFAULT_LOCALE)
REVIEW_BROKEN = t("eval.review_broken", locale=DEFAULT_LOCALE)
SOLUTION_LOCKED = t("eval.solution_locked", locale=DEFAULT_LOCALE)
SOLUTION_MISSING = t("eval.solution_not_found", locale=DEFAULT_LOCALE)


@router.post("/api/classes/{class_id}/evaluate")
async def evaluate_class(class_id: int, request: Request) -> Response:
    require_origin(request)
    services: Services = request.app.state.services
    cls = _class_or_404(services, class_id)
    if cls.status not in OPENABLE_STATUSES:
        raise HTTPException(status_code=400, detail=t("classes.not_ready"))
    course, technology = _course_and_technology(services, cls)
    await _require_docker(services)
    cls = _class_or_404(services, class_id)
    if cls.status not in OPENABLE_STATUSES:
        raise HTTPException(status_code=400, detail=t("classes.not_ready"))
    try:
        started = start_evaluation(services, course, cls, technology)
    except EvalRefused as refused:
        raise HTTPException(status_code=refused.status_code, detail=refused.detail) from refused
    return JSONResponse(_detail(services, started), status_code=202)


@router.get("/api/classes/{class_id}/evaluations/{evaluation_id}/speech")
async def evaluation_speech(class_id: int, evaluation_id: int, request: Request) -> dict:
    services: Services = request.app.state.services
    _class_or_404(services, class_id)
    ev = services.store.get_evaluation(class_id, evaluation_id)
    if ev is None:
        raise HTTPException(status_code=404, detail=t("eval.not_found"))
    try:
        review = ClassReview.from_json(ev.review_json)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=t("eval.review_broken")) from exc
    text = review.spoken_summary
    face = "happy" if review.passed else "neutral"
    try:
        speech = await asyncio.to_thread(services.tts.synthesize_timed, text, None, None)
    except Exception as exc:
        raise model_failure(AUDIO_FAILED, exc) from exc
    return {
        "mime": "audio/wav",
        "text": text,
        "face": face,
        "audio_b64": base64.b64encode(speech.wav).decode("ascii"),
        "visemes": [list(segment) for segment in speech.visemes],
    }


@router.get("/api/classes/{class_id}/solution")
async def class_solution(class_id: int, request: Request) -> dict:
    services: Services = request.app.state.services
    cls = _class_or_404(services, class_id)
    if cls.status != "passed":
        raise HTTPException(status_code=403, detail=t("eval.solution_locked"))
    prep_dir = Path(cls.prep_dir) if cls.prep_dir else None
    solution_dir = prep_dir / "solution" if prep_dir is not None else Path("solution")
    if prep_dir is None or not prep_dir.is_absolute() or not solution_dir.is_dir():
        raise HTTPException(status_code=410, detail=t("eval.solution_not_found", path=solution_dir))
    try:
        files = await asyncio.to_thread(read_solution_files, solution_dir)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=410, detail=t("eval.solution_not_found", path=solution_dir)) from exc
    return {"files": [{"path": path, "content": content} for path, content in files]}
