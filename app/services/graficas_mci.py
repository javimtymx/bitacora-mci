"""Gráfica «meta contra persona» del tablero: por MCI y por cada medida predictiva (palanca), la meta (marca OneCore) contra
el cumplimiento real (persona) semana a semana en los últimos 2 meses.

- Siempre se usa la meta actual (versión vigente hoy) en todo el periodo, sin mezclar metas de versiones anteriores.
- Acumulado: la meta y el real se van sumando. La meta mensual de la MCI se reparte entre las semanas de su mes
  (semanas cuyo viernes cae en el mes) y su real aparece en la última semana de cada mes dentro del periodo (en el
  mes en curso, en la semana actual con lo capturado a la fecha).
- Nivel: indicadores en % o con meta de avance (tipo «acumulado» con línea base) no se suman; cada semana muestra la
  meta esperada y el valor del periodo.

Además arma, para el modal, los compromisos ejecutados agrupados por mes y por medida predictiva."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Compromiso, Mci, Medicion
from . import catalogo, indicadores
from .util import hoy, semana_iso

SEMANAS = 9  # ~2 meses hacia atrás, terminando en la semana actual


@dataclass
class SerieCabra:
    titulo: str
    modo: str  # acumulado | nivel
    unidad: str
    dec: int
    sems: list[str]
    meta: list[float | None]
    real: list[float | None]
    capturado: list[bool]
    sentido: str = "mayor"
    nota: str = ""
    pred_id: int | None = None
    periodo: str = "semana"  # semana (claves 2026-W48) | mes (claves 2026-11)
    meta_final: float | None = None  # meta con fecha (avance desde una línea base): a dónde se llega
    meta_final_txt: str = ""
    con_fecha: bool = False  # meta de avance con línea base y fecha: la meta de cada mes es lo esperado a la fecha

    @property
    def hay_datos(self) -> bool:
        return any(x is not None for x in self.real) or any(x is not None for x in self.meta)

    @property
    def etiquetas(self) -> list[str]:
        """«S46 · 13/11» por semana (viernes de la semana), para la tabla bajo la gráfica."""
        if self.periodo == "mes":
            return [indicadores.nombre_mes(ms) for ms in self.sems]
        out = []
        for sm in self.sems:
            d = indicadores.lunes_de(sm)
            out.append(f"S{int(sm.split('-W')[1])} · {d.day}/{d.month}")
        return out

    @property
    def rango(self) -> str:
        """Del inicio del periodo a la última captura: «S46 a S49» o «Jul a Nov», para leer bien un acumulado."""
        ir = max((i for i, v in enumerate(self.real) if v is not None), default=len(self.sems) - 1)
        if not self.sems:
            return ""
        a, b = self.sems[0], self.sems[ir]
        f = (lambda x: indicadores.nombre_mes(x, anio=False)[:3]) if self.periodo == "mes" else (lambda x: f"S{int(x.split('-W')[1])}")
        return f(a) if a == b else f"{f(a)} a {f(b)}"

    @property
    def ultimo(self) -> tuple[float | None, float | None]:
        """(real, meta) en la última semana con real."""
        for r, m in zip(reversed(self.real), reversed(self.meta)):
            if r is not None:
                return r, m
        return None, (self.meta[-1] if self.meta else None)

    @property
    def ganando(self) -> bool | None:
        r, m = self.ultimo
        if r is None or m is None:
            return None
        return r <= m if self.sentido == "menor" else r >= m


def n_semanas(mes: str) -> int:
    """Semanas del mes = lunes que caen en él (la semana es del mes en que empieza)."""
    d = date(int(mes[:4]), int(mes[5:7]), 1)
    n = 0
    while d.strftime("%Y-%m") == mes:
        n += d.weekday() == 0
        d += timedelta(days=1)
    return n or 4


def _es_nivel(unidad: str, tipo_meta: str = "nivel", fuente: str = "captura") -> bool:
    return (unidad or "").strip().startswith("%") or tipo_meta == "acumulado" or fuente.startswith("cfdi")


def ventana(mes: str | None = None) -> list[str]:
    """Las SEMANAS semanas que terminan en la última semana del mes elegido (o en la actual, sin mes)."""
    return indicadores.semanas(SEMANAS, indicadores.ultima_semana(mes) if mes else semana_iso(hoy()))


def serie_predictiva(p, fila, sems: list[str], por_semana: bool = False) -> SerieCabra:
    """Meta contra real de la palanca. Acumulado (se suma) salvo porcentajes; con por_semana=True, el valor de cada
    semana contra la meta semanal, sin sumar."""
    vig = catalogo.version_vigente(p.versiones) if p.versiones else None
    unidad = vig.unidad if vig else ""
    sentido = vig.sentido if vig else "mayor"
    nivel = por_semana or _es_nivel(unidad)
    # meta actual (versión vigente hoy) en todas las semanas: no se mezclan metas de versiones distintas
    m_act = float(vig.meta_semanal) if vig and vig.meta_semanal is not None else None
    metas = [m_act for _ in fila]
    vals = [c.valor for c in fila]
    cap = [v is not None for v in vals]
    if nivel:
        meta, real = metas, vals
    else:
        ult = max((i for i, v in enumerate(vals) if v is not None), default=-1)
        meta, real, am, ar = [], [], 0.0, 0.0
        hay_meta = any(m is not None for m in metas)
        for i, (m, v) in enumerate(zip(metas, vals)):
            am += m or 0.0
            ar += v or 0.0
            meta.append(am if hay_meta else None)
            real.append(ar if i <= ult else None)
    return SerieCabra(titulo=p.nombre, modo="nivel" if nivel else "acumulado", unidad=unidad, dec=1 if nivel else 0, sems=sems,
                      meta=meta, real=real, capturado=cap, sentido=sentido, pred_id=p.id)


def pvs_num(v) -> str:
    if v is None:
        return "—"
    t = f"{float(v):,.2f}".rstrip("0").rstrip(".")
    return t


MESES_MCI = 6  # la MCI se captura por mes: su gráfica va mes a mes, los últimos 6 meses del seguimiento


def _fin_mes(mes: str) -> date:
    y, m = int(mes[:4]), int(mes[5:7])
    return (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))


def serie_mci(db: Session, m: Mci, meses: list[str] | None = None) -> SerieCabra:
    """Meta contra real de la MCI, un punto por mes (así se captura). Nivel: el valor de cada mes contra la meta.
    Acumulado: se suman mes a mes, partiendo de 0."""
    meses = meses or indicadores.meses(MESES_MCI)
    ver_ids = [v.id for v in m.versiones]
    meds = {}
    if ver_ids:
        meds = {x.periodo: float(x.valor) for x in db.scalars(select(Medicion).where(
            Medicion.tipo == "mci", Medicion.version_id.in_(ver_ids), Medicion.periodo.in_(meses)))}
    vig = catalogo.version_vigente(m.versiones)
    unidad = vig.unidad if vig else ""
    sentido = vig.sentido if vig else "mayor"
    dec = indicadores.decimales(m)
    nivel = _es_nivel(unidad, vig.tipo_meta if vig else "nivel", vig.fuente if vig else "captura")
    meta, real, cap = [], [], [ms in meds for ms in meses]
    if nivel:
        con_fecha = vig is not None and vig.tipo_meta == "acumulado"  # meta de avance con línea base: desde que entró en vigor
        for ms in meses:
            dia = min(_fin_mes(ms), hoy())
            meta.append(indicadores.objetivo(vig, dia) if vig and (not con_fecha or vig.vigente_desde <= dia) else None)
            real.append(meds.get(ms))
        nota = "Nivel: el valor capturado de cada mes contra la meta actual (no se suma)."
        if con_fecha and vig.fecha_meta:
            nota = (f"Avance hacia la meta: de {pvs_num(vig.linea_base)} el {vig.vigente_desde:%d/%m/%Y} a {pvs_num(vig.meta)} el "
                    f"{vig.fecha_meta:%d/%m/%Y}. La línea punteada es lo esperado a cada mes; la línea de arriba, la meta final.")
    else:
        mm = float(vig.meta) if vig and vig.meta is not None else None  # meta actual, sin el histórico
        ult = max((i for i, ms in enumerate(meses) if ms in meds), default=-1)
        am, ar = 0.0, 0.0
        for i, ms in enumerate(meses):
            am += mm or 0.0
            ar += meds.get(ms, 0.0)
            meta.append(am if mm is not None else None)
            real.append(ar if i <= ult else None)
        nota = "Acumulado con la meta actual: la meta y el real de cada mes se van sumando desde el inicio del periodo."
    # la meta a la vista en todas las MCI: con fecha, a dónde se llega; de nivel, la meta; acumulada, el total del periodo
    final, txt = None, ""
    if vig and vig.meta is not None:
        if nivel and vig.tipo_meta == "acumulado" and vig.fecha_meta:
            final, txt = float(vig.meta), f"Meta {vig.fecha_meta:%m/%Y}"
        elif nivel:
            final, txt = float(vig.meta), "Meta"
        elif meta and meta[-1] is not None:
            final, txt = meta[-1], f"Meta acumulada a {indicadores.nombre_mes(meses[-1], anio=False)[:3].lower()}"
    return SerieCabra(titulo=m.nombre, modo="nivel" if nivel else "acumulado", unidad=unidad, dec=dec if nivel else 0,
                      sems=list(meses), meta=meta, real=real, capturado=cap, sentido=sentido, nota=nota, periodo="mes",
                      meta_final=final, meta_final_txt=txt,
                      con_fecha=bool(nivel and vig and vig.tipo_meta == "acumulado" and vig.fecha_meta))


@dataclass
class GrupoMes:
    mes: str
    cumplidos: int = 0
    no_cumplidos: int = 0
    preds: list[dict] = field(default_factory=list)


def ejecutados_por_mes(db: Session, m: Mci, preds, sems: list[str], matriz) -> list[GrupoMes]:
    """Compromisos cerrados (cumplidos y no cumplidos) de las palancas de la MCI en el periodo, por mes y palanca."""
    ids = [p.id for p in preds]
    if not ids:
        return []
    comps = list(db.scalars(select(Compromiso).where(Compromiso.predictiva_id.in_(ids), Compromiso.semana.in_(sems),
                                                     Compromiso.estado.in_(("cumplido", "no_cumplido")),
                                                     Compromiso.archivado.is_(False))))
    filas = {p.id: (v, fila) for p, v, fila in matriz}
    out = []
    for ms in sorted({indicadores.mes_de(s) for s in sems}, reverse=True):
        g = GrupoMes(mes=ms)
        for p in preds:
            cs = sorted((c for c in comps if c.predictiva_id == p.id and indicadores.mes_de(c.semana) == ms),
                        key=lambda c: (c.estado != "cumplido", c.fecha_limite, c.id))
            v, fila = filas.get(p.id, (None, []))
            celdas = [c for c in fila if indicadores.mes_de(c.semana) == ms]
            logrado = sum(c.valor for c in celdas if c.valor is not None) if any(c.valor is not None for c in celdas) else None
            va = catalogo.version_vigente(p.versiones) if p.versiones else None  # meta actual × semanas del mes
            meta = float(va.meta_semanal) * len(celdas) if va and va.meta_semanal is not None and celdas else None
            sum_ok = not _es_nivel(v.unidad if v else "")
            cu = sum(1 for c in cs if c.estado == "cumplido")
            g.cumplidos += cu
            g.no_cumplidos += len(cs) - cu
            g.preds.append({"pred": p, "v": v, "cumplidos": cu, "no_cumplidos": len(cs) - cu, "lista": cs,
                            "logrado": logrado if sum_ok else None, "meta": meta if sum_ok else None,
                            "semanas": len(celdas)})
        out.append(g)
    return out


def tablero(db: Session, mcis: list[Mci], preds, mes: str | None = None) -> dict:
    """Todo lo que necesita la pestaña Gráfica del área, hasta el mes elegido en el tablero."""
    sems = ventana(mes)
    matriz = indicadores.matriz_predictivas(db, preds, sems, [])
    out = []
    for m in mcis:
        ps = [p for p in preds if p.mci_id == m.id]
        filas = [(p, v, f) for p, v, f in matriz if p.mci_id == m.id]
        out.append({"mci": m, "serie": serie_mci(db, m, indicadores.meses(MESES_MCI, mes) if mes else None),
                    "palancas": [serie_predictiva(p, f, sems) for p, _v, f in filas],
                    "semanales": [serie_predictiva(p, f, sems, por_semana=True) for p, _v, f in filas],
                    "meses": ejecutados_por_mes(db, m, ps, sems, filas)})
    return {"sems": sems, "mcis": out}
