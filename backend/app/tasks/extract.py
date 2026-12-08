"""Task/fila de extração (SPECS §5 v1.1) — Postgres/SQLite + StorageProvider.

Dedupe por SHA-256: mesma foto nunca reprocessa nem rechama OpenRouter
(UNIQUE homework_image.homework_id+sha256 + lookup prévio).
Bytes em StorageProvider (local/S3); HomeworkImage persiste metadados e
expires_at (retenção RNF-09/11, purge via purge_expired_images).

Retorna sempre dicts simples (nunca ORM detached).
"""
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from app.core.db import as_aware, session_scope
from app.core.storage import get_storage, retention_days
from app.models import Homework, HomeworkImage


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_mime(data: bytes) -> str | None:
    """Magic bytes (não confia na extensão nem no content-type do client)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _sp_day(value) -> str | None:
    """YYYY-MM-DD em America/Sao_Paulo a partir de datetime ou ISO.

    Postgres devolve aware em UTC; sqlite devolve naive (SP). Sem converter
    para SP, tarefas com entrega 23:59 SP aparecem com data UTC (+1 dia) e
    o atraso so e detectado um dia depois (bug 2026-09-29).
    """
    if value is None:
        return None
    try:
        from app.core.db import TZ, as_aware

        if isinstance(value, str):
            dt = datetime.fromisoformat(value)
        else:
            dt = value
        dt = as_aware(dt, TZ)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        else:
            dt = dt.astimezone(TZ)
        return dt.date().isoformat()
    except Exception:
        try:
            return str(value)[:10]
        except Exception:
            return None


def _sp_iso(dt) -> str | None:
    """ISO sempre em SP — fatiar [:10] no frontend/backend da a data local correta."""
    if dt is None:
        return None
    try:
        from app.core.db import TZ, as_aware

        aware = as_aware(dt, TZ)
        return aware.astimezone(TZ).isoformat()
    except Exception:
        return None


def _to_dict(hw: Homework) -> dict:
    needs_review = None
    if hw.extraction_status not in ("descartada", "falhou", "processando"):
        needs_review = not (hw.subject and hw.due_at)
        if (hw.extraction_json or {}).get("meta", {}).get("due_inferred_from"):
            needs_review = True  # data inferida sempre passa por confirmação
    return {
        "homework_id": hw.id,
        "child_id": hw.child_id,
        "created_by_user_id": hw.created_by_user_id,
        "status": hw.status,
        "extraction_status": hw.extraction_status,
        "sha256": (hw.extraction_json or {}).get("meta", {}).get("image_sha256"),
        "hint_text": None,
        "subject": hw.subject,
        "title": hw.title,
        "statement": hw.statement,
        "due_at": _sp_iso(hw.due_at),
        "estimated_minutes": hw.estimated_minutes,
        "priority": hw.priority,
        "confidence": float(hw.extraction_confidence) if hw.extraction_confidence is not None else None,
        "needs_review": needs_review,
        "extraction_json": hw.extraction_json,
        "scheduled_start": _sp_iso(hw.scheduled_start),
        "scheduled_end": _sp_iso(hw.scheduled_end),
        "updated_at": _sp_iso(hw.updated_at),
    }


def get_or_create_homework(image_bytes: bytes, child_id: str, hint_text: str | None = None,
                           created_by_user_id: str | None = None) -> tuple[dict, bool]:
    """Retorna (registro, deduplicated). Registro mínimo p/ 202 imediato; extração roda em background."""
    # A5: hint vai para o JSONB — teto de 500 chars contra amplificação de armazenamento
    hint_text = hint_text.strip()[:500] if hint_text and hint_text.strip() else None
    sha = sha256_bytes(image_bytes)
    mime = detect_mime(image_bytes) or "application/octet-stream"
    storage = get_storage()
    with session_scope() as s:
        dup = (
            s.query(HomeworkImage)
            .join(Homework, Homework.id == HomeworkImage.homework_id)
            .filter(HomeworkImage.sha256 == sha, Homework.child_id == child_id)
            .order_by(Homework.created_at)
            .first()
        )
        if dup is not None:
            hw = s.get(Homework, dup.homework_id)
            return _to_dict(hw), True
        hid = str(uuid.uuid4())
        from app.models import Child as _Child

        _child = s.get(_Child, child_id)
        hw = Homework(id=hid, child_id=child_id, created_by_user_id=created_by_user_id,
                      school_year=_child.school_year if _child is not None else None,
                      status="pendente",
                      extraction_status="processando",
                      extraction_json={"meta": {"image_sha256": sha, "hint_text": hint_text}})
        s.add(hw)
        s.flush()
        storage_key = f"original/{hid}.jpg"
        storage.put(storage_key, image_bytes, mime)
        s.add(HomeworkImage(id=str(uuid.uuid4()), homework_id=hid, storage_key=storage_key,
                            mime_type=mime, size_bytes=len(image_bytes), sha256=sha,
                            expires_at=datetime.now(timezone.utc) + timedelta(days=retention_days())))
        s.flush()
        rec = _to_dict(hw)
        rec["hint_text"] = hint_text
        return rec, False


def get_homework(homework_id: str) -> dict | None:
    with session_scope() as s:
        hw = s.get(Homework, homework_id)
        return _to_dict(hw) if hw else None


def _filtered_homeworks_query(s, child_id=None, owner_user_id=None, status=None,
                              subject=None, due_before=None, due_after=None,
                              q=None, sort="created_at", school_year=None):
    """Filtros combinados (RF-12) aplicados no SQL. Base de list/count (A4)."""
    from datetime import datetime as _dt
    from datetime import timedelta as _td
    from zoneinfo import ZoneInfo

    from sqlalchemy import func, or_

    from app.models import Child

    SP = ZoneInfo("America/Sao_Paulo")

    def _day_start(day_str: str) -> _dt:
        return _dt(int(day_str[0:4]), int(day_str[5:7]), int(day_str[8:10]),
                   tzinfo=SP)

    query = s.query(Homework)
    if child_id:
        query = query.filter_by(child_id=child_id)
    if owner_user_id is not None:
        query = query.join(Child, Child.id == Homework.child_id).filter(
            Child.owner_user_id == owner_user_id)
    if status:
        wanted = [t.strip() for t in status] if isinstance(status, (list, tuple, set)) else [status]
        query = query.filter(Homework.status.in_(wanted))
    if subject:
        query = query.filter(func.lower(Homework.subject) == subject.lower())
    if due_before:
        # dia local (SP) estritamente anterior — equivale ao [:10] anterior
        query = query.filter(Homework.due_at.is_not(None),
                             Homework.due_at < _day_start(due_before[:10]))
    if due_after:
        query = query.filter(Homework.due_at.is_not(None),
                             Homework.due_at >= _day_start(due_after[:10]) + _td(days=1))
    if q:
        needle = f"%{q.lower()}%"
        query = query.filter(or_(func.lower(Homework.title).like(needle),
                                 func.lower(Homework.statement).like(needle)))
    if school_year is not None:
        query = query.filter(Homework.school_year == school_year)
    reverse = (sort or "created_at").startswith("-")
    key = (sort or "created_at").lstrip("-")
    if key == "due_at":
        order = Homework.due_at.desc() if reverse else Homework.due_at.asc()
        # nulos por último no asc (equivale ao "9999"), por primeiro no desc
        order = order.nullsfirst() if reverse else order.nullslast()
        query = query.order_by(order, Homework.id)
    else:
        query = query.order_by(Homework.created_at)
    return query


def list_homeworks(child_id: str | None = None, owner_user_id: str | None = None,
                   status: list[str] | None = None, subject: str | None = None,
                   due_before: str | None = None, due_after: str | None = None,
                   q: str | None = None, sort: str = "created_at",
                   limit: int | None = None, offset: int = 0,
                   school_year: int | None = None) -> list[dict]:
    """Lista com filtros combinados (RF-12). due_* aceitam YYYY-MM-DD ou ISO; q busca em title/statement.

    A2: filtros no SQL (antes era full scan + filtro em Python).
    A4: paginação no SQL (limit/offset); sem limit = tudo (callers internos).
    """
    with session_scope() as s:
        query = _filtered_homeworks_query(
            s, child_id=child_id, owner_user_id=owner_user_id, status=status,
            subject=subject, due_before=due_before, due_after=due_after, q=q, sort=sort,
            school_year=school_year)
        if limit is not None:
            query = query.limit(max(0, int(limit))).offset(max(0, int(offset)))
        items = [_to_dict(hw) for hw in query.all()]
    return items


def count_homeworks(child_id: str | None = None, owner_user_id: str | None = None,
                    status: list[str] | None = None, subject: str | None = None,
                    due_before: str | None = None, due_after: str | None = None,
                    q: str | None = None, school_year: int | None = None) -> int:
    """Total com os mesmos filtros da listagem (A4: sem carregar as linhas)."""
    with session_scope() as s:
        query = _filtered_homeworks_query(
            s, child_id=child_id, owner_user_id=owner_user_id, status=status,
            subject=subject, due_before=due_before, due_after=due_after, q=q,
            school_year=school_year)
        return query.order_by(None).count()


def today_overview(owner_user_id: str, child_id: str | None = None, date: str | None = None) -> dict:
    """Dashboard Hoje (RF-11): tarefas vencendo hoje, atrasadas e agendadas p/ hoje. Data SP YYYY-MM-DD."""
    from datetime import datetime as _dt

    from app.core.db import TZ

    today = (date or _dt.now(TZ).isoformat())[:10]
    items = list_homeworks(child_id=child_id, owner_user_id=owner_user_id)

    def _item(r: dict) -> dict:
        return {"id": r["homework_id"], "child_id": r["child_id"], "subject": r.get("subject"),
                "title": r.get("title"), "due_at": r.get("due_at"), "status": r.get("status"),
                "extraction_confidence": r.get("confidence"),
                "estimated_minutes": r.get("estimated_minutes"),
                "scheduled_start": r.get("scheduled_start")}

    due_today = [_item(r) for r in items if r.get("due_at") and _sp_day(r.get("due_at")) == today
                 and r.get("status") not in TERMINAL]
    overdue = [_item(r) for r in items if r.get("status") == "atrasada"
               or (r.get("due_at") and (_sp_day(r.get("due_at")) or "") < today
                   and r.get("status") in ("pendente", "agendada", "em_andamento"))]
    scheduled = [_item(r) for r in items if r.get("scheduled_start") and _sp_day(r.get("scheduled_start")) == today
                 and r.get("status") not in TERMINAL]
    return {"date": today, "due_today": due_today, "overdue": overdue, "scheduled_today": scheduled}


def export_csv(owner_user_id: str, child_id: str | None = None, status=None, subject: str | None = None,
               due_before: str | None = None, due_after: str | None = None,
               q: str | None = None, sort: str = "created_at", max_rows: int = 5000) -> str:
    """CSV UTF-8 (RF-12) com os mesmos filtros da listagem. Chamador adiciona BOM p/ Excel."""
    import csv as _csv
    import io as _io

    items = list_homeworks(child_id=child_id, owner_user_id=owner_user_id, status=status,
                           subject=subject, due_before=due_before, due_after=due_after,
                           q=q, sort=sort, limit=max_rows)
    buf = _io.StringIO()
    w = _csv.writer(buf)
    w.writerow(["id", "child_id", "subject", "title", "due_at", "status",
                "scheduled_start", "estimated_minutes", "priority"])
    for r in items:
        w.writerow([r["homework_id"], r["child_id"], r.get("subject") or "",
                    r.get("title") or "", r.get("due_at") or "", r.get("status"),
                    r.get("scheduled_start") or "", r.get("estimated_minutes") or "",
                    r.get("priority", 1)])
    return buf.getvalue()


def homework_owner_id(homework_id: str) -> str | None:
    """Dono da tarefa via criança. None se tarefa/criança inexistente."""
    from app.models import Child

    with session_scope() as s:
        hw = s.get(Homework, homework_id)
        if hw is None:
            return None
        c = s.get(Child, hw.child_id)
        return c.owner_user_id if c else None


def owned_by(homework_id: str, owner_user_id: str) -> bool:
    return homework_owner_id(homework_id) == owner_user_id


def _parse_result_due(due_str: str | None):
    """due_at do modelo (YYYY-MM-DD) → DateTime SP 23:59; None → None."""
    if not due_str:
        return None
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/Sao_Paulo")
    try:
        return datetime(int(due_str[0:4]), int(due_str[5:7]), int(due_str[8:10]), 23, 59, tzinfo=tz)
    except Exception:
        return None


def _matching_class_starts(child_id: str, want_n: str, weekday: int) -> list[int]:
    """Inícios de aula (minutos) da matéria no dia da semana, ordenados. [] sem match."""
    from app.services.textnorm import normalize_subject
    from app.tasks import routine as _R

    starts = []
    for s in _R.list_schedules(child_id):
        if int(s.get("weekday", -1)) != weekday:
            continue
        if normalize_subject(s.get("subject") or "")[0] != want_n:
            continue
        try:
            h, m = str(s.get("start_time") or "").split(":")[:2]
            starts.append(int(h) * 60 + int(m))
        except (ValueError, AttributeError):
            continue
    return sorted(starts)


def _want_subject(subject: str | None) -> str | None:
    """Matéria normalizada p/ match na grade. None se genérica/ausente."""
    from app.services.textnorm import normalize_subject

    if not subject:
        return None
    want, _ = normalize_subject(subject)
    if want in ("Outro", "Aula"):
        return None
    return normalize_subject(want)[0]


def snap_due_to_grade(child_id: str, subject: str | None, due) -> object:
    """Ajusta data explícita p/ o início da aula da matéria naquele dia (SP).

    Sem aula casando (ou sem matéria/grade), devolve `due` inalterado
    (fallback 23:59 preservado). `due` aceita datetime ou ISO.
    """
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    if due is None:
        return None
    want_n = _want_subject(subject)
    if want_n is None:
        return due
    try:
        dt = _dt.fromisoformat(str(due)) if not isinstance(due, datetime) else due
    except Exception:
        return due
    tz = ZoneInfo("America/Sao_Paulo")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    else:
        dt = dt.astimezone(tz)
    starts = _matching_class_starts(child_id, want_n, dt.date().weekday())
    if not starts:
        return due
    h, m = divmod(starts[0], 60)
    return dt.replace(hour=h, minute=m, second=0, microsecond=0)


def infer_due_from_grade(child_id: str, subject: str | None, now=None):
    """Próxima aula da matéria → início da aula (fallback 23:59 sem match — nunca ocorre aqui).

    Ordem de resolução da entrega: 1) data do professor na foto (ajustada por
    `snap_due_to_grade`), 2) esta inferência, 3) null (horizonte +7d + revisão manual).

    Aula de HOJE só conta se ainda não começou (bug 2026-09-24: foto 15:15
    com aula 13:00-13:40 inferia entrega hoje; 'para casa' é sempre p/ a
    próxima aula, nunca p/ aula em andamento ou já terminada).
    """
    from datetime import datetime as _dt
    from datetime import timedelta as _td
    from zoneinfo import ZoneInfo

    want_n = _want_subject(subject)
    if want_n is None:
        return None
    now = now or _dt.now(ZoneInfo("America/Sao_Paulo"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
    now_hm = now.hour * 60 + now.minute

    for delta in range(14):
        day = (now + _td(days=delta)).date()
        starts = [s for s in _matching_class_starts(child_id, want_n, day.weekday())
                  if delta != 0 or s > now_hm]
        if not starts:
            continue
        h, m = divmod(starts[0], 60)
        return _dt(day.year, day.month, day.day, h, m,
                   tzinfo=ZoneInfo("America/Sao_Paulo"))
    return None


def _apply_result(hw, result, infer: bool = True):
    """Preenche Homework a partir de ExtractionResult (primária ou irmã)."""
    hw.subject = result.subject
    hw.title = result.title
    hw.statement = result.statement
    hw.due_at = snap_due_to_grade(hw.child_id, hw.subject, _parse_result_due(result.due_at))
    hw.estimated_minutes = result.estimated_minutes
    hw.priority = result.priority
    hw.extraction_confidence = result.confidence
    hw.extraction_status = result.extraction_status
    hw.extraction_json = result.model_dump()
    if hw.due_at is not None and _to_utc_naive(hw.due_at) < _to_utc_naive(
            datetime.now(timezone.utc)):
        hw.due_at = None
        hw.extraction_status = "baixa_confianca"
        meta = dict((hw.extraction_json or {}).get("meta", {}))
        meta["due_rejected"] = result.due_at
        hw.extraction_json = {**(hw.extraction_json or {}), "meta": meta}
    if infer and hw.due_at is None and hw.subject:
        inferred = infer_due_from_grade(hw.child_id, hw.subject)
        if inferred is not None:
            hw.due_at = inferred
            hw.extraction_status = "baixa_confianca"
            meta = dict((hw.extraction_json or {}).get("meta", {}))
            meta["due_inferred_from"] = "grade"
            hw.extraction_json = {**(hw.extraction_json or {}), "meta": meta}


def run_extraction(homework_id: str, client=None) -> dict | None:
    """Background: storage→anonimiza→OpenRouter→atualiza registro. Idempotente por homework_id.

    Multi-tarefa (2026-09-28): foto de agenda com N 'para casa' cria N Homeworks
    (primária + irmãs com a mesma imagem). 1 chamada LLM por foto.
    """
    from app.services.vision_openrouter import ExtractionFailed, OpenRouterRateLimited, extract_homework

    sibling_ids: list[str] = []
    with session_scope() as s:
        hw = s.get(Homework, homework_id)
        if hw is None:
            return None
        if hw.extraction_status in ("ok", "baixa_confianca", "descartada"):
            return _to_dict(hw)
        _bump_attempts(hw)
        img = s.query(HomeworkImage).filter_by(homework_id=homework_id).first()
        if img is None:
            hw.extraction_status = "falhou"
            s.flush()
            return _to_dict(hw)
        try:
            image_bytes = get_storage().get(img.storage_key)
        except KeyError:
            hw.extraction_status = "falhou"
            meta = dict((hw.extraction_json or {}).get("meta", {}))
            meta["last_error"] = "IMAGE_MISSING no storage"
            hw.extraction_json = {**(hw.extraction_json or {}), "meta": meta}
            s.flush()
            return _to_dict(hw)
        hint = (hw.extraction_json or {}).get("meta", {}).get("hint_text")
        try:
            # Seam estável: testes mockam extract_homework (singular).
            # Multi-tarefa via meta['siblings'] (1 chamada LLM).
            result = extract_homework(image_bytes, hint_text=hint, client=client)
            siblings_raw = list((result.meta or {}).get("siblings") or [])
            results = [result]
            if siblings_raw:
                from app.schemas.extraction import ExtractionResult as _ER

                for sib_dict in siblings_raw:
                    try:
                        results.append(_ER(**sib_dict) if isinstance(sib_dict, dict) else sib_dict)
                    except Exception:
                        continue
        except OpenRouterRateLimited as exc:
            hw.extraction_status = "processando"
            meta = dict((hw.extraction_json or {}).get("meta", {}))
            meta["last_error"] = f"RATE_LIMITED: {exc}"
            hw.extraction_json = {**(hw.extraction_json or {}), "meta": meta}
            s.flush()
            return _to_dict(hw)
        except ExtractionFailed as exc:
            hw.extraction_status = "falhou"
            meta = dict((hw.extraction_json or {}).get("meta", {}))
            meta["last_error"] = str(exc)
            meta["failed_model"] = _current_model()
            hw.extraction_json = {**(hw.extraction_json or {}), "meta": meta}
            s.flush()
            try:
                from datetime import datetime as _dt

                from app.core.db import TZ as _TZ
                from app.tasks.notify import _upsert

                _upsert(s, "extracao_falhou", homework_id, hw.child_id, _dt.now(_TZ))
                s.flush()
            except Exception:
                pass
            return _to_dict(hw)
        result = results[0]
        if not result.is_homework:
            hw.extraction_status = "descartada"
            hw.extraction_confidence = result.confidence
            s.flush()
            return _to_dict(hw)
        _apply_result(hw, result)
        # irmãs: mesma foto, matérias restantes (mesmo child/dono)
        for extra in results[1:]:
            if not extra.is_homework:
                continue
            nid = str(uuid.uuid4())
            sib = Homework(id=nid, child_id=hw.child_id, created_by_user_id=hw.created_by_user_id,
                           school_year=hw.school_year,
                           status="pendente", extraction_status="processando",
                           extraction_json={"meta": {"image_sha256": extra.meta.get("image_sha256"),
                                                     "sibling_of": homework_id}})
            s.add(sib)
            s.flush()
            _apply_result(sib, extra)
            try:
                storage_key = f"original/{nid}.jpg"
                get_storage().put(storage_key, image_bytes, img.mime_type or "image/jpeg")
                s.add(HomeworkImage(id=str(uuid.uuid4()), homework_id=nid, storage_key=storage_key,
                                    mime_type=img.mime_type or "image/jpeg",
                                    size_bytes=len(image_bytes),
                                    sha256=extra.meta.get("image_sha256") or sha256_bytes(image_bytes),
                                    expires_at=datetime.now(timezone.utc) + timedelta(days=retention_days())))
            except Exception:
                pass
            s.flush()
            sibling_ids.append(nid)
        # registra vínculo no JSON da primária (auditoria)
        if sibling_ids:
            meta = dict((hw.extraction_json or {}).get("meta", {}))
            meta["sibling_ids"] = sibling_ids
            hw.extraction_json = {**(hw.extraction_json or {}), "meta": meta}
            s.flush()
        s.flush()
        rec = _to_dict(hw)
        if sibling_ids:
            rec["sibling_ids"] = sibling_ids
    try:
        from app.tasks import notify as _N

        _N.schedule_for_homework(homework_id)
        for nid in sibling_ids:
            try:
                _N.schedule_for_homework(nid)
            except Exception:
                continue
    except Exception:
        pass
    return rec


def _to_utc_naive(dt):
    """Compara instantes sem depender do fuso devolvido pelo driver (sqlite=naive, pg=aware)."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _attempts(hw) -> int:
    return int((hw.extraction_json or {}).get("meta", {}).get("attempts", 0))


