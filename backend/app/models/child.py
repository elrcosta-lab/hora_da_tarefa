"""child + school_schedule + activity (SPECS §2.5 §2.6 §2.7)."""
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Integer, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy import DateTime
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


def _utcnow():
    return datetime.now(timezone.utc)


def _uuid():
    return str(uuid.uuid4())


def _current_sp_year() -> int:
    """Ano vigente em America/Sao_Paulo (RF-26.1/INV-14; nunca UTC, nunca child.timezone)."""
    return datetime.now(ZoneInfo("America/Sao_Paulo")).year


class Child(Base):
    __tablename__ = "child"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    owner_user_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    birth_date: Mapped[Date | None] = mapped_column(Date, nullable=True)
    grade_level: Mapped[str | None] = mapped_column(Text, nullable=True)
    school_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    timezone: Mapped[str] = mapped_column(Text, nullable=False, default="America/Sao_Paulo")
    school_year: Mapped[int] = mapped_column(Integer, nullable=False, default=_current_sp_year)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class SchoolSchedule(Base):
    __tablename__ = "school_schedule"
    __table_args__ = (
        CheckConstraint("end_time > start_time", name="ck_schedule_time_order"),
        UniqueConstraint("child_id", "weekday", "start_time", "subject", name="uq_schedule_slot"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    child_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, default="aula")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class Activity(Base):
    __tablename__ = "activity"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    child_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    weekday: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)
    recurrence: Mapped[str] = mapped_column(Text, nullable=False, default="weekly")
    event_date: Mapped[Date | None] = mapped_column(Date, nullable=True)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    travel_before_min: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    travel_after_min: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_blocking: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ParentAvailability(Base):
    """Janelas do responsável: available (acompanha) ou busy (trabalho/escala).

    week_parity: null=toda semana, 0=semanas pares ISO, 1=ímpares.
    date: exceção de dia específico (ex.: "hoje de folga"), override da regra semanal.
    """

    __tablename__ = "parent_availability"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    child_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, default="available")
    week_parity: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    date: Mapped[Date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ChildAccess(Base):
    """Credencial de acesso da criança (RF-25): código Crockford base32, só hash Argon2id.

    Sem PII nova — segredo operacional de visualização somente leitura,
    gerado e revogável pelo responsável dono. Uma linha por criança.
    """

    __tablename__ = "child_access"

    child_id: Mapped[str] = mapped_column(String(36), ForeignKey("child.id", ondelete="CASCADE"),
                                          primary_key=True)
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    # A5: HMAC-SHA256 p/ lookup O(1) indexado (não revela o código; auth segue no Argon2id)
    code_lookup: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow,
                                                 onupdate=_utcnow)
