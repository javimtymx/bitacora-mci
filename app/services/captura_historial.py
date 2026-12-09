"""Captura por periodo con histórico: grid de los últimos 3 meses (semanas para las medidas predictivas, meses para la
MCI) y bitácora de cada cambio a un valor capturado (quién, cuándo, antes → después y motivo).

Un valor ya capturado nunca se cambia en silencio: corregirlo pide motivo y deja su renglón en la bitácora. La
bitácora vive en `ediciones` (entidad «med_pred» / «med_mci», entidad_id = id de la predictiva o de la MCI)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Edicion, Medicion, utcnow
from . import catalogo, indicadores
from .util import hoy, semana_iso

ENTIDAD = {"pred": "med_pred", "mci": "med_mci"}
DIAS_RECIENTE = 7


def ventana_semanas() -> list[str]:
    """Semanas desde hace 3 meses hasta la actual (sin filtrar por inicio de seguimiento: es para capturar lo faltante)."""
    fin = hoy()
    d = fin - timedelta(days=91)
    d -= timedelta(days=d.weekday())
    out = []
    while d <= fin:
        out.append(semana_iso(d))
        d += timedelta(days=7)
    return out


def _mes_anterior(mes: str) -> str:
    y, m = int(mes[:4]), int(mes[5:7])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def ventana_meses() -> list[str]:
    out = [indicadores.mes_actual()]
    while len(out) < 3:
        out.insert(0, _mes_anterior(out[0]))
    return out


def medicion(db: Session, tipo: str, versiones, periodo: str) -> Medicion | None:
    ids = [v.id for v in versiones]
    if not ids:
        return None
    return db.scalar(select(Medicion).where(Medicion.tipo == ("mci" if tipo == "mci" else "predictiva"),
                                            Medicion.version_id.in_(ids), Medicion.periodo == periodo))


def mediciones(db: Session, tipo: str, versiones, periodos: list[str]) -> dict[str, Medicion]:
    ids = [v.id for v in versiones]
    if not ids or not periodos:
        return {}
    return {m.periodo: m for m in db.scalars(select(Medicion).where(
        Medicion.tipo == ("mci" if tipo == "mci" else "predictiva"), Medicion.version_id.in_(ids),
        Medicion.periodo.in_(periodos)))}


def registrar_cambio(db: Session, tipo: str, ref_id: int, periodo: str, antes: float | None, despues: float,
                     usuario_id: int, motivo: str = "") -> None:
    db.add(Edicion(entidad=ENTIDAD[tipo], entidad_id=ref_id, usuario_id=usuario_id,
                   antes={"periodo": periodo, "valor": antes}, despues={"periodo": periodo, "valor": despues},
                   motivo=(motivo or "").strip()[:1000]))


def guardar(db: Session, tipo: str, obj, periodo: str, valor: float, usuario_id: int, motivo: str = "",
            nota: str | None = None) -> str:
    """Guarda un valor y deja su rastro. Regresa 'nuevo', 'cambio' o 'igual'. Cambiar un valor existente pide motivo
    (lo valida quien llama)."""
    dia = indicadores.ultimo_dia(periodo) if tipo == "mci" else indicadores.viernes_de(periodo)
    v = catalogo.version_vigente(obj.versiones, dia) or catalogo.version_vigente(obj.versiones)
    med = medicion(db, tipo, obj.versiones, periodo)
    if med is not None and abs(float(med.valor) - valor) < 1e-9 and (nota is None or nota == (med.nota or None)):
        return "igual"
    antes = float(med.valor) if med is not None else None
    if med is not None:
        med.valor, med.version_id, med.capturado_por = valor, v.id, usuario_id
        if nota is not None:
            med.nota = nota
    else:
        db.add(Medicion(tipo="mci" if tipo == "mci" else "predictiva", version_id=v.id, periodo=periodo, valor=valor,
                        nota=nota, capturado_por=usuario_id))
    if antes is None or abs(antes - valor) >= 1e-9:
        registrar_cambio(db, tipo, obj.id, periodo, antes, valor, usuario_id, motivo)
    return "nuevo" if antes is None else "cambio"


def bitacora(db: Session, tipo: str, ref_id: int) -> list[Edicion]:
    return list(db.scalars(select(Edicion).where(Edicion.entidad == ENTIDAD[tipo], Edicion.entidad_id == ref_id)
                           .order_by(Edicion.creado.desc(), Edicion.id.desc())))


def _es_modificacion(e: Edicion) -> bool:
    return (e.antes or {}).get("valor") is not None


def recientes(db: Session, tipo: str, ids: list[int], dias: int = DIAS_RECIENTE) -> dict[int, Edicion]:
    """Por indicador, su modificación más reciente (un valor que ya existía y se cambió) en los últimos días."""
    if not ids:
        return {}
    desde = utcnow() - timedelta(days=dias)
    out: dict[int, Edicion] = {}
    for e in db.scalars(select(Edicion).where(Edicion.entidad == ENTIDAD[tipo], Edicion.entidad_id.in_(ids),
                                              Edicion.creado >= desde).order_by(Edicion.creado.desc())):
        if _es_modificacion(e) and e.entidad_id not in out:
            out[e.entidad_id] = e
    return out


@dataclass
class Celda:
    periodo: str
    etiqueta: str
    mes: str
    valor: float | None
    meta: float | None
    actual: bool
    modificado: Edicion | None  # última modificación reciente de esta celda
    cambios: int  # cuántas veces cambió (sin contar la primera captura)


def grid(db: Session, tipo: str, obj) -> tuple[list[Celda], list[tuple[str, int]], list[Edicion]]:
    """Celdas del periodo, encabezado de meses [(mes, columnas)] y bitácora completa del indicador."""
    periodos = ventana_meses() if tipo == "mci" else ventana_semanas()
    meds = mediciones(db, tipo, obj.versiones, periodos)
    log = bitacora(db, tipo, obj.id)
    desde = utcnow() - timedelta(days=DIAS_RECIENTE)
    actual = indicadores.mes_actual() if tipo == "mci" else semana_iso(hoy())
    celdas = []
    for p in periodos:
        if tipo == "mci":
            dia = indicadores.ultimo_dia(p)
            v = catalogo.version_vigente(obj.versiones, dia)
            meta = float(v.meta) if v and v.meta is not None else None
            mes, et = p, indicadores.nombre_mes(p)
        else:
            dia = indicadores.viernes_de(p)
            v = catalogo.version_vigente(obj.versiones, dia)
            meta = float(v.meta_semanal) if v and v.meta_semanal is not None else None
            lu = indicadores.lunes_de(p)
            mes, et = indicadores.mes_de(p), f"S{int(p.split('-W')[1])} · {lu.day}/{lu.month}"
        mods = [e for e in log if (e.antes or {}).get("periodo") == p and _es_modificacion(e)]
        rec = next((e for e in mods if e.creado >= desde), None)
        m = meds.get(p)
        celdas.append(Celda(periodo=p, etiqueta=et, mes=mes, valor=float(m.valor) if m else None, meta=meta,
                            actual=p == actual, modificado=rec, cambios=len(mods)))
    meses: list[tuple[str, int]] = []
    for c in celdas:
        if meses and meses[-1][0] == c.mes:
            meses[-1] = (c.mes, meses[-1][1] + 1)
        else:
            meses.append((c.mes, 1))
    return celdas, meses, log


def periodos(tipo: str) -> list[str]:
    return ventana_meses() if tipo == "mci" else ventana_semanas()


def encabezado(tipo: str) -> tuple[list[tuple[str, str, bool]], list[tuple[str, int]]]:
    """Columnas [(periodo, etiqueta, es_actual)] y meses [(mes, columnas)] para un grid de varios indicadores."""
    cols = []
    actual = indicadores.mes_actual() if tipo == "mci" else semana_iso(hoy())
    for p in periodos(tipo):
        if tipo == "mci":
            cols.append((p, indicadores.nombre_mes(p), p == actual))
        else:
            d = indicadores.lunes_de(p)
            cols.append((p, f"S{int(p.split('-W')[1])} · {d.day}/{d.month}", p == actual))
    meses: list[tuple[str, int]] = []
    for p, _e, _a in cols:
        mes = p if tipo == "mci" else indicadores.mes_de(p)
        if meses and meses[-1][0] == mes:
            meses[-1] = (mes, meses[-1][1] + 1)
        else:
            meses.append((mes, 1))
    return cols, meses


def guardar_lote(db: Session, tipo: str, objs: dict, form, usuario_id: int, motivo: str) -> tuple[int, int, list[str], list[str]]:
    """Guarda las celdas «v_<id>_<periodo>» de varios indicadores. Regresa (nuevos, cambios, cambian_sin_motivo,
    malos). Si hay valores existentes que cambian y no hay motivo, no guarda nada (lo decide quien llama)."""
    pers = periodos(tipo)
    nuevos: list[tuple[object, str, float]] = []
    malos, cambian = [], []
    for oid, obj in objs.items():
        actuales = mediciones(db, tipo, obj.versiones, pers)
        for p in pers:
            raw = str(form.get(f"v_{oid}_{p}") or "").strip().replace(",", "").rstrip("%")
            if not raw:
                continue
            try:
                val = float(raw)
            except ValueError:
                malos.append(f"{obj.nombre} · {p}")
                continue
            if p in actuales and abs(float(actuales[p].valor) - val) >= 1e-9:
                cambian.append(f"{obj.nombre} · {p}")
            nuevos.append((obj, p, val))
    if malos or (cambian and len(motivo.strip()) < 5):
        return 0, 0, cambian, malos
    n_nuevo = n_cambio = 0
    for obj, p, val in nuevos:
        r = guardar(db, tipo, obj, p, val, usuario_id, motivo)
        n_nuevo += r == "nuevo"
        n_cambio += r == "cambio"
    return n_nuevo, n_cambio, [], []