def _bump_attempts(hw) -> int:
    meta = dict((hw.extraction_json or {}).get("meta", {}))
    meta["attempts"] = _attempts(hw) + 1
    hw.extraction_json = {**(hw.extraction_json or {}), "meta": meta}
    return meta["attempts"]


def _current_model() -> str | None:
    try:
        from app.core.config import get_settings

        return get_settings().OPENROUTER_MODEL
    except Exception:
        return None


def _should_skip_retry(hw_dict: dict, current_model: str | None) -> bool:
    """404 No-endpoints no MESMO modelo = erro de config (nunca se autocura):
    o beat não queima tentativas nem chamadas nele. Modelo diferente (ou sem
    registro) mantém a retentativa normal."""
    meta = (hw_dict.get("extraction_json") or {}).get("meta", {})
    if "No endpoints" not in str(meta.get("last_error") or ""):
        return False
    failed_model = meta.get("failed_model")
    return failed_model is not None and failed_model == current_model


MAX_AUTO_ATTEMPTS = 3  # disjuntor: além disso só manual (reprocess) — protege créditos


def retry_stale_extractions(now: datetime | None = None, older_than_minutes: int = 5) -> int:
    """Beat: reexecuta extrações travadas em processando/falhou além da janela. Nunca derruba o tick."""
    from datetime import timedelta as _td

    now_utc = _to_utc_naive(now or datetime.now(timezone.utc))
    cutoff = now_utc - _td(minutes=older_than_minutes)
    retried = 0
    with session_scope() as s:
        rows = s.query(Homework).filter(
            Homework.extraction_status.in_(["processando", "falhou"])).all()
        stale_ids = []
        for hw in rows:
            created = _to_utc_naive(hw.created_at)
            if created is not None and created <= cutoff:
                stale_ids.append(hw.id)
    for hid in stale_ids:
        try:
            with session_scope() as s:
                hw = s.get(Homework, hid)
                if hw is None or _attempts(hw) >= MAX_AUTO_ATTEMPTS:
                    continue
                if _should_skip_retry(_to_dict(hw), _current_model()):
                    continue
                _bump_attempts(hw)
            run_extraction(hid)
            retried += 1
        except Exception:
            continue
    return retried


