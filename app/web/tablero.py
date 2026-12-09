"""Tablero (corte mensual), kárdex por indicador, captura de indicadores, diagnóstico IA por área y prompts por área."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (
    Area,
    Compromiso,
    DiagnosticoSemanal,
    Mci,
    Medicion,
    Predictiva,
    PromptArea,
    RecomendacionIA,
    Usuario,
    utcnow,
)
from ..services import captura_historial as ch
from ..services import catalogo, diagnostico, ia, indicadores, parametros, seguimiento, ventas_auto
from ..services.util import auditar, hoy, semana_iso
from . import graficas
from .base import flash, ir, render, requiere_direccion, requiere_lider, usuario_actual

router = APIRouter()


def _areas(db: Session) -> list[Area]:
    return [a for a in db.scalars(select(Area).where(Area.activo.is_(True)).order_by(Area.id))
            if indicadores.mcis_de(db, a.id)]


HISTORICO_VISTA = 4  # semanas anteriores que se muestran junto a la actual


def _semanas_vista(db: Session, area: Area, preds, sem: str) -> list[str]:
    """Columnas del seguimiento: la semana evaluada y hasta 4 anteriores CON movimiento (compromisos o capturas),
    aunque sean de otro mes o previas al arranque. Primero las que aún tienen compromisos abiertos."""
    from ..models import Medicion
    con_datos = {x for x in db.scalars(select(Compromiso.semana).where(Compromiso.area_id == area.id,
                                                                       Compromiso.estado != "cancelado",
                                                                       Compromiso.semana < sem).distinct())}
    ver_ids = [v.id for p in preds for v in p.versiones]
    if ver_ids:
        con_datos |= {x for x in db.scalars(select(Medicion.periodo).where(Medicion.tipo == "predictiva",
                                                                           Medicion.version_id.in_(ver_ids),
                                                                           Medicion.periodo < sem).distinct())
                      if "-W" in x}
    pendientes = {x for x in db.scalars(select(Compromiso.semana).where(Compromiso.area_id == area.id,
                                                                        Compromiso.estado == "abierto",
                                                                        Compromiso.semana < sem).distinct())}
    elegidas = sorted(pendientes, reverse=True)[:HISTORICO_VISTA]
    for x in sorted(con_datos - set(elegidas), reverse=True):
        if len(elegidas) >= HISTORICO_VISTA:
            break
        elegidas.append(x)
    return sorted(elegidas) + [sem]


def _consolidado_area(db: Session, area: Area, sem: str, sems8: list[str]) -> dict:
    """Todo lo del área en una página: medidas predictivas (las palancas), compromisos, voz del cliente, ideas y diagnóstico."""
    from datetime import timedelta as _td
    from ..models import Hallazgo, Idea, Objecion, Predictiva, SesionCliente
    preds = list(db.scalars(select(Predictiva).join(Mci).where(Mci.area_id == area.id, Mci.activo.is_(True),
                                                             Predictiva.activo.is_(True)).order_by(Mci.id, Predictiva.id)))
    sems8 = _semanas_vista(db, area, preds, sem)
    comps = list(db.scalars(select(Compromiso).where(Compromiso.area_id == area.id, Compromiso.semana.in_(sems8))))
    matriz = indicadores.matriz_predictivas(db, preds, sems8, comps)
    abiertos = sorted(db.scalars(select(Compromiso).where(Compromiso.area_id == area.id, Compromiso.estado == "abierto")),
                      key=lambda c: (c.fecha_limite, c.id))
    # jerarquía: cada MCI (meta) con su resultado semanal y, debajo, las predictivas que la mueven
    grupos = []
    for m in indicadores.mcis_de(db, area.id):
        filas = [f for f in matriz if f[0].mci_id == m.id]
        sr = indicadores.serie_mci(db, m, len(sems8), sem)
        grupos.append({"mci": m, "v": sr.version, "mes": sr.actual, "filas": filas, "dec": indicadores.decimales(m),
                       "racha": sr.racha})
    comps_sem = sorted((c for c in comps if c.semana == sem), key=lambda c: c.fecha_limite)
    desde = hoy() - _td(weeks=6)
    hall = list(db.scalars(select(Hallazgo).join(SesionCliente).where(SesionCliente.area_id == area.id,
                                                                       SesionCliente.fecha >= desde)))
    objs = list(db.scalars(select(Objecion).join(SesionCliente).where(SesionCliente.area_id == area.id,
                                                                       SesionCliente.fecha >= desde)))
    temas: dict[tuple[str, str], int] = {}
    for h in hall:
        temas[(h.cuadrante, h.tema)] = temas.get((h.cuadrante, h.tema), 0) + 1
    tipos: dict[str, list[int]] = {}
    for o in objs:
        t = tipos.setdefault(o.tipo, [0, 0])
        t[0] += 1
        t[1] += 1 if o.avanzo else 0
    n_ses = len({h.sesion_id for h in hall} | {o.sesion_id for o in objs})
    ideas = list(db.scalars(select(Idea).where(Idea.area_id == area.id, Idea.creado >= utcnow() - _td(days=90))
                            .order_by(Idea.actualizado.desc())))
    # el tablero de tareas no depende del mes elegido (el mes solo cambia el resultado de la MCI): siempre muestra los
    # abiertos y lo cerrado de las semanas recientes con movimiento, contadas desde la semana actual
    sem_hoy = semana_iso(hoy())
    if sem_hoy == sem:
        comps_tt = comps
    else:
        sems_hoy = _semanas_vista(db, area, preds, sem_hoy)
        comps_tt = list(db.scalars(select(Compromiso).where(Compromiso.area_id == area.id, Compromiso.semana.in_(sems_hoy))))
    from ..services import graficas_mci
    graf = graficas_mci.tablero(db, indicadores.mcis_de(db, area.id), preds, indicadores.mes_de(sem))
    graf["logo"] = graficas.logo_onecore(15)
    graf["slides"] = []  # modal de palancas: una lámina por palanca del área, en orden, para avanzar y retroceder
    for x in graf["mcis"]:
        x["svg"] = graficas.cabra(x["serie"])
        x["svgs"] = []
        for sp, ss in zip(x["palancas"], x["semanales"]):
            meses = [(g.mes, r) for g in x["meses"] for r in g.preds if r["pred"].id == sp.pred_id]
            ss = ss if sp.modo == "acumulado" else None  # un porcentaje ya se ve semana a semana: no hay segunda vista
            x["svgs"].append((sp, graficas.cabra(sp, grande=False), len(graf["slides"]),
                              ss, graficas.cabra(ss, grande=False) if ss else None))
            graf["slides"].append({"mci": x["mci"], "serie": sp, "svg": graficas.cabra(sp), "meses": meses,
                                   "sem": ss, "svg_sem": graficas.cabra(ss) if ss else None})
    rec_pred = ch.recientes(db, "pred", [p.id for p in preds])
    rec_mci = ch.recientes(db, "mci", [m.id for m in indicadores.mcis_de(db, area.id)])
    return {"rec_pred": rec_pred, "rec_mci": rec_mci, "graf": graf, "tablero": _tablero_tareas(db, area, preds, comps_tt, abiertos, sem), "ayf": [], "matriz": matriz, "grupos": grupos, "comps_sem": comps_sem, "sems8": sems8,
            "abiertos": abiertos, "pendientes_sem": {c.semana for c in abiertos},
            "temas": sorted(temas.items(), key=lambda x: -x[1])[:5], "tipos": sorted(tipos.items(), key=lambda x: -x[1][0]),
            "n_ses": n_ses, "ideas": ideas[:5], "ideas_estado": {k: sum(1 for i in ideas if i.estado == k)
                                                                   for k in ("propuesta", "validada", "en_curso", "implementada")},
            "diag": None}


from ..services.reporte_semanal import COLORES_GRUPO  # compartidos con la junta semanal


def _resumen_grupo(cs, estados) -> dict:
    from ..services import reporte_semanal as rs
    return rs.resumen_grupo(cs, estados)


def _valor_periodo(db: Session, tipo: str, versiones, periodo: str):
    ids = [x.id for x in versiones]
    if not ids:
        return None
    return db.scalar(select(Medicion).where(Medicion.tipo == tipo, Medicion.version_id.in_(ids), Medicion.periodo == periodo))


def _tablero_tareas(db: Session, area: Area, preds, comps, abiertos, sem: str | None = None) -> list[dict]:
    """Vista de tablero (tipo lista de tareas): MCI › grupo por medida predictiva › compromisos › subtareas.
    Entran los abiertos de cualquier semana y lo cerrado de las semanas visibles."""
    from ..services import reporte_semanal as rs
    excs = seguimiento.excepciones_aprobadas(db)
    todos = {c.id: c for c in list(abiertos) + [c for c in comps if c.estado != "cancelado"]}
    estados = {cid: rs.estado(c, excs) for cid, c in todos.items()}
    orden = lambda c: (0 if c.estado == "abierto" else 1, c.fecha_limite, c.id)
    # lápiz de captura rápida: el valor del mes de la MCI y el de la semana de cada medida predictiva
    disp = indicadores.semanas(8)
    sem = sem if sem in disp else disp[-1]
    mes = indicadores.mes_de(sem)
    celdas = {p.id: fila[0] for p, _v, fila in indicadores.matriz_predictivas(db, preds, [sem], [])}
    out, i = [], 0
    for m in indicadores.mcis_de(db, area.id):
        grupos = []
        for p in [p for p in preds if p.mci_id == m.id]:
            cs = sorted((c for c in todos.values() if c.predictiva_id == p.id), key=orden)
            pv = catalogo.version_vigente(p.versiones, indicadores.viernes_de(sem)) or catalogo.version_vigente(p.versiones)
            grupos.append({"pred": p, "color": COLORES_GRUPO[i % len(COLORES_GRUPO)], "comps": cs,
                           "res": _resumen_grupo(cs, estados), "v": pv,
                           "med": _valor_periodo(db, "predictiva", p.versiones, sem), "celda": celdas.get(p.id)})
            i += 1
        mv = catalogo.version_vigente(m.versiones, indicadores.ultimo_dia(mes)) or catalogo.version_vigente(m.versiones)
        sr = indicadores.serie_mci(db, m, 1, sem)  # situación actual: valor del mes contra lo esperado a la fecha
        out.append({"mci": m, "grupos": grupos, "v": mv, "auto": ventas_auto.es_auto(m), "pm": sr.actual, "racha": sr.racha,
                    "med": _valor_periodo(db, "mci", m.versiones, mes), "dec": indicadores.decimales(m)})
    ids_pred = {p.id for p in preds}
    sueltos = sorted((c for c in todos.values() if c.predictiva_id not in ids_pred), key=orden)
    if sueltos:
        out.append({"mci": None, "grupos": [{"pred": None, "color": "#C4C4C4", "comps": sueltos,
                                             "res": _resumen_grupo(sueltos, estados)}]})
    return {"mcis": out, "estados": estados, "rs": rs, "sem": sem, "mes": mes, "puede": _puede_capturar}


def _panel_ayf(db: Session, area: Area) -> list:
    """Recuadro informativo de Ventas con lo que sale de Panel AYF (no es MCI: no lleva compromisos ni racha)."""
    if area.clave != "ventas":
        return []
    out = []
    datos = None
    for clave in ("ventas-base", "ventas-facturacion"):
        m = db.scalar(select(Mci).where(Mci.clave == clave))
        if m and ventas_auto.es_auto(m):
            datos = datos or ventas_auto.Datos(db)
            r = ventas_auto.resumen(db, m, datos)
            if r:
                out.append(r)
    return out


def _resumen_areas(db: Session, areas: list[Area], sem: str, rachas_mci: dict[int, str]) -> list[dict]:
    sems4 = indicadores.semanas(4, sem)
    excs = seguimiento.excepciones_aprobadas(db)
    out = []
    for a in areas:
        rachas = [rachas_mci[m.id] for m in indicadores.mcis_de(db, a.id) if m.id in rachas_mci]
        comps = list(db.scalars(select(Compromiso).where(Compromiso.area_id == a.id, Compromiso.semana.in_(sems4))))
        cu = seguimiento.cumplimiento(comps, excs)
        out.append({"area": a, "ganando": rachas.count("ganando"), "perdiendo": rachas.count("perdiendo"),
                    "total": len(rachas), "pct": cu.pct,
                    })
    return out


@router.get("/")
def tablero(request: Request, area: str = "todas", mes: str | None = None, db: Session = Depends(get_db),
            u: Usuario = Depends(usuario_actual)):
    mes = indicadores.mes_valido(mes)
    sem = indicadores.semana_de_mes(mes)
    areas = _areas(db)
    sel = next((a for a in areas if a.clave == area), None)
    mcis = indicadores.mcis_de(db, sel.id if sel else None)
    todas = indicadores.mcis_de(db)
    rachas_mci = {m.id: indicadores.serie_mci(db, m, 1, sem).racha[0] for m in todas}
    ganando = sum(1 for m in mcis if rachas_mci.get(m.id) == "ganando")
    perdiendo = sum(1 for m in mcis if rachas_mci.get(m.id) == "perdiendo")
    sem_ant = indicadores.semanas(2, sem)[0]
    comps_ant = list(db.scalars(select(Compromiso).where(Compromiso.semana == sem_ant)))
    if sel:
        comps_ant = [c for c in comps_ant if c.area_id == sel.id]
    cerrados = [c for c in comps_ant if c.estado in ("cumplido", "no_cumplido")]
    personas = [p for p in seguimiento.estado_personas(db, sel.id if sel else None)
                if p.usuario.en_indicador_personas is not False]  # Configurar › Usuarios decide quién aparece
    sems8 = indicadores.semanas_mes(mes) or [sem]  # semanas del mes evaluado (seguimiento semanal)
    tiras = indicadores.semanas_persona(db, [p.usuario.id for p in personas], sems8)
    diags = []  # el diagnóstico semanal de GuardIA se retiró
    sin_rem = sum(1 for c in db.scalars(select(Compromiso).where(Compromiso.estado == "no_cumplido"))
                  if seguimiento.sin_remediacion(c) and (not sel or c.area_id == sel.id))
    cons = _consolidado_area(db, sel, sem, sems8) if sel else None
    resumen_areas = None if sel else _resumen_areas(db, areas, sem, rachas_mci)
    from .captura import _opciones_captura
    opciones = _opciones_captura(db, u) if sel else {}
    if opciones:
        opciones["sem_nc"] = opciones.pop("sem")  # el formulario siempre registra en la semana en curso
        opciones["areas_nc"] = opciones.pop("areas")  # el tablero ya usa "areas" para el filtro
    n_arch = 0
    if sel:
        from .archivo import archivo
        n_arch = len(archivo(db, u, sel.id))
    return render(request, "tablero.html", u, "inicio", areas=areas, sel=sel, sem=sem, mes=mes, n_mci=len(mcis),
                  mes_de=indicadores.mes_de, inicio=indicadores.inicio_seguimiento(),
                  meses=indicadores.meses_disponibles(), nombre_mes=indicadores.nombre_mes,
                  adaptacion=indicadores.semanas_adaptacion(),
                  n_arch=n_arch, seg=seguimiento, **opciones,
                  cons=cons, resumen_areas=resumen_areas,
                  ganando=ganando, perdiendo=perdiendo, cumplidos_ant=sum(1 for c in cerrados if c.estado == "cumplido"),
                  cerrados_ant=len(cerrados), sem_ant=sem_ant, sin_rem=sin_rem, personas=personas, tiras=tiras,
                  sems8=sems8, diags=diags)


@router.get("/kardex")
def kardex_area(area: str, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    a = db.scalar(select(Area).where(Area.clave == area))
    ms = indicadores.mcis_de(db, a.id) if a else []
    if not ms:
        raise HTTPException(404, "Esa área no tiene indicadores.")
    return ir(f"/kardex/{ms[0].id}")


@router.get("/kardex/{mid}")
def kardex(mid: int, request: Request, semana: str | None = None, db: Session = Depends(get_db),
           u: Usuario = Depends(usuario_actual)):
    """Kárdex: el resultado de la MCI por mes y los compromisos de sus semanas."""
    from types import SimpleNamespace
    m = db.get(Mci, mid)
    if not m:
        raise HTTPException(404)
    sem = semana or semana_iso(hoy())
    sr = indicadores.serie_mci(db, m, 26, sem, n_meses=12)
    sems = [p.semana for p in sr.puntos]
    eventos = indicadores.eventos_mci(db, m, sems)
    eventos_mes = [(indicadores.mes_de(s_), t) for s_, t in eventos]
    mensual = sr.por_mes()
    dec = indicadores.decimales(m)
    unidad = sr.version.unidad if sr.version else ""
    ultimos4 = sr.puntos[-4:]
    cum4 = sum(p.cumplidos for p in ultimos4)
    tot4 = sum(p.compromisos for p in ultimos4)
    pred_ids = [p.id for p in m.predictivas]
    comps_sem = list(db.scalars(select(Compromiso).where(Compromiso.predictiva_id.in_(pred_ids), Compromiso.semana == sem)
                                .order_by(Compromiso.fecha_limite))) if pred_ids else []
    preds = []
    for p in m.predictivas:
        if not p.activo:
            continue
        cs = [c for c in comps_sem if c.predictiva_id == p.id]
        hechos = sum(1 for c in cs if c.estado == "cumplido")
        preds.append((p, hechos, len(cs)))
    diags: dict = {}  # el diagnóstico semanal de GuardIA se retiró
    ev_por_mes: dict[str, list[str]] = {}
    for ms, t in eventos_mes:
        ev_por_mes.setdefault(ms, []).append(t)
    filas = []
    for i in range(len(mensual) - 1, -1, -1):
        p = mensual[i]
        prev = mensual[i - 1] if i else None
        mov = p.valor - prev.valor if (p.valor is not None and prev and prev.valor is not None) else None
        filas.append({"p": p, "mov": mov, "eventos": ev_por_mes.get(p.semana, []), "diag": diags.get(p.semana)})
    ultimo_diag = None
    dec_obj = 1 if (sr.version and sr.version.tipo_meta == "acumulado") else dec
    grafica = graficas.kardex(SimpleNamespace(puntos=mensual), eventos_mes, unidad, dec, periodo="mes",
                              etiqueta=lambda x: indicadores.nombre_mes(x, False)[:3])
    return render(request, "kardex.html", u, "inicio", m=m, sr=sr, sem=sem, dec=dec, dec_obj=dec_obj, unidad=unidad,
                  grafica=grafica, eventos=eventos_mes, filas=filas, preds=preds, nombre_mes=indicadores.nombre_mes,
                  comps_sem=comps_sem, cum4=cum4, tot4=tot4, areas=_areas(db), hermanas=indicadores.mcis_de(db, m.area_id),
                  rem_ok=sum(p.remediados for p in sr.puntos), rem_texto=sum(p.solo_texto for p in sr.puntos),
                  ultimo_diag=ultimo_diag, seg=seguimiento, puede_capturar=_puede_capturar(u, m))


# ---------------------------------------------------------------- captura semanal

def _puede_capturar(u: Usuario, m: Mci) -> bool:
    return u.es_direccion or m.dueno_id == u.id or (u.rol == "lider" and u.area_id == m.area_id)


@router.get("/indicadores/captura")
def captura(request: Request, mes: str | None = None, semana: str | None = None, db: Session = Depends(get_db),
            u: Usuario = Depends(usuario_actual)):
    """Grid de captura de los últimos 3 meses: MCI por mes y medidas predictivas por semana, con señales de faltante y
    de cambio reciente; cada renglón abre su bitácora."""
    todas = [m for m in indicadores.mcis_de(db) if _puede_capturar(u, m)]
    ms = [m for m in todas if not ventas_auto.es_auto(m)]
    if not todas:
        raise HTTPException(403, "No tienes indicadores de captura manual.")
    preds = [p for m in todas for p in m.predictivas if p.activo]
    # grid de captura: un renglón por indicador y una columna por periodo (3 meses), con señales y bitácora
    gm = [(m, catalogo.version_vigente(m.versiones), ch.grid(db, "mci", m)[0], indicadores.decimales(m)) for m in ms]
    gp = [(p, catalogo.version_vigente(p.versiones), ch.grid(db, "pred", p)[0], 1) for p in preds]
    cols_m, meses_m = ch.encabezado("mci")
    cols_p, meses_p = ch.encabezado("pred")
    notas = {m.id: (db.scalar(select(Medicion.nota).where(Medicion.tipo == "mci", Medicion.version_id.in_([x.id for x in m.versiones]),
                                                          Medicion.periodo == indicadores.mes_actual())) if m.versiones else None) for m in ms}
    return render(request, "captura_mediciones.html", u, "indicadores", gm=gm, gp=gp, cols_m=cols_m, meses_m=meses_m,
                  cols_p=cols_p, meses_p=meses_p, notas=notas, auto=[m for m in todas if ventas_auto.es_auto(m)],
                  mes_actual=indicadores.mes_actual(), nombre_mes=indicadores.nombre_mes, dias_reciente=ch.DIAS_RECIENTE)


@router.post("/indicadores/captura-grid")
async def guardar_captura_grid(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    """Guarda el grid de Indicadores › Captura (sección MCI o predictivas). Corregir un valor existente pide motivo."""
    form = await request.form()
    tipo = "mci" if form.get("seccion") == "mci" else "pred"
    todas = [m for m in indicadores.mcis_de(db) if _puede_capturar(u, m)]
    if tipo == "mci":
        objs = {m.id: m for m in todas if not ventas_auto.es_auto(m)}
    else:
        objs = {p.id: p for m in todas for p in m.predictivas if p.activo}
    motivo = str(form.get("motivo") or "").strip()
    n_nuevo, n_cambio, sin_motivo, malos = ch.guardar_lote(db, tipo, objs, form, u.id, motivo)
    ancla = "#mci" if tipo == "mci" else "#predictivas"
    if malos:
        flash(request, "No se guardó: hay valores que no son números (" + ", ".join(malos[:4]) + ").", "error")
        return ir("/indicadores/captura" + ancla)
    if sin_motivo:
        flash(request, f"No se guardó: cambiaste {len(sin_motivo)} valor(es) ya capturado(s); escribe el motivo del cambio.", "error")
        return ir("/indicadores/captura" + ancla)
    if tipo == "mci":  # nota del mes actual
        for m in objs.values():
            if f"nota_{m.id}" in form:
                nota = str(form.get(f"nota_{m.id}") or "").strip()[:500] or None
                med = ch.medicion(db, "mci", m.versiones, indicadores.mes_actual())
                if med is not None and (med.nota or None) != nota:
                    med.nota = nota
    db.commit()
    if n_nuevo or n_cambio:
        partes = ([f"{n_nuevo} capturado(s)"] if n_nuevo else []) + ([f"{n_cambio} corregido(s) con su motivo en la bitácora"] if n_cambio else [])
        flash(request, "Listo: " + " y ".join(partes) + ".")
    else:
        flash(request, "No hubo cambios en los valores.")
    return ir("/indicadores/captura" + ancla)


@router.post("/indicadores/captura")
async def guardar_captura(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    form = await request.form()
    mes = indicadores.mes_valido(str(form.get("mes") or ""))
    sem = str(form.get("semana") or semana_iso(hoy()))
    if sem not in indicadores.semanas(8):
        raise HTTPException(400, "Semana inválida.")
    n = _guardar_mci(db, u, form, mes)
    n_mci = n
    n += _guardar_predictivas(db, u, form, sem)
    if n:
        auditar(db, "captura", "mediciones", None, u.id, mes=mes if n_mci else None, semana=sem if n > n_mci else None, n=n)
    db.commit()
    donde = indicadores.nombre_mes(mes).lower() if n_mci else f"la semana {sem[-2:]}"
    flash(request, f"{n} valor(es) guardados para {donde}." if n else "No se capturó ningún valor.")
    volver = str(form.get("volver") or "")
    if volver.startswith("/") and not volver.startswith("//"):  # atajo del lápiz: regresa a donde estaba
        return ir(volver)
    return ir(f"/indicadores/captura?mes={mes}&semana={sem}" + ("#predictivas" if n > n_mci else ""))


def _guardar_mci(db: Session, u: Usuario, form, mes: str) -> int:
    """Resultado mensual de las MCI (solo los campos que vienen en el formulario)."""
    n = 0
    dia = indicadores.ultimo_dia(mes)
    for m in indicadores.mcis_de(db):
        raw = str(form.get(f"valor_{m.id}") or "").strip().replace(",", "")
        if not raw or not _puede_capturar(u, m) or ventas_auto.es_auto(m):
            continue
        try:
            valor = float(raw.rstrip("%"))
        except ValueError:
            continue
        v = catalogo.version_vigente(m.versiones, dia) or catalogo.version_vigente(m.versiones)
        if not v:
            continue
        nota = str(form.get(f"nota_{m.id}") or "").strip()[:500] or None
        motivo = str(form.get(f"motivo_{m.id}") or form.get("motivo") or "").strip()
        if ch.guardar(db, "mci", m, mes, valor, u.id, motivo or "Captura de indicadores", nota) != "igual":
            n += 1
    return n


def _guardar_predictivas(db: Session, u: Usuario, form, sem: str) -> int:
    """Valores semanales de las medidas predictivas."""
    n = 0
    dia = indicadores.viernes_de(sem)
    for m in indicadores.mcis_de(db):
        if not _puede_capturar(u, m):
            continue
        for p in m.predictivas:
            raw = str(form.get(f"pred_{p.id}") or "").strip().replace(",", "")
            if not raw or not p.versiones:
                continue
            try:
                valor = float(raw.rstrip("%"))
            except ValueError:
                continue
            motivo = str(form.get("motivo") or "").strip()
            if ch.guardar(db, "pred", p, sem, valor, u.id, motivo or "Captura de indicadores") != "igual":
                n += 1
    return n


# ---------------------------------------------------------------- captura por periodo con histórico

def _indicador(db: Session, tipo: str, rid: int):
    """(objeto, mci dueña, versión vigente) del indicador; 404 si no existe."""
    if tipo == "mci":
        obj = db.get(Mci, rid)
        mci = obj
    elif tipo == "pred":
        obj = db.get(Predictiva, rid)
        mci = obj.mci if obj else None
    else:
        obj = mci = None
    if obj is None or mci is None:
        raise HTTPException(404)
    return obj, mci, catalogo.version_vigente(obj.versiones)


@router.get("/indicadores/historial/{tipo}/{rid}")
def historial_captura(request: Request, tipo: str, rid: int, db: Session = Depends(get_db),
                      u: Usuario = Depends(usuario_actual)):
    """Grid de los últimos 3 meses (semanas o meses) para capturar lo faltante, con la bitácora de cambios."""
    obj, mci, v = _indicador(db, tipo, rid)
    celdas, meses, log = ch.grid(db, tipo, obj)
    auto = tipo == "mci" and ventas_auto.es_auto(mci)
    usuarios = {x.id: x for x in db.scalars(select(Usuario).where(Usuario.id.in_({e.usuario_id for e in log})))} if log else {}
    dec = indicadores.decimales(mci) if tipo == "mci" else 1
    return render(request, "captura_historial.html", u, "tablero", tipo=tipo, obj=obj, mci=mci, v=v, celdas=celdas,
                  meses=meses, log=log, usuarios=usuarios, auto=auto, puede=_puede_capturar(u, mci) and not auto,
                  dec=dec, dias_reciente=ch.DIAS_RECIENTE, nombre_mes=indicadores.nombre_mes)


@router.post("/indicadores/historial/{tipo}/{rid}")
async def guardar_historial_captura(request: Request, tipo: str, rid: int, db: Session = Depends(get_db),
                                    u: Usuario = Depends(usuario_actual)):
    obj, mci, _v = _indicador(db, tipo, rid)
    url = f"/indicadores/historial/{tipo}/{rid}"
    if not _puede_capturar(u, mci) or (tipo == "mci" and ventas_auto.es_auto(mci)):
        flash(request, "No puedes capturar este indicador.", "error")
        return ir(url)
    form = await request.form()
    motivo = str(form.get("motivo") or "").strip()
    periodos = ch.ventana_meses() if tipo == "mci" else ch.ventana_semanas()
    actuales = ch.mediciones(db, tipo, obj.versiones, periodos)
    nuevos: dict[str, float] = {}
    malos = []
    for p in periodos:
        raw = str(form.get(f"v_{p}") or "").strip().replace(",", "").rstrip("%")
        if not raw:
            continue  # vacío no borra: los valores capturados no se eliminan
        try:
            nuevos[p] = float(raw)
        except ValueError:
            malos.append(p)
    cambian = [p for p, val in nuevos.items() if p in actuales and abs(float(actuales[p].valor) - val) >= 1e-9]
    if malos:
        flash(request, "Hay valores que no son números; revisa las celdas marcadas.", "error")
        return ir(url)
    if cambian and len(motivo) < 5:
        flash(request, f"Cambiaste {len(cambian)} valor(es) ya capturado(s): escribe el motivo del cambio (mínimo 5 letras).", "error")
        return ir(url)
    n_nuevo = n_cambio = 0
    for p, val in nuevos.items():
        r = ch.guardar(db, tipo, obj, p, val, u.id, motivo if p in cambian else "")
        n_nuevo += r == "nuevo"
        n_cambio += r == "cambio"
    db.commit()
    if n_nuevo or n_cambio:
        partes = ([f"{n_nuevo} capturado(s)"] if n_nuevo else []) + ([f"{n_cambio} corregido(s) con su motivo en la bitácora"] if n_cambio else [])
        flash(request, "Listo: " + " y ".join(partes) + ".")
    else:
        flash(request, "No hubo cambios.")
    return ir(url)


# ---------------------------------------------------------------- diagnóstico IA por área

@router.get("/diagnostico")
def ver_diagnostico(request: Request, u: Usuario = Depends(usuario_actual)):
    """El diagnóstico semanal de GuardIA por área se retiró (ni en el tablero ni en segundo plano)."""
    return ir("/")


@router.post("/diagnostico/generar")
def generar_diagnostico(request: Request, u: Usuario = Depends(usuario_actual)):
    flash(request, "El diagnóstico de GuardIA por área ya no está disponible.", "error")
    return ir("/")


@router.get("/recomendaciones/{rid}/compromiso")
def recomendacion_a_compromiso(rid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    r = db.get(RecomendacionIA, rid)
    if not r:
        raise HTTPException(404)
    return ir(f"/compromisos?scope=mios&rec={r.id}#nuevo-compromiso")


@router.post("/recomendaciones/{rid}/descartar")
def descartar_recomendacion(rid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_lider)):
    r = db.get(RecomendacionIA, rid)
    if not r:
        raise HTTPException(404)
    r.estado = "descartada"
    auditar(db, "descartar", "recomendacion", r.id, u.id)
    db.commit()
    a = db.get(Area, r.area_id)
    return ir(f"/diagnostico?area={a.clave}")


# ---------------------------------------------------------------- prompts por área

@router.get("/admin/prompts")
def prompts(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    areas = list(db.scalars(select(Area).order_by(Area.id)))
    vig = {a.id: diagnostico.prompt_vigente(db, a) for a in areas}
    hist = {a.id: list(db.scalars(select(PromptArea).where(PromptArea.area_id == a.id).order_by(PromptArea.version.desc())))
            for a in areas}
    return render(request, "admin_prompts.html", u, "admin", areas=areas, vig=vig, hist=hist, tab="prompts")


@router.post("/admin/prompts/{aid}")
def guardar_prompt(aid: int, request: Request, especialidad: str = Form(...), instrucciones: str = Form(...),
                   motivo: str = Form(...), db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    a = db.get(Area, aid)
    if not a or not motivo.strip():
        raise HTTPException(400, "El cambio requiere motivo.")
    actual = diagnostico.prompt_vigente(db, a)
    for p in db.scalars(select(PromptArea).where(PromptArea.area_id == a.id, PromptArea.activo.is_(True))):
        p.activo = False
    db.add(PromptArea(area_id=a.id, version=(actual.version + 1) if actual else 1, especialidad=especialidad.strip()[:300],
                      instrucciones=instrucciones.strip(), motivo=motivo.strip(), creado_por=u.id))
    auditar(db, "prompt", "area", a.id, u.id, motivo=motivo)
    db.commit()
    flash(request, f"Nueva versión del especialista de {a.nombre}. Los diagnósticos anteriores conservan la versión con la que se hicieron.")
    return ir("/admin/prompts")
