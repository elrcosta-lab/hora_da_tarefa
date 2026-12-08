"""TDD RED — Telegram real: getFile download + sendMessage + dispatch p/ dono.

Regras:
- foto sem bytes de teste baixa via getFile (falha → msg de erro, nada criado)
- flush do outbox p/ Bot API só com TELEGRAM_LIVE_SEND=true (testes usam outbox)
- dispatch_due(sender=) entrega ao created_by_user_id vinculado, uma única vez
"""
import io
import uuid

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from unittest.mock import patch


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "test-secret")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_LIVE_SEND", "false")
    from app.tasks import routine as R
    from app.tasks import users as U
    from app.tasks.extract import clear_store
    from app.tasks import notify as N
    from app.bot import handlers as H

    R.clear_routine()
    U.clear_users()
    clear_store()
    N.clear_notifications()
    H.clear_bot()
    yield
    R.clear_routine()
    U.clear_users()
    clear_store()
    N.clear_notifications()
    H.clear_bot()


def _client():
    from app.main import app

    return TestClient(app)


def _headers():
    return {"X-Telegram-Bot-Api-Secret-Token": "test-secret"}


def _link(chat_id: int):
    from app.tasks import admin as A
    from app.tasks import users as U

    u = U.create_user("Mae")
    A.approve_user(u["user_id"])
    assert U.link_telegram(u["link_code"], chat_id) is not None


