"""Children + grade + atividades (SPECS §3.6 §3.7 §3.11, RF-08) — escopo por dono."""
from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.ratelimit import limit
from app.core.security import get_current_user_id
from app.tasks import routine as R
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/v1/children", tags=["children"])

# A1: texto sem teto vira amplificação p/ o OpenRouter (corpo até 11MB).
ROUTINE_TEXT_MAX = 20000


def _err(code: str, message: str, http: int, details: dict | None = None) -> JSONResponse:
    return JSONResponse(status_code=http,
                        content={"error": {"code": code, "message": message, "details": details or {}}})


def _owned_or_error(child_id: str, owner: str):
    if R.get_child(child_id) is None:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)
    if not R.owns(child_id, owner):
        return _err("FORBIDDEN", "Sem acesso a esta criança.", 403)
    return None


class ChildIn(BaseModel):
    name: str
    grade_level: str | None = None
    school_name: str | None = None
    birth_date: str | None = None
    timezone: str = "America/Sao_Paulo"


class SchedulesIn(BaseModel):
    replace: bool = False
    entries: list[dict] = []


class ActivityIn(BaseModel):
    title: str
    weekday: int | None = None
    start_time: str
    end_time: str
    recurrence: str = "weekly"
    travel_before_min: int = 0
    travel_after_min: int = 0
    is_blocking: bool = True
    location: str | None = None


class RolloverIn(BaseModel):
    from_year: int
    school_year: int
    grade_level: str | None = None
    school_name: str | None = None
    confirm: str


@router.post("", status_code=201)
def create_child_view(payload: ChildIn, owner: str = Depends(get_current_user_id)):
    try:
        rec = R.create_child(payload.name, payload.grade_level, payload.school_name,
                             payload.birth_date, payload.timezone, owner_user_id=owner)
    except R.Validation as exc:
        return _err("VALIDATION_ERROR", str(exc), 400)
    return rec


@router.get("", status_code=200)
def list_children_view(owner: str = Depends(get_current_user_id)):
    return {"items": R.list_children(owner_user_id=owner)}


@router.post("/{child_id}/schedules", status_code=201)
def save_schedules_view(child_id: str, payload: SchedulesIn, owner: str = Depends(get_current_user_id)):
    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        return R.save_schedules(child_id, payload.entries, replace=payload.replace)
    except R.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)
    except R.Overlap as exc:
        return _err("SCHEDULE_OVERLAP", str(exc), 409)
    except R.Validation as exc:
        return _err("VALIDATION_ERROR", str(exc), 400)


@router.post("/{child_id}/activities", status_code=201)
def add_activity_view(child_id: str, payload: ActivityIn, owner: str = Depends(get_current_user_id)):
    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        return R.add_activity(child_id, payload.model_dump())
    except R.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)
    except R.Validation as exc:
        return _err("VALIDATION_ERROR", str(exc), 400)


@router.delete("/{child_id}/activities/{activity_id}", status_code=200)
def delete_activity_view(child_id: str, activity_id: str, owner: str = Depends(get_current_user_id)):
    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        R.delete_activity(child_id, activity_id)
    except R.NotFound:
        return _err("ACTIVITY_NOT_FOUND", "Atividade não encontrada.", 404)
    return {"deleted": activity_id}


@router.get("/{child_id}/agenda", status_code=200)
def get_agenda_view(child_id: str, owner: str = Depends(get_current_user_id)):
    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        return R.get_agenda(child_id)
    except R.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)


@router.post("/{child_id}/access-code", status_code=201)
def create_access_code_view(child_id: str, owner: str = Depends(get_current_user_id)):
    """RF-25: gera/regenera o código de acesso da criança. Plaintext retornado UMA vez."""
    from app.tasks import child_access as CA

    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        return CA.upsert_access_code(child_id)
    except CA.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)


@router.get("/{child_id}/access-code", status_code=200)
def get_access_code_view(child_id: str, owner: str = Depends(get_current_user_id)):
    """RF-25: metadados do acesso (nunca o código)."""
    from app.tasks import child_access as CA

    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        meta = CA.get_access_code(child_id)
    except CA.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)
    if meta is None:
        return {"child_id": child_id, "active": False, "revoked": False,
                "last_login_at": None, "created_at": None, "updated_at": None}
    return meta


@router.delete("/{child_id}/access-code", status_code=200)
def revoke_access_code_view(child_id: str, owner: str = Depends(get_current_user_id)):
    """RF-25: revoga o acesso (invalida login e tokens já emitidos)."""
    from app.tasks import child_access as CA

    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        return CA.revoke_access_code(child_id)
    except CA.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)
    except CA.NoAccessCode:
        return _err("CHILD_ACCESS_NOT_FOUND", "Criança sem código de acesso.", 404)


@router.get("/{child_id}/school-year", status_code=200)
def get_school_year_view(child_id: str, owner: str = Depends(get_current_user_id)):
    """RF-26.2: prévia do ano letivo (dono-only, sem mutação, sem rate limit dedicado)."""
    from app.tasks import school_year as SY

    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        return SY.get_school_year_overview(child_id)
    except SY.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)