# US$/1M tokens por modelo (OpenRouter). Desconhecido → custo 0 (visível como unknown).
MODEL_RATES = {
    "nex-agi/nex-n2.5-mini": (0.025, 0.10),
    "nex-agi/nex-n2.5-mini:free": (0.0, 0.0),
    "meta/muse-spark-1.3-contributor": (0.025, 0.10),
    "meta/muse-spark-1.3-contributor:free": (0.0, 0.0),
}


def usage_summary(owner_user_id: str) -> dict:
    """Soma tokens e estima custo das extrações do dono (visibilidade de gasto)."""
    from app.models import Child

    extractions = prompt_total = completion_total = 0
    total_cost = 0.0
    with session_scope() as s:
        rows = (
            s.query(Homework)
            .join(Child, Child.id == Homework.child_id)
            .filter(Child.owner_user_id == owner_user_id)
            .all()
        )
        for hw in rows:
            meta = (hw.extraction_json or {}).get("meta", {})
            pt, ct = meta.get("prompt_tokens"), meta.get("completion_tokens")
            if pt is None and ct is None:
                continue
            extractions += 1
            prompt_total += int(pt or 0)
            completion_total += int(ct or 0)
            rate_in, rate_out = MODEL_RATES.get(meta.get("engine", ""), (0.0, 0.0))
            total_cost += int(pt or 0) / 1_000_000 * rate_in
            total_cost += int(ct or 0) / 1_000_000 * rate_out
    return {"extractions": extractions, "prompt_tokens": prompt_total,
            "completion_tokens": completion_total,
            "estimated_cost_usd": round(total_cost, 6)}


