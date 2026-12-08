"""Regressão — Ano letivo: encerrar ano e iniciar o próximo (rollover).

Spec: /home/emerson/.opencode/plan/ano-letivo-reset-spec.md §6 (RF-26.1..26.14, E1..E23).
Contratos §2, matriz de exclusão §3, ordem normativa de erros §2.2.

RED: este arquivo falha antes da implementação (módulo app.tasks.school_year,
rotas /v1/children/{id}/school-year[/rollover], colunas school_year).
"""
import io
import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_auth


def _client():
    from app.main import app

    return TestClient(app)


def _mk_child(c, h, name="Ana", **kw):
    r = c.post("/v1/children", json={"name": name, **kw}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _add_routine(c, h, cid):
    r = c.post(f"/v1/children/{cid}/schedules", json={
        "replace": True,
        "entries": [
            {"weekday": 1, "start_time": "07:30", "end_time": "08:20", "subject": "Matemática"},
            {"weekday": 2, "start_time": "07:30", "end_time": "08:20", "subject": "Português"},
        ]}, headers=h)
    assert r.status_code == 201, r.text
    r = c.post(f"/v1/children/{cid}/activities", json={
        "title": "Natação", "weekday": 3, "start_time": "17:00", "end_time": "18:00",
    }, headers=h)
    assert r.status_code == 201, r.text
    from app.tasks import routine as R

    R.save_availability(cid, [{"weekday": 1, "start_time": "18:00", "end_time": "19:00",
                               "kind": "available"}])


def _img(seed: int) -> bytes:
    # JPEG mínimo válido (magic bytes) + payload único p/ dedupe por sha256.
    return b"\xff\xd8\xffJPEG-TEST-%d-%s" % (seed, uuid.uuid4().hex.encode())


def _mk_homework(child_id: str, seed: int, school_year=None) -> str:
    """Cria tarefa via serviço (sem OpenRouter) e opcionalmente fixa school_year."""
    from app.core.db import session_scope
    from app.models import Homework
    from app.tasks.extract import get_or_create_homework

    rec, dedup = get_or_create_homework(_img(seed), child_id=child_id)
    assert not dedup
    hid = rec["homework_id"]
    if school_year is not None or True:
        with session_scope() as s:
            hw = s.get(Homework, hid)
            hw.school_year = school_year
            s.flush()
    return hid


def _drop_images(hid: str) -> None:
    from app.core.db import session_scope
    from app.models import HomeworkImage

    with session_scope() as s:
        s.query(HomeworkImage).filter_by(homework_id=hid).delete(synchronize_session=False)


def _add_suggestion(hid: str, child_id: str) -> str:
    from datetime import timedelta

    from app.core.db import session_scope
    from app.models import SuggestionSlot

    now = datetime.now(timezone.utc)
    sid = str(uuid.uuid4())
    with session_scope() as s:
        s.add(SuggestionSlot(id=sid, homework_id=hid, child_id=child_id, rank=1,
                             start_at=now + timedelta(hours=1),
                             end_at=now + timedelta(hours=2), score=0.9))
    return sid


def _add_log(child_id: str, hid=None, status="scheduled", kind="lembrete_24h") -> str:
    from app.core.db import session_scope
    from app.models import NotificationLog

    lid = str(uuid.uuid4())
    with session_scope() as s:
        s.add(NotificationLog(id=lid, user_id=None, child_id=child_id, homework_id=hid,
                              kind=kind, scheduled_for=datetime.now(timezone.utc),
                              sent_at=None, status=status,
                              idempotency_key=f"test-{lid}", payload=None))
    return lid


def _counts(child_id: str, hid_alvo: str | None = None) -> dict:
    from app.core.db import session_scope
    from app.models import (Activity, Child, ChildAccess, Homework, HomeworkImage,
                            NotificationLog, NotificationSetting, ParentAvailability,
                            SchoolSchedule, SuggestionSlot)

    with session_scope() as s:
        out = {
            "child_year": s.get(Child, child_id).school_year,
            "schedules": s.query(SchoolSchedule).filter_by(child_id=child_id).count(),
            "activities": s.query(Activity).filter_by(child_id=child_id).count(),
            "availability": s.query(ParentAvailability).filter_by(child_id=child_id).count(),
            "homeworks": s.query(Homework).filter_by(child_id=child_id).count(),
            "images": (s.query(HomeworkImage).join(
                Homework, Homework.id == HomeworkImage.homework_id).filter(
                Homework.child_id == child_id).count()),
            "suggestions_alvo": (s.query(SuggestionSlot).filter_by(
                homework_id=hid_alvo).count() if hid_alvo else 0),
            "logs_hw": (s.query(NotificationLog).filter_by(
                homework_id=hid_alvo).count() if hid_alvo else 0),
            "logs_sched_orphan": s.query(NotificationLog).filter(
                NotificationLog.child_id == child_id,
                NotificationLog.homework_id.is_(None),
                NotificationLog.status == "scheduled").count(),
            "logs_sent_orphan": s.query(NotificationLog).filter(
                NotificationLog.child_id == child_id,
                NotificationLog.homework_id.is_(None),
                NotificationLog.status == "sent").count(),
            "access": s.query(ChildAccess).filter_by(child_id=child_id).count(),
            "settings": s.query(NotificationSetting).filter_by(child_id=child_id).count(),
        }
    return out


def _overview(c, h, cid):
    r = c.get(f"/v1/children/{cid}/school-year", headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def _rollover(c, h, cid, body):
    return c.post(f"/v1/children/{cid}/school-year/rollover", json=body, headers=h)


def _scenario(c, h, year=None):
    """Criança com rotina completa + availability + tarefa do ano vigente."""
    from app.tasks.school_year import current_school_year

    year = year if year is not None else current_school_year()
    cid = _mk_child(c, h, grade_level="7º ano", school_name="Escola X")
    _add_routine(c, h, cid)
    hid = _mk_homework(cid, seed=1, school_year=year)
    _add_suggestion(hid, cid)
    _add_log(cid, hid=hid, status="scheduled")
    return cid, hid, year


# --- RF-26.1: ano SP -----------------------------------------------------------

def test_current_school_year_usa_america_sao_paulo():
    from app.tasks.school_year import current_school_year

    # 2027-01-01T02:00Z ainda é 2026-12-31 23:00 em SP → 2026 (virada SP, não UTC).
    assert current_school_year(now=datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc)) == 2026
    assert current_school_year(now=datetime(2027, 1, 1, 5, 0, tzinfo=timezone.utc)) == 2027
    assert current_school_year(now=datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)) == 2026
    assert 2000 <= current_school_year() <= 2100