@router.post("/{child_id}/school-year/rollover", status_code=200,
             dependencies=[Depends(limit(5, 3600, key="user", prefix="roll-hour"))])
def rollover_school_year_view(child_id: str, payload: RolloverIn,
                              owner: str = Depends(get_current_user_id)):
    """RF-26.3: encerra o ano e inicia o próximo (dono-only, confirmação digitada)."""
    from app.tasks import school_year as SY

    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    try:
        return SY.rollover_school_year(
            child_id, from_year=payload.from_year, school_year=payload.school_year,
            grade_level=payload.grade_level, school_name=payload.school_name,
            confirm=payload.confirm)
    except SY.NotFound:
        return _err("CHILD_NOT_FOUND", "Criança não encontrada.", 404)
    except SY.ConfirmMismatch as exc:
        return _err("CONFIRM_MISMATCH", str(exc), 400,
                    details={"expected_year": payload.school_year})
    except SY.YearOutOfRange as exc:
        return _err("YEAR_OUT_OF_RANGE", str(exc), 400, details={"min": 2000, "max": 2100})
    except SY.Validation as exc:
        return _err("VALIDATION_ERROR", str(exc), 400)
    except SY.Conflict as exc:
        return _err("SCHOOL_YEAR_CONFLICT", "Ano letivo divergente.", 409,
                    details={"reason": exc.reason, "current_year": exc.current_year})


@router.post("/{child_id}/routine/import", status_code=201,
             dependencies=[Depends(limit(20, 3600, key="user", prefix="imp-hour")),
                           Depends(limit(5, 60, key="user", prefix="imp-min"))])
async def import_routine_view(
    child_id: str,
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
    replace: bool = Form(default=False),
    owner: str = Depends(get_current_user_id),
):
    """Importa grade+atividades+disponibilidade por inferência (texto e/ou foto)."""
    from app.api.homeworks import ALLOWED, MAX_BYTES
    from app.services.vision_openrouter import ExtractionFailed, extract_routine
    from app.tasks.extract import detect_mime

    denied = _owned_or_error(child_id, owner)
    if denied is not None:
        return denied
    image_bytes: bytes | None = None
    if file is not None:
        image_bytes = await file.read()
        if len(image_bytes) > MAX_BYTES:
            return _err("FILE_TOO_LARGE", "Arquivo excede 10 MB.", 413)
        if detect_mime(image_bytes) not in ALLOWED:
            return _err("UNSUPPORTED_MEDIA_TYPE", "Envie JPEG, PNG ou WEBP.", 415)
    if not (text or "").strip() and image_bytes is None:
        return _err("VALIDATION_ERROR", "Informe texto ou imagem da rotina.", 400)
    text = (text or "").strip() or None
    if text is not None and len(text) > ROUTINE_TEXT_MAX:
        return _err("TEXT_TOO_LARGE",
                    "Texto muito longo (máx. 20000 caracteres). Resuma dias e horários.", 400)
    try:
        # SDK sync fora do event loop (worker único; chamada leva até 2×60s)
        result = await run_in_threadpool(extract_routine, text=text, image_bytes=image_bytes)
    except ExtractionFailed as exc:
        msg = str(exc)
        if msg.startswith("EMPTY_INPUT"):
            return _err("VALIDATION_ERROR", "Informe texto ou imagem da rotina.", 400)
        return _err("EXTRACTION_FAILED", "Não foi possível interpretar a rotina. Tente de novo.", 422,
                    details={"reason": msg[:200]})
    valid = len(result.schedules) + len(result.activities) + len(result.availability)
    if valid == 0:
        # free-tier varia: abstenção (vazio, sem warnings) merece retry; lixo, 400
        if result.warnings:
            return _err("VALIDATION_ERROR",
                        "Nenhum horário válido encontrado. Descreva dias, horas e atividades.",
                        400, details={"warnings": result.warnings})
        return _err("EXTRACTION_FAILED",
                    "A IA não entendeu. Tente de novo ou detalhe mais (dias e horas).",
                    422, details={"retryable": True})
    try:
        clean, notes = R.sanitize_imported_schedules([s.model_dump() for s in result.schedules])
        sched = R.save_schedules(child_id, clean, replace=replace)
        acts = 0
        for a in result.activities:
            R.add_activity(child_id, a.model_dump())
            acts += 1
        avail = R.save_availability(child_id,
                                    [w.model_dump() for w in result.availability],
                                    replace=replace)
    except R.Overlap as exc:
        return _err("SCHEDULE_OVERLAP", str(exc), 409)
    except R.Validation as exc:
        return _err("VALIDATION_ERROR", str(exc), 400)
    warnings = list(result.warnings) + sched.get("normalized", []) + notes
    return {"child_id": child_id,
            "schedules_created": sched["created"],
            "activities_created": acts,
            "availability_saved": avail["created"],
            "needs_review": result.needs_review,
            "confidence": result.confidence,
            "warnings": warnings}