def clear_store() -> None:
    """Apenas testes."""
    from app.core.storage import get_storage as _get_storage
    with session_scope() as s:
        imgs = s.query(HomeworkImage).all()
        keys = [i.storage_key for i in imgs]
        s.query(HomeworkImage).delete()
        s.query(Homework).delete()
    storage = _get_storage()
    for k in keys:
        try:
            storage.delete(k)
        except Exception:
            pass


def purge_expired_images(now: datetime | None = None) -> int:
    """Cron LGPD/RNF-11: apaga bytes + linha de imagens com expires_at vencido. Retorna removidas."""
    now = now or datetime.now(timezone.utc)
    storage = get_storage()
    removed = 0
    with session_scope() as s:
        rows = s.query(HomeworkImage).all()
        for img in rows:
            exp = as_aware(img.expires_at)
            if exp is not None and exp <= now:
                try:
                    storage.delete(img.storage_key)
                except Exception:
                    pass
                s.delete(img)
                removed += 1
    return removed


def update_homework_fields(homework_id: str, **fields) -> dict:
    """Edição humana (RF-06). Valida; preencher críticos promove baixa_confianca → ok."""
    allowed = {"due_at", "subject", "title", "statement", "estimated_minutes", "priority"}
    with session_scope() as s:
        hw = s.get(Homework, homework_id)
        if hw is None:
            raise KeyError(homework_id)
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(f"campo não editável: {k}")
            if k == "due_at" and isinstance(v, str):
                parsed = _parse_due(v, None)
                if v is not None and parsed is None:
                    raise ValueError(f"due_at inválida: {v!r} (use YYYY-MM-DD ou ISO)")
                v = parsed
            if k == "priority" and v is not None and int(v) not in (0, 1, 2):
                raise ValueError("priority deve ser 0, 1 ou 2")
            if k == "estimated_minutes" and v is not None and int(v) <= 0:
                raise ValueError("estimated_minutes deve ser > 0")
            setattr(hw, k, v)
        if hw.subject and hw.due_at and hw.extraction_status == "baixa_confianca":
            hw.extraction_status = "ok"
        s.flush()
        return _to_dict(hw)