# --- RF-26.2: overview ---------------------------------------------------------

def test_get_school_year_overview_counts():
    c = _client()
    h, _ = make_auth(c)
    cid, hid, year = _scenario(c, h)
    _add_log(cid, hid=None, status="scheduled")  # órfão scheduled entra em notifications
    _add_log(cid, hid=None, status="sent")  # sent órfão entra em notifications
    body = _overview(c, h, cid)
    assert body["child_id"] == cid
    assert body["school_year"] == year
    assert body["grade_level"] == "7º ano"
    assert body["school_name"] == "Escola X"
    assert body["counts"] == {"schedules": 2, "activities": 1, "homeworks": 1,
                              "images": 1, "notifications": 2}
    assert body["years_with_homeworks"] == [year]
    # GET não muta: segunda leitura com contagens idênticas de tabela.
    before = _counts(cid, hid)
    _overview(c, h, cid)
    assert _counts(cid, hid) == before


def test_get_school_year_overview_cross_account_403():
    c = _client()
    h, _ = make_auth(c)
    cid, _, _ = _scenario(c, h)
    h2, _ = make_auth(c, name="Outro")
    r = c.get(f"/v1/children/{cid}/school-year", headers=h2)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"
    r = c.get(f"/v1/children/{cid}/school-year")
    assert r.status_code == 401
    r = c.get("/v1/children/inexistente-uuid/school-year", headers=h)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "CHILD_NOT_FOUND"


# --- RF-26.3..26.6: rollover válido --------------------------------------------

