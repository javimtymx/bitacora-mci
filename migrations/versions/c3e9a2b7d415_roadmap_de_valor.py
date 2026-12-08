"""roadmap de valor: lienzo maestro, tarjetas (sprints de valor) y versiones

Revision ID: c3e9a2b7d415
Revises: b8d4f1c7e352
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'c3e9a2b7d415'
down_revision: Union[str, None] = 'b8d4f1c7e352'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "lienzos_maestros",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("estado", sa.String(12), nullable=False, server_default="pendiente"),
        sa.Column("etapa", sa.String(30), nullable=False, server_default=""),
        sa.Column("progreso", sa.JSON(), nullable=False),
        sa.Column("insumos", sa.JSON(), nullable=False),
        sa.Column("bloques", sa.JSON(), nullable=False),
        sa.Column("epicas", sa.JSON(), nullable=False),
        sa.Column("error", sa.String(500), nullable=False, server_default=""),
        sa.Column("latido", sa.DateTime(), nullable=True),
        sa.Column("creado_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("actualizado", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "roadmap_tarjetas",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("titulo", sa.String(200), nullable=False),
        sa.Column("resultado", sa.Text(), nullable=False),
        sa.Column("indicador", sa.String(300), nullable=False, server_default=""),
        sa.Column("por_que", sa.Text(), nullable=False),
        sa.Column("carril", sa.String(60), nullable=False, server_default=""),
        sa.Column("horizonte", sa.String(12), nullable=False, server_default="despues"),
        sa.Column("estado", sa.String(12), nullable=False, server_default="propuesta"),
        sa.Column("orden", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("valor", sa.Numeric(10, 2), nullable=False, server_default="0"),
        sa.Column("esfuerzo", sa.Numeric(10, 2), nullable=False, server_default="0"),
        sa.Column("epicas", sa.JSON(), nullable=False),
        sa.Column("elementos", sa.JSON(), nullable=False),
        sa.Column("iniciativas", sa.JSON(), nullable=False),
        sa.Column("mci_id", sa.Integer(), sa.ForeignKey("mci.id"), nullable=True),
        sa.Column("lienzo_id", sa.Integer(), sa.ForeignKey("lienzos_maestros.id"), nullable=True),
        sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id"), nullable=True),
        sa.Column("decidido_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("decidido_en", sa.DateTime(), nullable=True),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("actualizado", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_roadmap_tarjetas_horizonte", "roadmap_tarjetas", ["horizonte"])
    op.create_index("ix_roadmap_tarjetas_estado", "roadmap_tarjetas", ["estado"])
    op.create_table(
        "roadmap_versiones",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("estado", sa.String(12), nullable=False, server_default="borrador"),
        sa.Column("lienzo_id", sa.Integer(), sa.ForeignKey("lienzos_maestros.id"), nullable=True),
        sa.Column("motivo", sa.String(300), nullable=False, server_default=""),
        sa.Column("propuesta", sa.JSON(), nullable=False),
        sa.Column("cambios", sa.JSON(), nullable=False),
        sa.Column("foto", sa.JSON(), nullable=False),
        sa.Column("creado_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=True),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("aplicada_en", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("roadmap_versiones")
    op.drop_index("ix_roadmap_tarjetas_estado", "roadmap_tarjetas")
    op.drop_index("ix_roadmap_tarjetas_horizonte", "roadmap_tarjetas")
    op.drop_table("roadmap_tarjetas")
    op.drop_table("lienzos_maestros")