# --- FSM de status (SPECS §4.6 v1.1, PRD RF-09) ---
TRANSITIONS: dict[str, list[str]] = {
    "pendente": ["agendada", "em_andamento", "cancelada", "atrasada"],
    "agendada": ["em_andamento", "cancelada", "atrasada"],
    "em_andamento": ["concluida", "nao_realizada"],
    "atrasada": ["concluida", "nao_realizada", "cancelada"],
    "concluida": ["arquivada"],
    "nao_realizada": ["arquivada"],
    "cancelada": ["arquivada"],
    "arquivada": [],
}

TERMINAL = {"concluida", "nao_realizada", "cancelada", "arquivada"}


class StatusConflict(Exception):
    def __init__(self, current: str, attempted: str):
        self.current = current
        self.attempted = attempted
        self.allowed = TRANSITIONS.get(current, [])
        super().__init__(f"{current} -> {attempted} inválido")


def transition_homework(homework_id: str, new_status: str) -> dict:
    """Transição validada pela FSM. Levanta StatusConflict fora da matriz, KeyError se inexistente.

    Entrada em status terminal cancela lembretes scheduled restantes
    (nada a cobrar de tarefa concluída/cancelada — bug 2026-09-24).
    """
    with session_scope() as s:
        hw = s.get(Homework, homework_id)
        if hw is None:
            raise KeyError(homework_id)
        current = hw.status or "pendente"
        if new_status != current:
            if new_status not in TRANSITIONS.get(current, []):
                raise StatusConflict(current, new_status)
            hw.status = new_status
            hw.updated_at = datetime.now(timezone.utc)
            s.flush()
        rec = _to_dict(hw)
    if rec.get("status") in TERMINAL:
        try:
            from app.tasks import notify as _N

            _N.cancel_scheduled(homework_id)
        except Exception:
            pass
    return rec


