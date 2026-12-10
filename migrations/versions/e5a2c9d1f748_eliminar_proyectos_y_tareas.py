"""Eliminar proyectos y tareas (sin perder el registro) y permiso por usuario

Revision ID: e5a2c9d1f748
Revises: d4f1b8c2e637
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'e5a2c9d1f748'
down_revision: Union[str, None] = 'd4f1b8c2e637'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("usuarios") as b:
        b.add_column(sa.Column("puede_borrar_proyectos", sa.Boolean(), nullable=False, server_default=sa.false()))
    for tabla in ("proyectos", "proyecto_tareas"):
        with op.batch_alter_table(tabla) as b:
            b.add_column(sa.Column("eliminado_en", sa.DateTime(), nullable=True))
            b.add_column(sa.Column("eliminado_por", sa.Integer(), sa.ForeignKey("usuarios.id", name=f"fk_{tabla}_eliminado_por"), nullable=True))
            b.add_column(sa.Column("eliminado_motivo", sa.Text(), nullable=True))
            b.create_index(f"ix_{tabla}_eliminado_en", ["eliminado_en"])


def downgrade() -> None:
    for tabla in ("proyecto_tareas", "proyectos"):
        with op.batch_alter_table(tabla) as b:
            b.drop_index(f"ix_{tabla}_eliminado_en")
            b.drop_constraint(f"fk_{tabla}_eliminado_por", type_="foreignkey")
            b.drop_column("eliminado_motivo")
            b.drop_column("eliminado_por")
            b.drop_column("eliminado_en")
    with op.batch_alter_table("usuarios") as b:
        b.drop_column("puede_borrar_proyectos")
