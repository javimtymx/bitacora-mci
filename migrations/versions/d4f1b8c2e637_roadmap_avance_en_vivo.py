"""roadmap de valor: detalle del avance en vivo (lote actual y llamadas a GuardIA)

Revision ID: d4f1b8c2e637
Revises: c3e9a2b7d415
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'd4f1b8c2e637'
down_revision: Union[str, None] = 'c3e9a2b7d415'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("lienzos_maestros") as b:
        b.add_column(sa.Column("detalle", sa.String(300), nullable=False, server_default=""))
        b.add_column(sa.Column("llamadas", sa.Integer(), nullable=False, server_default=sa.text("0")))


def downgrade() -> None:
    with op.batch_alter_table("lienzos_maestros") as b:
        b.drop_column("llamadas")
        b.drop_column("detalle")