def mark_overdue(now: str | None = None) -> list[str]:
    """Beat: pendente|agendada com due_at passado → atrasada. Nunca toca finalizadas."""
    from datetime import datetime as _dt

    marked: list[str] = []
    with session_scope() as s:
        rows = s.query(Homework).filter(Homework.status.in_(["pendente", "agendada"])).all()
        today = _sp_day(now or _dt.now().astimezone().isoformat()) or (now or _dt.now().astimezone().isoformat())[:10]
        for hw in rows:
            if not hw.due_at:
                continue
            try:
                due_day = _sp_day(hw.due_at)
                if due_day is not None and due_day < today:
                    hw.status = "atrasada"
                    hw.updated_at = _dt.now(timezone.utc)
                    marked.append(hw.id)
            except Exception:
                continue
    return marked


# --- Sugestões (SPECS §3.8 §3.9, RF-05/RF-06) ---
def _parse_due(due, tz):
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    tzinfo = ZoneInfo("America/Sao_Paulo") if tz is None else tz
    if due is None:
        return None
    if isinstance(due, datetime):
        dt = due
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tzinfo)
        return dt
    s = str(due)
    try:
        if len(s) == 10:  # YYYY-MM-DD → 23:59 local
            return _dt(int(s[0:4]), int(s[5:7]), int(s[8:10]), 23, 59, tzinfo=tzinfo)
        dt = _dt.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tzinfo)
        return dt
    except Exception:
        return None


