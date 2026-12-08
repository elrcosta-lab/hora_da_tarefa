"""Ano letivo: overview + rollover (SPECS RF-26, INV-01..INV-15).

Rollover exclui definitivamente as tarefas do ano encerrado (com imagens,
suggestions e logs vinculados) + grade e atividades, preserva
parent_availability/child_access/notification_settings, e avança
child.school_year em UMA transação. Purge de bytes ocorre FORA da transação
(padrão admin.delete_user). Dono-checagem fica na rota (_owned_or_error).
"""
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.core import storage as _storage
from app.core.db import session_scope
from app.models import (Activity, Child, Homework, HomeworkImage, NotificationLog,
                        SchoolSchedule, SuggestionSlot)
from app.tasks.routine import NotFound, Validation

logger = logging.getLogger(__name__)

SP = ZoneInfo("America/Sao_Paulo")
CONFIRM_TEMPLATE = "INICIAR {year}"
MIN_YEAR = 2000
MAX_YEAR = 2100
MAX_TEXT_LEN = 120


class Conflict(Exception):
    """409 SCHOOL_YEAR_CONFLICT (trava from_year / ano não-avançado)."""

    def __init__(self, reason: str, current_year: int | None = None):
        self.reason = reason
        self.current_year = current_year
        super().__init__(reason)


class YearOutOfRange(Validation):
    """400 YEAR_OUT_OF_RANGE (from_year/school_year fora de 2000..2100)."""


class ConfirmMismatch(Validation):
    """400 CONFIRM_MISMATCH (confirm != f"INICIAR {school_year}", byte-exato)."""


def current_school_year(now: datetime | None = None) -> int:
    """Ano vigente em America/Sao_Paulo (nunca UTC, nunca child.timezone)."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(SP).year


def _target_ids(s, child_id: str, year: int) -> list[str]:
    """IDs das tarefas-alvo: child + (school_year == from_year OR NULL legado)."""
    rows = s.query(Homework.id).filter(
        Homework.child_id == child_id,
        ((Homework.school_year == year) | (Homework.school_year.is_(None)))).all()
    return [r[0] for r in rows]


def _overview_counts(s, child_id: str, year: int) -> dict:
    alvo_ids = _target_ids(s, child_id, year)
    images = (s.query(HomeworkImage).filter(
        HomeworkImage.homework_id.in_(alvo_ids)).count() if alvo_ids else 0)
    logs_hw = (s.query(NotificationLog).filter(
        NotificationLog.homework_id.in_(alvo_ids)).count() if alvo_ids else 0)
    logs_orphan = s.query(NotificationLog).filter(
        NotificationLog.child_id == child_id,
        NotificationLog.homework_id.is_(None),
        NotificationLog.status == "scheduled").count()
    return {
        "schedules": s.query(SchoolSchedule).filter_by(child_id=child_id).count(),
        "activities": s.query(Activity).filter_by(child_id=child_id).count(),
        "homeworks": len(alvo_ids),
        "images": images,
        "notifications": logs_hw + logs_orphan,
    }


def get_school_year_overview(child_id: str) -> dict:
    """Prévia sem mutação: ano/série/escola + counts == o que o rollover excluiria."""
    with session_scope() as s:
        c = s.get(Child, child_id)
        if c is None:
            raise NotFound(child_id)
        counts = _overview_counts(s, child_id, c.school_year)
        years = [r[0] for r in s.query(Homework.school_year).filter(
            Homework.child_id == child_id,
            Homework.school_year.is_not(None)).distinct().all()]
        years = sorted(set(years) | {c.school_year}, reverse=True)
        return {"child_id": c.id, "school_year": c.school_year,
                "grade_level": c.grade_level, "school_name": c.school_name,
                "counts": counts, "years_with_homeworks": years}


def _clean_text(value: str | None, field: str) -> str | None:
    """Strip + teto 120; None/vazio/blank preserva (nunca apaga dado existente)."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > MAX_TEXT_LEN:
        raise Validation(f"{field} deve ter até {MAX_TEXT_LEN} caracteres")
    return text