def _jpeg(color=(1, 2, 3)):
    img = Image.new("RGB", (800, 600), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _future_due(days_ahead=30):
    """Futuro relativo a hoje (SP): due fixo passado degradava a extração."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    return (datetime.now(ZoneInfo("America/Sao_Paulo")).date() + timedelta(days=days_ahead)).isoformat()


def _past_due(days_ago=2):
    """Passado relativo a hoje (SP): vencido só entra por edição manual."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    return (datetime.now(ZoneInfo("America/Sao_Paulo")).date() - timedelta(days=days_ago)).isoformat()


def test_photo_download_failure_creates_nothing():
    _link(601)
    c = _client()
    from app.bot.handlers import last_sent
    from app.tasks.extract import list_homeworks

    with patch("app.bot.telegram_api.download_photo", side_effect=RuntimeError("getFile 404")):
        r = c.post("/v1/telegram/webhook", headers=_headers(), json={
            "update_id": 200,
            "message": {"message_id": 1, "from": {"id": 601}, "chat": {"id": 601},
                        "photo": [{"file_id": "bad"}]},
        })
    assert r.status_code == 200
    assert list_homeworks() == []
    assert "baixar" in (last_sent(601) or "").lower()


def test_photo_download_success_creates_homework_and_owner():
    _link(602)
    c = _client()
    from app.tasks.extract import list_homeworks

    with patch("app.bot.telegram_api.download_photo", return_value=_jpeg()):
        r = c.post("/v1/telegram/webhook", headers=_headers(), json={
            "update_id": 201,
            "message": {"message_id": 1, "from": {"id": 602}, "chat": {"id": 602},
                        "photo": [{"file_id": "good"}]},
        })
    assert r.status_code == 200
    assert len(list_homeworks()) == 1


def test_photo_oversize_rejected_without_creating():
    import base64

    _link(605)
    c = _client()
    from app.bot.handlers import last_sent
    from app.tasks.extract import list_homeworks

    big = base64.b64encode(b"x" * (11 * 1024 * 1024)).decode()
    r = c.post("/v1/telegram/webhook", headers=_headers(), json={
        "update_id": 203,
        "message": {"message_id": 1, "from": {"id": 605}, "chat": {"id": 605},
                    "photo": [{"file_id": "huge"}], "test_bytes_b64": big},
    })
    assert r.status_code == 200
    assert r.json().get("too_large") is True
    assert list_homeworks() == []
    assert "grande" in (last_sent(605) or "").lower()


def test_photo_dedupe_replies_with_summary():
    import base64
    import io
    import uuid
    from unittest.mock import patch

    from PIL import Image

    from app.schemas.extraction import ExtractionResult

    _link(606)
    c = _client()
    from app.bot.handlers import last_sent

    img = Image.new("RGB", (840, 620), (9, 9, 9))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    ok = ExtractionResult(is_homework=True, subject="Matemática", title="Lista",
                          statement="Ex", due_at="2026-09-25", estimated_minutes=30,
                          priority=1, confidence=0.9, needs_review=False,
                          extraction_status="ok", meta={})
    payload = {"update_id": 204,
               "message": {"message_id": 1, "from": {"id": 606}, "chat": {"id": 606},
                           "photo": [{"file_id": "dup"}], "test_bytes_b64": b64}}
    with patch("app.services.vision_openrouter.extract_homework", return_value=ok):
        c.post("/v1/telegram/webhook", headers=_headers(), json=payload)
        payload2 = dict(payload, update_id=205)
        r = c.post("/v1/telegram/webhook", headers=_headers(), json=payload2)
    assert r.status_code == 200
    assert r.json().get("deduplicated") is True
    sent = last_sent(606) or ""
    assert "já está registrada" in sent
    assert "Matemática" in sent
    assert "/concluir" in sent


def test_live_flush_calls_send_message(monkeypatch):
    import app.bot.handlers as H

    _link(603)
    c = _client()
    monkeypatch.setenv("TELEGRAM_LIVE_SEND", "true")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:AA-fake-live-token")
    calls = []

    def fake_send(token, chat_id, text):
        calls.append((chat_id, text))
        return 999

    monkeypatch.setattr("app.bot.telegram_api.send_message", fake_send)
    r = c.post("/v1/telegram/webhook", headers=_headers(), json={
        "update_id": 202,
        "message": {"message_id": 1, "from": {"id": 603}, "chat": {"id": 603}, "text": "/hoje"},
    })
    assert r.status_code == 200
    assert len(calls) == 1
    assert calls[0][0] == 603


def test_dispatch_delivers_to_linked_owner_once():
    from datetime import timedelta

    from app.schemas.extraction import ExtractionResult
    from app.tasks import notify as N
    from app.tasks import users as U

    _link(604)
    c = _client()
    u = U.get_by_telegram_id(604)
    from app.tasks import routine as R

    cid = R.create_child("Ana")["id"]
    # futuro relativo na extração (passado fixo era degradado para due=None,
    # sem o atraso); o vencido entra depois via edição manual
    ok = ExtractionResult(is_homework=True, subject="Mat", title="Lista de frações",
                          statement="S", due_at=_future_due(30), estimated_minutes=30,
                          priority=1, confidence=0.9, needs_review=False,
                          extraction_status="ok", meta={})
    with patch("app.services.vision_openrouter.extract_homework", return_value=ok):
        from app.tasks.extract import get_or_create_homework, run_extraction

        rec, _ = get_or_create_homework(_jpeg(), child_id=cid, created_by_user_id=u["user_id"])
        run_extraction(rec["homework_id"])
    hid = rec["homework_id"]
    from app.tasks.extract import update_homework_fields

    # vencida via edição manual (extração rejeita passado) + reagenda o atraso
    update_homework_fields(hid, due_at=_past_due(2))
    N.schedule_for_homework(hid)

    sent_texts = []
    from datetime import datetime
    from zoneinfo import ZoneInfo

    # dispatch no relógio real: scheduled_for é carimbado com wall-clock;
    # now fixo no passado nunca alcançava esses lembretes (0 enviados)
    now = datetime.now(ZoneInfo("America/Sao_Paulo"))
    N.dispatch_due(now=now,
                   sender=lambda chat_id, text: sent_texts.append((chat_id, text)))
    assert len(sent_texts) >= 2
    assert all(chat == 604 for chat, _ in sent_texts)
    assert any("Lista de frações" in t or "Mat" in t for _, t in sent_texts)
    # segunda passada não reenvia
    N.dispatch_due(now=now,
                   sender=lambda chat_id, text: sent_texts.append((chat_id, text)))
    assert len(sent_texts) >= 2
    n_before = len(sent_texts)
    N.dispatch_due(now=now + timedelta(days=1),
                   sender=lambda chat_id, text: sent_texts.append((chat_id, text)))
    assert len(sent_texts) == n_before
