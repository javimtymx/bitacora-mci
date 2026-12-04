"""módulo de proyectos de software (GuardIA Projects): proyectos, sprints, entregas, tareas, checklist, plan diario

Revision ID: b8d4f1c7e352
Revises: a9e3d7b5c160
Create Date: 2026-12-04 14:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b8d4f1c7e352'
down_revision: Union[str, None] = 'a9e3d7b5c160'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

F = sa.text("0")


def upgrade() -> None:
    with op.batch_alter_table("usuarios") as b:
        b.add_column(sa.Column("foto", sa.String(300)))
        b.add_column(sa.Column("es_ingeniero", sa.Boolean(), nullable=False, server_default=F))
        b.add_column(sa.Column("autoriza_vobo", sa.Boolean(), nullable=False, server_default=F))

    op.create_table("proyectos",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("nombre", sa.String(200), nullable=False),
        sa.Column("objetivo", sa.Text(), nullable=False),
        sa.Column("area_solicitante", sa.String(80), nullable=False),
        sa.Column("alcance", sa.Text(), nullable=False),
        sa.Column("criterios", sa.Text(), nullable=False),
        sa.Column("responsable_id", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("etapa", sa.String(20), nullable=False),
        sa.Column("fecha_inicio", sa.Date()),
        sa.Column("fecha_objetivo", sa.Date()),
        sa.Column("fecha_objetivo_original", sa.Date()),
        sa.Column("firmantes", sa.JSON(), nullable=False),
        sa.Column("ticket_origen_id", sa.Integer(), unique=True),
        sa.Column("creado_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("actualizado", sa.DateTime(), nullable=False),
        sa.Column("cerrado_en", sa.DateTime()))
    op.create_index("ix_proyectos_responsable_id", "proyectos", ["responsable_id"])
    op.create_index("ix_proyectos_etapa", "proyectos", ["etapa"])
    op.create_index("ix_proyectos_creado", "proyectos", ["creado"])

    op.create_table("proyecto_sprints",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id"), nullable=False),
        sa.Column("nombre", sa.String(120), nullable=False),
        sa.Column("objetivo", sa.Text(), nullable=False),
        sa.Column("inicio", sa.Date(), nullable=False),
        sa.Column("fin", sa.Date(), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("cierre", sa.JSON(), nullable=False),
        sa.Column("cerrado_en", sa.DateTime()))
    op.create_index("ix_proyecto_sprints_proyecto_id", "proyecto_sprints", ["proyecto_id"])

    op.create_table("proyecto_entregas",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id"), nullable=False),
        sa.Column("nombre", sa.String(120), nullable=False),
        sa.Column("version", sa.String(60), nullable=False),
        sa.Column("alcance", sa.Text(), nullable=False),
        sa.Column("sprints", sa.JSON(), nullable=False),
        sa.Column("etapa", sa.String(20), nullable=False),
        sa.Column("comprometida", sa.Boolean(), nullable=False),
        sa.Column("fecha_prevista", sa.Date()),
        sa.Column("qa", sa.JSON(), nullable=False),
        sa.Column("vobo", sa.JSON(), nullable=False),
        sa.Column("vobo_historial", sa.JSON(), nullable=False),
        sa.Column("implementacion", sa.JSON(), nullable=False),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("implementada_en", sa.DateTime()))
    op.create_index("ix_proyecto_entregas_proyecto_id", "proyecto_entregas", ["proyecto_id"])

    op.create_table("proyecto_tareas",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id"), nullable=False),
        sa.Column("sprint_id", sa.Integer(), sa.ForeignKey("proyecto_sprints.id")),
        sa.Column("entrega_id", sa.Integer(), sa.ForeignKey("proyecto_entregas.id")),
        sa.Column("titulo", sa.String(250), nullable=False),
        sa.Column("descripcion", sa.Text(), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("asignado_id", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("fecha_entrega", sa.Date()),
        sa.Column("horas", sa.Numeric(8, 2)),
        sa.Column("bloqueo", sa.Text(), nullable=False),
        sa.Column("creado_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("actualizado", sa.DateTime(), nullable=False),
        sa.Column("hecho_en", sa.DateTime()))
    for c in ("proyecto_id", "sprint_id", "estado", "asignado_id"):
        op.create_index(f"ix_proyecto_tareas_{c}", "proyecto_tareas", [c])

    op.create_table("proyecto_checklist",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("transicion", sa.String(40), nullable=False),
        sa.Column("texto", sa.String(300), nullable=False),
        sa.Column("ayuda", sa.Text(), nullable=False),
        sa.Column("obligatorio", sa.Boolean(), nullable=False),
        sa.Column("evidencia", sa.Boolean(), nullable=False),
        sa.Column("orden", sa.Integer(), nullable=False),
        sa.Column("activo", sa.Boolean(), nullable=False))
    op.create_index("ix_proyecto_checklist_transicion", "proyecto_checklist", ["transicion"])

    op.create_table("proyecto_checks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id"), nullable=False),
        sa.Column("entrega_id", sa.Integer(), sa.ForeignKey("proyecto_entregas.id")),
        sa.Column("punto_id", sa.Integer(), sa.ForeignKey("proyecto_checklist.id"), nullable=False),
        sa.Column("nota", sa.Text(), nullable=False),
        sa.Column("vinculo", sa.String(500), nullable=False),
        sa.Column("anexos", sa.JSON(), nullable=False),
        sa.Column("vigente", sa.Boolean(), nullable=False),
        sa.Column("por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("en", sa.DateTime(), nullable=False))
    for c in ("proyecto_id", "entrega_id", "vigente"):
        op.create_index(f"ix_proyecto_checks_{c}", "proyecto_checks", [c])

    op.create_table("proyecto_anexos",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id"), nullable=False),
        sa.Column("entrega_id", sa.Integer(), sa.ForeignKey("proyecto_entregas.id")),
        sa.Column("tipo", sa.String(20), nullable=False),
        sa.Column("nombre", sa.String(255), nullable=False),
        sa.Column("ruta", sa.String(300), nullable=False),
        sa.Column("mime", sa.String(120), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("subido_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("creado", sa.DateTime(), nullable=False))
    op.create_index("ix_proyecto_anexos_proyecto_id", "proyecto_anexos", ["proyecto_id"])

    op.create_table("proyecto_eventos",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id"), nullable=False),
        sa.Column("entrega_id", sa.Integer(), sa.ForeignKey("proyecto_entregas.id")),
        sa.Column("tipo", sa.String(20), nullable=False),
        sa.Column("de", sa.String(40), nullable=False),
        sa.Column("a", sa.String(40), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=False),
        sa.Column("detalle", sa.JSON(), nullable=False),
        sa.Column("por", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("en", sa.DateTime(), nullable=False))
    for c in ("proyecto_id", "tipo", "en"):
        op.create_index(f"ix_proyecto_eventos_{c}", "proyecto_eventos", [c])

    op.create_table("dailies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("datos", sa.JSON(), nullable=False),
        sa.Column("diagnostico", sa.JSON(), nullable=False),
        sa.Column("modelo", sa.String(60), nullable=False),
        sa.Column("generado_por", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("creado", sa.DateTime(), nullable=False),
        sa.Column("confirmado_por", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("confirmado_en", sa.DateTime()))
    op.create_index("ix_dailies_fecha", "dailies", ["fecha"])

    op.create_table("plan_diario",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("tipo", sa.String(8), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("ingeniero_id", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("avance_esperado", sa.Text(), nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("daily_id", sa.Integer(), sa.ForeignKey("dailies.id")),
        sa.Column("acordado_por", sa.Integer(), sa.ForeignKey("usuarios.id"), nullable=False),
        sa.Column("acordado_en", sa.DateTime(), nullable=False),
        sa.Column("evaluado_por", sa.Integer(), sa.ForeignKey("usuarios.id")),
        sa.Column("evaluado_en", sa.DateTime()),
        sa.Column("nota", sa.Text(), nullable=False))
    for c in ("fecha", "item_id", "ingeniero_id"):
        op.create_index(f"ix_plan_diario_{c}", "plan_diario", [c])

    with op.batch_alter_table("tickets") as b:
        b.add_column(sa.Column("proyecto_id", sa.Integer(), sa.ForeignKey("proyectos.id", name="fk_tickets_proyecto")))
        b.add_column(sa.Column("proyecto_rel", sa.String(10)))
        b.add_column(sa.Column("trabajo_migrado", sa.Boolean(), nullable=False, server_default=F))
        b.create_index("ix_tickets_proyecto_id", ["proyecto_id"])
    # la plantilla inicial del checklist la crea la aplicación la primera vez que se usa (ajustable en Configurar)


def downgrade() -> None:
    with op.batch_alter_table("tickets") as b:
        b.drop_index("ix_tickets_proyecto_id")
        b.drop_constraint("fk_tickets_proyecto", type_="foreignkey")
        b.drop_column("trabajo_migrado")
        b.drop_column("proyecto_rel")
        b.drop_column("proyecto_id")
    for t in ("plan_diario", "dailies", "proyecto_eventos", "proyecto_anexos", "proyecto_checks", "proyecto_checklist",
              "proyecto_tareas", "proyecto_entregas", "proyecto_sprints", "proyectos"):
        op.drop_table(t)
    with op.batch_alter_table("usuarios") as b:
        b.drop_column("autoriza_vobo")
        b.drop_column("es_ingeniero")
        b.drop_column("foto")
