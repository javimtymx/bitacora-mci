"""compromisos de MCI ya borradas → archivo (datos, sin cambio de esquema)

Al borrar una MCI sus compromisos quedaban en el tablero como «sin medida predictiva». Ahora se van al archivo con
ella (y regresan si se reactiva); esta migración hace lo mismo con las MCI que ya se habían borrado.

Revision ID: a9e3d7b5c160
Revises: f4c9a1e7d258
Create Date: 2026-12-01 20:45:00

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a9e3d7b5c160'
down_revision: Union[str, None] = 'f4c9a1e7d258'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    con = op.get_bind()
    aud = sa.table("auditoria", sa.column("id", sa.Integer), sa.column("usuario_id", sa.Integer), sa.column("actor", sa.String),
                   sa.column("accion", sa.String), sa.column("entidad", sa.String), sa.column("entidad_id", sa.Integer),
                   sa.column("detalle", sa.JSON), sa.column("creado", sa.DateTime))
    mci = sa.table("mci", sa.column("id", sa.Integer), sa.column("activo", sa.Boolean))
    pred = sa.table("predictivas", sa.column("id", sa.Integer), sa.column("mci_id", sa.Integer))
    comp = sa.table("compromisos", sa.column("id", sa.Integer), sa.column("predictiva_id", sa.Integer),
                    sa.column("archivado", sa.Boolean), sa.column("archivado_en", sa.DateTime))
    ahora = datetime.now(timezone.utc).replace(tzinfo=None)
    # solo las MCI borradas desde el tablero o el catálogo (las que tienen su registro de «retirar»)
    borradas = {r.entidad_id for r in con.execute(sa.select(aud.c.entidad_id).where(aud.c.accion == "retirar", aud.c.entidad == "mci"))}
    inactivas = {r.id for r in con.execute(sa.select(mci.c.id).where(mci.c.activo.is_(False)))}
    for mid in sorted(borradas & inactivas):
        pids = [r.id for r in con.execute(sa.select(pred.c.id).where(pred.c.mci_id == mid))]
        if not pids:
            continue
        ids = [r.id for r in con.execute(sa.select(comp.c.id).where(comp.c.predictiva_id.in_(pids), comp.c.archivado.is_(False)))]
        if not ids:
            continue
        con.execute(comp.update().where(comp.c.id.in_(ids)).values(archivado=True, archivado_en=ahora))
        con.execute(aud.insert().values(usuario_id=None, actor="sistema", accion="archivar_por_mci", entidad="mci", entidad_id=mid,
                                        detalle={"motivo": "MCI borrada antes de que sus compromisos se archivaran con ella",
                                                 "compromisos": ids}, creado=ahora))


def downgrade() -> None:
    pass