def get_suggestions(homework_id: str, limit: int = 5, now=None, schedules=None, activities=None,
                    availability=None) -> list[dict]:
    """Calcula slots via scheduling.suggest_slots e serializa p/ API. Levanta KeyError se inexistente.

    Se schedules/activities/availability não forem passados, usa a rotina real da criança (RF-08).
    """
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    from app.services.scheduling import suggest_slots

    rec = get_homework(homework_id)
    if rec is None:
        raise KeyError(homework_id)
    if schedules is None or activities is None or availability is None:
        try:
            from app.tasks import routine as _R

            child_id = rec.get("child_id")
            if schedules is None:
                schedules = [
                    {"weekday": s["weekday"], "start_time": s["start_time"],
                     "end_time": s["end_time"], "kind": s.get("kind", "aula")}
                    for s in _R.list_schedules(child_id)
                ]
            if activities is None:
                activities = [
                    {"title": a.get("title") or "atividade",
                     "weekday": a["weekday"], "start_time": a["start_time"], "end_time": a["end_time"],
                     "travel_before_min": a.get("travel_before_min", 0),
                     "travel_after_min": a.get("travel_after_min", 0),
                     "is_blocking": a.get("is_blocking", True)}
                    for a in _R.list_activities(child_id)
                    if a.get("weekday") is not None
                ]
            if availability is None:
                availability = [
                    {"weekday": w["weekday"], "start_time": w["start_time"], "end_time": w["end_time"],
                     "kind": w.get("kind", "available"), "week_parity": w.get("week_parity"),
                     "date": w.get("date")}
                    for w in _R.list_availability(child_id)
                ]
        except Exception:
            schedules = schedules or []
            activities = activities or []
            availability = availability or []
    tz = ZoneInfo("America/Sao_Paulo")
    now = now or _dt.now(tz)
    due = _parse_due(rec.get("due_at"), tz)
    due_inferred = False
    if due is None and rec.get("subject"):
        # fallback p/ tarefas antigas (extraídas antes da inferência): não persiste,
        # só ancora o horizonte; a confirmação continua na revisão
        inferred = infer_due_from_grade(rec.get("child_id"), rec.get("subject"), now=now)
        if inferred is not None:
            due, due_inferred = inferred, True
    due = due or (now + __import__("datetime").timedelta(days=7))
    hw = {
        "due_at": due,
        "estimated_minutes": int(rec.get("estimated_minutes") or 30),
        "priority": int(rec.get("priority") or 1),
        "subject": rec.get("subject") or "Outro",
    }
    slots = suggest_slots(hw, schedules=schedules or [], activities=activities or [],
                          availability=availability or [], now=now, limit=limit)
    out = [
        {
            "rank": s["rank"],
            "start_at": s["start_at"].isoformat(),
            "end_at": s["end_at"].isoformat(),
            "score": s["score"],
            "reason": s["reason"],
        }
        for s in slots
    ]
    if due_inferred and out:
        out[0]["reason"] += "; entrega inferida da grade (confirme na revisão)"
    return out


def accept_suggestion(homework_id: str, start_at_iso: str) -> dict:
    """Agenda o slot escolhido (deve estar entre as sugestões atuais)."""
    rec = get_homework(homework_id)
    if rec is None:
        raise KeyError(homework_id)
    try:
        suggestions = get_suggestions(homework_id, limit=5)
    except KeyError:
        raise
    match = next((s for s in suggestions if s["start_at"] == start_at_iso), None)
    if match is None:
        raise StatusConflict(rec.get("status", "pendente"), f"slot:{start_at_iso}")
    with session_scope() as s:
        hw = s.get(Homework, homework_id)
        hw.scheduled_start = _parse_due(match["start_at"], None)
        hw.scheduled_end = _parse_due(match["end_at"], None)
        s.flush()
    if rec.get("status") == "pendente":
        transition_homework(homework_id, "agendada")
    try:
        from app.tasks import notify as _N

        _N.schedule_for_homework(homework_id)
    except Exception:
        pass
    return get_homework(homework_id)