def _check_range(year: int | None, field: str) -> int:
    if not isinstance(year, int) or isinstance(year, bool):
        raise YearOutOfRange(f"{field} deve ser inteiro entre {MIN_YEAR} e {MAX_YEAR}")
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise YearOutOfRange(f"{field} deve ser inteiro entre {MIN_YEAR} e {MAX_YEAR}")
    return year


def rollover_school_year(child_id: str, *, from_year: int, school_year: int,
                         grade_level: str | None = None, school_name: str | None = None,
                         confirm: str | None = None) -> dict:
    """Encerra from_year e inicia school_year (ordem normativa §2.2: 4→8)."""
    with session_scope() as s:
        if s.bind.dialect.name == "postgresql":
            c = s.query(Child).filter_by(id=child_id).with_for_update().one_or_none()
        else:
            c = s.get(Child, child_id)
        if c is None:
            raise NotFound(child_id)
        current = c.school_year
        _check_range(from_year, "from_year")
        _check_range(school_year, "school_year")
        if confirm != CONFIRM_TEMPLATE.format(year=school_year):
            raise ConfirmMismatch(f"confirme com {CONFIRM_TEMPLATE.format(year=school_year)!r}")
        if from_year != current:
            raise Conflict("FROM_YEAR_STALE", current_year=current)
        if school_year <= current:
            raise Conflict("YEAR_NOT_AHEAD", current_year=current)
        new_grade = _clean_text(grade_level, "grade_level")
        new_school = _clean_text(school_name, "school_name")

        alvo_ids = _target_ids(s, child_id, from_year)
        deleted = dict(schedules=s.query(SchoolSchedule).filter_by(
            child_id=child_id).count(),
            activities=s.query(Activity).filter_by(child_id=child_id).count(),
            homeworks=len(alvo_ids),
            images=(s.query(HomeworkImage).filter(
                HomeworkImage.homework_id.in_(alvo_ids)).count() if alvo_ids else 0),
            suggestions=(s.query(SuggestionSlot).filter(
                SuggestionSlot.homework_id.in_(alvo_ids)).count() if alvo_ids else 0),
            notifications=0)
        if alvo_ids:
            deleted["notifications"] += s.query(NotificationLog).filter(
                NotificationLog.homework_id.in_(alvo_ids)).delete(synchronize_session=False)
        deleted["notifications"] += s.query(NotificationLog).filter(
            NotificationLog.child_id == child_id,
            NotificationLog.homework_id.is_(None),
            NotificationLog.status == "scheduled").delete(synchronize_session=False)
        if alvo_ids:
            s.query(SuggestionSlot).filter(
                SuggestionSlot.homework_id.in_(alvo_ids)).delete(synchronize_session=False)
            image_rows = s.query(HomeworkImage.storage_key, HomeworkImage.size_bytes).filter(
                HomeworkImage.homework_id.in_(alvo_ids)).all()
            s.query(HomeworkImage).filter(
                HomeworkImage.homework_id.in_(alvo_ids)).delete(synchronize_session=False)
            s.query(Homework).filter(
                Homework.id.in_(alvo_ids)).delete(synchronize_session=False)
        else:
            image_rows = []
        s.query(SchoolSchedule).filter_by(child_id=child_id).delete(synchronize_session=False)
        s.query(Activity).filter_by(child_id=child_id).delete(synchronize_session=False)
        c.school_year = school_year
        if new_grade is not None:
            c.grade_level = new_grade
        if new_school is not None:
            c.school_name = new_school
        c.updated_at = datetime.now(timezone.utc)
        s.flush()

    # Fora da transação: purge de bytes (falha por chave não reverte o banco).
    bytes_purged = 0
    purge_failed = 0
    storage = _storage.get_storage()
    for key, size in image_rows:
        try:
            storage.delete(key)
            bytes_purged += int(size or 0)
        except Exception:
            purge_failed += 1
    logger.info("school_year.rollover child_id=%s from=%s to=%s deleted=%s bytes_purged=%s",
                child_id, from_year, school_year, deleted, bytes_purged)
    if purge_failed:
        logger.warning("school_year.rollover.purge_failed child_id=%s count=%s",
                       child_id, purge_failed)
    return {"child_id": child_id, "school_year": school_year, "deleted": deleted,
            "bytes_purged": bytes_purged, "images_purge_failed": purge_failed,
            "availability_preserved": True}
