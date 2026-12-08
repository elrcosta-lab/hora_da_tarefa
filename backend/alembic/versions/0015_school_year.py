"""0015: ano letivo (child.school_year + homework.school_year indexado).

Upgrade:
- child.school_year Integer NOT NULL DEFAULT <ano America/Sao_Paulo> + backfill NULL→default.
- homework.school_year Integer NULL + backfill via child.school_year da criança dona.
- índice composto ix_homework_child_school_year (child_id, school_year).
Downgrade: drop index + drop columns.
"""
import datetime
from zoneinfo import ZoneInfo

from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def _sp_year() -> int:
    return datetime.datetime.now(ZoneInfo("America/Sao_Paulo")).year


def upgrade() -> None:
    year = _sp_year()
    op.add_column("child", sa.Column("school_year", sa.Integer(), nullable=False,
                                     server_default=sa.text(str(year))))
    op.execute(sa.text("UPDATE child SET school_year = :y WHERE school_year IS NULL")
               .bindparams(y=year))
    op.add_column("homework", sa.Column("school_year", sa.Integer(), nullable=True))
    op.execute(sa.text("UPDATE homework SET school_year = "
                       "(SELECT c.school_year FROM child c WHERE c.id = homework.child_id) "
                       "WHERE school_year IS NULL"))
    op.create_index("ix_homework_child_school_year", "homework", ["child_id", "school_year"])


def downgrade() -> None:
    op.drop_index("ix_homework_child_school_year", table_name="homework")
    op.drop_column("homework", "school_year")
    op.drop_column("child", "school_year")