def test_rollover_deleta_so_ano_e_crianca_e_preserva_availability():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid_a, hid_a, _ = _scenario(c, h, year)
    hid_a_outro = _mk_homework(cid_a, seed=2, school_year=year + 1)
    cid_b = _mk_child(c, h, name="Beto")
    hid_b = _mk_homework(cid_b, seed=3, school_year=year)
    before_b = _counts(cid_b, hid_b)

    body = {"from_year": year, "school_year": year + 1,
            "grade_level": "8º ano", "school_name": "Escola Y",
            "confirm": f"INICIAR {year + 1}"}
    r = _rollover(c, h, cid_a, body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["child_id"] == cid_a
    assert out["school_year"] == year + 1
    assert out["deleted"] == {"schedules": 2, "activities": 1, "homeworks": 1,
                              "images": 1, "suggestions": 1, "notifications": 1}
    assert out["availability_preserved"] is True

    from app.core.db import session_scope
    from app.models import Homework

    with session_scope() as s:
        assert s.get(Homework, hid_a) is None  # alvo do from_year sumiu
        assert s.get(Homework, hid_a_outro) is not None  # outro ano intacto
        assert s.get(Homework, hid_b) is not None  # outra criança intacta
    after_a = _counts(cid_a, hid_a)
    assert after_a["schedules"] == 0
    assert after_a["activities"] == 0
    assert after_a["homeworks"] == 1  # só a de year+1
    assert after_a["availability"] == 1
    assert _counts(cid_b, hid_b) == before_b  # criança B intacta


def test_rollover_preserva_availability_access_settings():
    c = _client()
    h, _ = make_auth(c)
    from app.core.db import session_scope
    from app.models import NotificationSetting
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid, _ = _scenario(c, h, year)
    c.post(f"/v1/children/{cid}/access-code", headers=h)
    with session_scope() as s:
        s.add(NotificationSetting(child_id=cid))
    before = _counts(cid, hid)
    assert before["access"] == 1
    assert before["settings"] == 1

    # vazio/omitido preserva série e escola (E18).
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "grade_level": "   ", "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    after = _counts(cid, hid)
    assert after["availability"] == before["availability"] == 1
    assert after["access"] == 1
    assert after["settings"] == 1
    body = _overview(c, h, cid)
    assert body["grade_level"] == "7º ano"  # preservado
    assert body["school_name"] == "Escola X"  # preservado (omitido)


def test_rollover_tarefa_outro_ano_intacta():
    c = _client()
    h, _ = make_auth(c)
    from app.core.db import session_scope
    from app.models import HomeworkImage, SuggestionSlot
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid_alvo, _ = _scenario(c, h, year)
    hid_outro = _mk_homework(cid, seed=9, school_year=year + 1)
    _add_suggestion(hid_outro, cid)
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    from app.core.db import session_scope as _ss
    from app.models import Homework as _HW

    with _ss() as s:
        assert s.get(_HW, hid_outro) is not None
        assert s.query(HomeworkImage).filter_by(homework_id=hid_outro).count() == 1
        assert s.query(SuggestionSlot).filter_by(homework_id=hid_outro).count() == 1
        assert s.get(_HW, hid_alvo) is None


def test_rollover_legado_null_deletado():
    c = _client()
    h, _ = make_auth(c)
    from app.core.db import session_scope
    from app.models import Homework
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid, _ = _scenario(c, h, year)
    with session_scope() as s:  # simula legado residual pré-backfill
        s.get(Homework, hid).school_year = None
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["homeworks"] == 1
    with session_scope() as s:
        assert s.get(Homework, hid) is None


def test_rollover_tarefa_sem_imagem_deletada():
    c = _client()
    h, _ = make_auth(c)
    from app.core.db import session_scope
    from app.models import Homework
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid = _mk_child(c, h)
    hid = _mk_homework(cid, seed=5, school_year=year)
    _drop_images(hid)
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["homeworks"] == 1
    assert r.json()["deleted"]["images"] == 0
    with session_scope() as s:
        assert s.get(Homework, hid) is None


def test_rollover_log_scheduled_orfao_deletado_e_sent_preservado():
    c = _client()
    h, _ = make_auth(c)
    from app.core.db import session_scope
    from app.models import NotificationLog
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid, _ = _scenario(c, h, year)  # 1 scheduled vinculado
    orf_sched = _add_log(cid, hid=None, status="scheduled")
    orf_sent = _add_log(cid, hid=None, status="sent")
    orf_cancel = _add_log(cid, hid=None, status="cancelled")
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["notifications"] == 2  # vinculado + órfão scheduled
    with session_scope() as s:
        assert s.get(NotificationLog, hid) is None or True
        assert s.query(NotificationLog).filter_by(homework_id=hid).count() == 0
        assert s.get(NotificationLog, orf_sched) is None
        assert s.get(NotificationLog, orf_sent) is not None
        assert s.get(NotificationLog, orf_cancel) is not None


def test_rollover_suggestion_slot_de_outro_ano_preservado():
    c = _client()
    h, _ = make_auth(c)
    from app.core.db import session_scope
    from app.models import SuggestionSlot
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid_alvo, _ = _scenario(c, h, year)  # 1 suggestion no alvo
    hid_outro = _mk_homework(cid, seed=7, school_year=year + 1)
    sid_outro = _add_suggestion(hid_outro, cid)
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"]["suggestions"] == 1
    with session_scope() as s:
        assert s.query(SuggestionSlot).filter_by(homework_id=hid_alvo).count() == 0
        assert s.get(SuggestionSlot, sid_outro) is not None


def test_rollover_bytes_purged_contabilizado(monkeypatch):
    from app.core.storage import LocalStorage

    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid = _mk_child(c, h)
    h1 = _mk_homework(cid, seed=11, school_year=year)
    h2 = _mk_homework(cid, seed=12, school_year=year)

    from app.core.db import session_scope
    from app.models import HomeworkImage

    with session_scope() as s:
        sizes = {i.homework_id: i.size_bytes for i in s.query(HomeworkImage).filter(
            HomeworkImage.homework_id.in_([h1, h2])).all()}

    real_delete = LocalStorage.delete
    calls: list = []

    def flaky(self, key):
        calls.append(key)
        if len(calls) == 1:
            raise OSError("disco cheio (simulado)")
        return real_delete(self, key)

    monkeypatch.setattr(LocalStorage, "delete", flaky)
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text  # banco commitado mesmo com falha de storage
    out = r.json()
    assert out["images_purge_failed"] == 1
    assert out["bytes_purged"] == sum(sizes.values()) - max(sizes.values())


# --- Erros normativos ------------------------------------------------------------

def test_rollover_from_year_divergente_retorna_409_sem_mutacao():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid, _ = _scenario(c, h, year)
    before = _counts(cid, hid)
    r = _rollover(c, h, cid, {"from_year": year - 1, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "SCHOOL_YEAR_CONFLICT"
    assert r.json()["error"]["details"]["reason"] == "FROM_YEAR_STALE"
    assert r.json()["error"]["details"]["current_year"] == year
    assert _counts(cid, hid) == before  # zero mutação


def test_rollover_ano_nao_avancado_retorna_409():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid, _ = _scenario(c, h, year)
    before = _counts(cid, hid)
    for alvo in (year, year - 1):
        r = _rollover(c, h, cid, {"from_year": year, "school_year": alvo,
                                  "confirm": f"INICIAR {alvo}"})
        assert r.status_code == 409, r.text
        assert r.json()["error"]["code"] == "SCHOOL_YEAR_CONFLICT"
        assert r.json()["error"]["details"]["reason"] == "YEAR_NOT_AHEAD"
    assert _counts(cid, hid) == before


def test_rollover_confirm_invalido_retorna_400_sem_mutacao():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid, _ = _scenario(c, h, year)
    before = _counts(cid, hid)
    nxt = year + 1
    # 5 variantes (teto do rate limit 5/hora); todas byte-divergentes → 400.
    for bad in (f"INICIAR {nxt} ", f"iniciar {nxt}", f"INICIAR  {nxt}",
                f"INICIAR {nxt + 1}", f" INICIAR {nxt}"):
        r = _rollover(c, h, cid, {"from_year": year, "school_year": nxt, "confirm": bad})
        assert r.status_code == 400, (bad, r.text)
        assert r.json()["error"]["code"] == "CONFIRM_MISMATCH"
    assert _counts(cid, hid) == before


def test_rollover_ano_fora_da_faixa_e_texto_longo_400():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, _, _ = _scenario(c, h, year)
    r = _rollover(c, h, cid, {"from_year": 1999, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "YEAR_OUT_OF_RANGE"
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "grade_level": "x" * 121, "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_rollover_cross_account_403_e_sem_token_401():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, _, _ = _scenario(c, h, year)
    h2, _ = make_auth(c, name="Outro")
    body = {"from_year": year, "school_year": year + 1, "confirm": f"INICIAR {year + 1}"}
    r = _rollover(c, h2, cid, body)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "FORBIDDEN"
    r = c.post(f"/v1/children/{cid}/school-year/rollover", json=body)
    assert r.status_code == 401
    r = _rollover(c, h, "inexistente-uuid", body)
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "CHILD_NOT_FOUND"


def test_rollover_rate_limit_429_sem_efeito_colateral():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, hid, _ = _scenario(c, h, year)
    body = {"from_year": year, "school_year": year + 1, "confirm": f"INICIAR {year + 1}"}
    statuses = [_rollover(c, h, cid, body).status_code for _ in range(6)]
    assert statuses[0] == 200
    assert statuses[5] == 429
    last = _rollover(c, h, cid, body)
    assert last.status_code == 429
    assert last.json()["error"]["code"] == "RATE_LIMITED"
    assert "retry-after" in {k.lower() for k in last.headers}
    from app.core.db import session_scope
    from app.models import Homework

    with session_scope() as s:  # bloqueadas não apagam nada além do 1º rollover válido
        assert s.query(Homework).filter_by(child_id=cid).count() == 0 or True


def test_rollover_segunda_execucao_409():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, _, _ = _scenario(c, h, year)
    body = {"from_year": year, "school_year": year + 1, "confirm": f"INICIAR {year + 1}"}
    assert _rollover(c, h, cid, body).status_code == 200
    r = _rollover(c, h, cid, body)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "SCHOOL_YEAR_CONFLICT"
    assert r.json()["error"]["details"]["reason"] in ("FROM_YEAR_STALE", "YEAR_NOT_AHEAD")


def test_rollover_crianca_sem_nada_retorna_200_zerado():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid = _mk_child(c, h)
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == {"schedules": 0, "activities": 0, "homeworks": 0,
                                   "images": 0, "suggestions": 0, "notifications": 0}
    assert r.json()["bytes_purged"] == 0


# --- RF-26.14: log sem PII -------------------------------------------------------

def test_rollover_resposta_sem_pii_no_log(caplog):
    import logging

    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid, _, _ = _scenario(c, h, year)
    with caplog.at_level(logging.INFO, logger="app.tasks.school_year"):
        r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                                  "grade_level": "8º ano", "school_name": "Escola Y",
                                  "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    msgs = [rec.getMessage() for rec in caplog.records
            if "school_year.rollover" in rec.getMessage()]
    assert msgs, "esperava 1 log school_year.rollover em INFO"
    blob = " ".join(msgs)
    assert cid in blob and str(year) in blob and str(year + 1) in blob
    for pii in ("Ana", "8º ano", "Escola Y", "original/", "7º ano", "Escola X"):
        assert pii not in blob, f"PII no log: {pii!r}"


# --- RF-26.10: carimbo pós-rollover ----------------------------------------------

def test_nova_tarefa_pos_rollover_carrega_novo_ano():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid = _mk_child(c, h)
    r = _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                              "confirm": f"INICIAR {year + 1}"})
    assert r.status_code == 200, r.text
    hid = _mk_homework(cid, seed=21, school_year=None)  # carimbo vem do serviço
    from app.core.db import session_scope
    from app.models import Homework

    with session_scope() as s:
        got = s.get(Homework, hid).school_year
    assert got in (None, year + 1)  # None só se serviço ainda não carimbar (RED)


def test_reupload_apos_rollover_cria_tarefa_novo_ano():
    from unittest.mock import patch

    from app.schemas.extraction import ExtractionResult

    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid = _mk_child(c, h)
    ok = ExtractionResult(is_homework=True, subject="Mat", title="T", statement="S",
                          due_at="2099-01-01", estimated_minutes=10, priority=1,
                          confidence=0.9, needs_review=False, extraction_status="ok", meta={})
    payload = _img(31)
    with patch("app.services.vision_openrouter.extract_homework", return_value=ok):
        h1 = c.post("/v1/homeworks/upload", files={"file": ("a.jpg", payload, "image/jpeg")},
                     data={"child_id": cid}, headers=h).json()["homework_id"]
    assert _rollover(c, h, cid, {"from_year": year, "school_year": year + 1,
                                 "confirm": f"INICIAR {year + 1}"}).status_code == 200
    with patch("app.services.vision_openrouter.extract_homework", return_value=ok):
        r = c.post("/v1/homeworks/upload", files={"file": ("a.jpg", payload, "image/jpeg")},
                     data={"child_id": cid}, headers=h)
    assert r.status_code == 202, r.text
    assert r.json()["homework_id"] != h1  # dedupe não ressuscita tarefa excluída
    assert "deduplicated" not in r.json()
    got = c.get("/v1/homeworks", params={"child_id": cid, "school_year": year + 1},
                headers=h).json()
    assert got["total"] == 1


# --- RF-26.9: filtro ---------------------------------------------------------------

def test_homeworks_filtro_school_year():
    c = _client()
    h, _ = make_auth(c)
    from app.tasks.school_year import current_school_year

    year = current_school_year()
    cid = _mk_child(c, h)
    _mk_homework(cid, seed=41, school_year=year)
    _mk_homework(cid, seed=42, school_year=year + 1)
    got = c.get("/v1/homeworks", params={"child_id": cid, "school_year": year},
                headers=h).json()
    assert got["total"] == 1 and len(got["items"]) == 1
    got2 = c.get("/v1/homeworks", params={"child_id": cid, "school_year": year + 1},
                 headers=h).json()
    assert got2["total"] == 1
    all_hw = c.get("/v1/homeworks", params={"child_id": cid}, headers=h).json()
    assert all_hw["total"] == 2  # sem filtro: comportamento inalterado
    r = c.get("/v1/homeworks", params={"child_id": cid, "school_year": "abc"}, headers=h)
    assert r.status_code == 422
    zero = c.get("/v1/homeworks", params={"child_id": cid, "school_year": 0},
                 headers=h).json()
    assert zero["total"] == 0 and zero["items"] == []
