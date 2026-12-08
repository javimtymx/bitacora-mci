"""Roadmap de valor (Innovación): lienzo maestro, mapa de oportunidades, roadmap Ahora / Siguiente / Después,
sprints de valor y sus versiones. Ver services/roadmap_valor.py."""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (
    ROADMAP_ESTADOS,
    ROADMAP_HORIZONTES,
    Iniciativa,
    Mci,
    PropuestaValor,
    RoadmapTarjeta,
    RoadmapVersion,
    Usuario,
    utcnow,
)
from ..services import roadmap_valor as rv
from ..services.util import auditar
from . import graficas
from .base import flash, ir, render, requiere_direccion, requiere_lider

router = APIRouter()
TABS = ("roadmap", "lienzo", "mapa", "versiones")


def _arrancar(fondo: BackgroundTasks, lz) -> None:
    fondo.add_task(rv.correr, lz.id)


def _contexto(db: Session) -> dict:
    lz = rv.ultimo_lienzo(db)
    listo = rv.ultimo_lienzo(db, listo=True)
    n_inis = db.scalar(select(Iniciativa.id).limit(1)) is not None
    con_pv = len({i for (i,) in db.execute(select(PropuestaValor.iniciativa_id).where(PropuestaValor.estado == "listo"))})
    total = len(list(db.scalars(select(Iniciativa.id).where(Iniciativa.decision != "descartar"))))
    borrador = next(iter(rv.ordenados(db, RoadmapVersion, RoadmapVersion.estado == "borrador", orden=(RoadmapVersion.version.desc(),), limite=1)), None)
    return {"lz": lz, "listo": listo, "hay_clusters": n_inis, "con_pv": con_pv, "total_clusters": total, "borrador": borrador}


@router.get("/roadmap")
def ver(request: Request, fondo: BackgroundTasks, tab: str = "roadmap", vista: str = "socio", db: Session = Depends(get_db),
        u: Usuario = Depends(requiere_lider)):
    ctx = _contexto(db)
    lz, listo = ctx["lz"], ctx["listo"]
    if lz and rv.vencido(lz):  # el proceso se cayó: se reanuda donde se quedó
        _arrancar(fondo, lz)
    tab = tab if tab in TABS else "roadmap"
    tarjetas = rv.ordenados(db, RoadmapTarjeta, RoadmapTarjeta.estado != "descartada", orden=(RoadmapTarjeta.orden, RoadmapTarjeta.id))
    carriles = [c for c in rv.CARRILES if any(t.carril == c for t in tarjetas)]
    mad = rv.madurez(db, listo)
    puntos = rv.mapa_puntos(listo) if listo else []
    mcis = {m.id: m for m in db.scalars(select(Mci))}
    avances = {t.id: rv.avance_tarjeta(t) for t in tarjetas if t.proyecto_id}
    versiones = rv.ordenados(db, RoadmapVersion, orden=(RoadmapVersion.version.desc(),), limite=30)
    return render(request, "roadmap.html", u, "roadmap", tab=tab, vista="equipo" if vista == "equipo" else "socio",
                  tarjetas=tarjetas, carriles=carriles, horizontes=ROADMAP_HORIZONTES, estados=ROADMAP_ESTADOS,
                  madurez=mad, mapa_svg=graficas.mapa_oportunidades(puntos) if puntos else None,
                  top=rv.top_oportunidades(listo) if listo else [], bloques=rv.BLOQUES, cliente=rv.CLIENTE,
                  avance=rv.avance(lz) if lz else None, mcis=mcis, avances=avances, versiones=versiones,
                  puede=u.es_direccion, **ctx)


@router.get("/roadmap/estado")
def estado(fondo: BackgroundTasks, db: Session = Depends(get_db), u: Usuario = Depends(requiere_lider)):
    lz = rv.ultimo_lienzo(db)
    if not lz:
        return JSONResponse({"estado": "sin"})
    if rv.vencido(lz):  # se cayó el proceso: se reanuda desde donde se quedó
        _arrancar(fondo, lz)
    return JSONResponse({"estado": lz.estado, "error": lz.error, **rv.avance(lz)})


@router.post("/roadmap/recalcular")
async def recalcular(request: Request, fondo: BackgroundTasks, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    form = await request.form()
    lz = rv.iniciar(db, u, str(form.get("motivo") or ""))
    db.commit()
    _arrancar(fondo, lz)
    flash(request, "GuardIA está recalculando el lienzo maestro y el roadmap. Lo aprobado y lo que ya es proyecto no se toca.")
    return ir("/roadmap?tab=versiones")


@router.post("/roadmap/reintentar")
def reintentar(request: Request, fondo: BackgroundTasks, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    lz = rv.ultimo_lienzo(db)
    if lz and lz.estado == "error":
        rv.reintentar(db, lz)
        db.commit()
        _arrancar(fondo, lz)
        flash(request, "Se retomó el cálculo desde la etapa que falló.")
    return ir("/roadmap?tab=versiones")


@router.post("/roadmap/versiones/{vid}/aplicar")
async def aplicar(vid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    v = db.get(RoadmapVersion, vid)
    if not v or v.estado != "borrador":
        raise HTTPException(404)
    form = await request.form()
    n = rv.aplicar(db, v, set(form.getlist("cambio")), u)
    for otra in db.scalars(select(RoadmapVersion).where(RoadmapVersion.estado == "borrador", RoadmapVersion.id != v.id)):
        otra.estado = "descartada"  # una propuesta vieja ya no aplica sobre el roadmap nuevo
    db.commit()
    flash(request, f"Roadmap v{v.version} aplicado: {n['nuevas']} tarjeta(s) nueva(s), {n['cambiadas']} actualizada(s), {n['salen']} retirada(s).")
    return ir("/roadmap")


@router.post("/roadmap/versiones/{vid}/descartar")
def descartar_version(vid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    v = db.get(RoadmapVersion, vid)
    if v and v.estado == "borrador":
        v.estado = "descartada"
        auditar(db, "descartar", "roadmap_version", v.id, u.id)
        db.commit()
        flash(request, f"Se descartó la propuesta v{v.version}; el roadmap se queda como estaba.")
    return ir("/roadmap?tab=versiones")


# ---------------------------------------------------------------- tarjeta (sprint de valor)

def _tarjeta(db: Session, tid: int) -> RoadmapTarjeta:
    t = db.get(RoadmapTarjeta, tid)
    if not t:
        raise HTTPException(404)
    return t


@router.get("/roadmap/tarjetas/{tid}")
def ver_tarjeta(tid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_lider)):
    t = _tarjeta(db, tid)
    lz = rv.ultimo_lienzo(db, listo=True)
    propias = {k for e in t.epicas or [] for k in e.get("miembros", [])}
    libres = [e for e in rv.epicas_libres(db, lz, excepto=t.id) if not (set(e["miembros"]) & propias)] if lz else []
    inis = {i.id: i for i in db.scalars(select(Iniciativa).where(Iniciativa.id.in_(t.iniciativas or [0])))}
    por_id = rv.por_id_cliente(lz) if lz else {}
    return render(request, "roadmap_tarjeta.html", u, "roadmap", t=t, libres=libres, inis=inis, por_id=por_id,
                  horizontes=ROADMAP_HORIZONTES, estados=ROADMAP_ESTADOS, carriles=rv.CARRILES, avance=rv.avance_tarjeta(t),
                  puede=u.es_direccion, editable=u.es_direccion and t.estado in ("propuesta", "aprobada"), lz=lz,
                  nombre_bloque=rv.NOMBRE_BLOQUE)


@router.post("/roadmap/tarjetas/{tid}/decidir")
async def decidir(tid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    t = _tarjeta(db, tid)
    form = await request.form()
    acc = str(form.get("accion") or "")
    if t.estado == "proyecto" and acc != "horizonte":
        flash(request, "Ya es proyecto: su avance se sigue en Proyectos.", "error")
        return ir(f"/roadmap/tarjetas/{t.id}")
    antes = {"estado": t.estado, "horizonte": t.horizonte, "carril": t.carril}
    if acc == "aprobar":
        t.estado = "aprobada"
    elif acc == "descartar":
        t.estado = "descartada"
    elif acc == "reabrir":
        t.estado = "propuesta"
    elif acc == "horizonte" and form.get("horizonte") in ROADMAP_HORIZONTES:
        t.horizonte = str(form.get("horizonte"))
    elif acc == "datos":
        t.titulo = " ".join(str(form.get("titulo") or t.titulo).split())[:200] or t.titulo
        t.resultado = str(form.get("resultado") or "").strip()[:1000]
        t.indicador = str(form.get("indicador") or "").strip()[:300]
        if form.get("carril") in rv.CARRILES:
            t.carril = str(form.get("carril"))
        if t.estado == "propuesta":
            t.estado = "aprobada"  # editada a mano: queda fija para que el recálculo no la cambie
    else:
        raise HTTPException(400)
    t.decidido_por, t.decidido_en, t.actualizado = u.id, utcnow(), utcnow()
    auditar(db, acc, "roadmap_tarjeta", t.id, u.id, antes=antes, despues={"estado": t.estado, "horizonte": t.horizonte, "carril": t.carril})
    db.commit()
    flash(request, {"aprobar": "Aprobada: queda fija en el roadmap.", "descartar": "Descartada.", "reabrir": "Vuelve a ser propuesta.",
                    "horizonte": f"Movida a {ROADMAP_HORIZONTES[t.horizonte]}.", "datos": "Datos guardados; la tarjeta queda fija."}[acc])
    return ir(f"/roadmap/tarjetas/{t.id}" if acc != "descartar" else "/roadmap")


@router.post("/roadmap/tarjetas/{tid}/epicas")
async def epicas(tid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    """Agregar o quitar épicas del sprint: el valor y el esfuerzo se recalculan; la tarjeta queda fija (aprobada)."""
    t = _tarjeta(db, tid)
    lz = rv.ultimo_lienzo(db, listo=True)
    if t.estado not in ("propuesta", "aprobada") or not lz:
        raise HTTPException(400)
    form = await request.form()
    por_id = {e["id"]: e for e in lz.epicas or []}
    quitar, agregar = str(form.get("quitar") or ""), str(form.get("agregar") or "")
    # las épicas guardadas pueden venir de un lienzo anterior: se toman en su versión vigente si existe
    vig = []
    for e in t.epicas or []:
        if e.get("id") == quitar:
            continue
        nueva = next((x for x in lz.epicas or [] if set(x["miembros"]) & set(e.get("miembros", []))), None)
        vig.append(nueva or e)
    propias = {k for e in vig for k in e.get("miembros", [])}
    if agregar and agregar in por_id and not (set(por_id[agregar]["miembros"]) & propias) \
            and agregar in {e["id"] for e in rv.epicas_libres(db, lz, excepto=t.id)}:
        vig.append(por_id[agregar])
    rv.recomponer(t, vig, lz)
    if t.estado == "propuesta":
        t.estado = "aprobada"
    t.decidido_por, t.decidido_en = u.id, utcnow()
    auditar(db, "epicas", "roadmap_tarjeta", t.id, u.id, quitar=quitar, agregar=agregar)
    db.commit()
    flash(request, f"Sprint recalculado: valor {float(t.valor):g}, esfuerzo {float(t.esfuerzo):g} puntos. Queda fijo en el roadmap.")
    return ir(f"/roadmap/tarjetas/{t.id}")


@router.post("/roadmap/tarjetas/{tid}/proyecto")
def a_proyecto(tid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    t = _tarjeta(db, tid)
    if t.estado == "descartada" or not t.epicas:
        flash(request, "Esta tarjeta no tiene épicas para convertir.", "error")
        return ir(f"/roadmap/tarjetas/{t.id}")
    p = rv.a_proyecto(db, t, u)
    db.commit()
    db.refresh(p)
    flash(request, f"Se creó el proyecto PR-{p.id} con {len(p.tareas)} historia(s) como tareas. Completa sus datos para planearlo.")
    return ir(f"/proyectos/{p.id}#datos")


# ---------------------------------------------------------------- vista para presentar (socio)

@router.get("/roadmap/presentar")
def presentar(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_lider)):
    listo = rv.ultimo_lienzo(db, listo=True)
    tarjetas = rv.ordenados(db, RoadmapTarjeta, RoadmapTarjeta.estado != "descartada", orden=(RoadmapTarjeta.orden, RoadmapTarjeta.id))
    carriles = [c for c in rv.CARRILES if any(t.carril == c for t in tarjetas)]
    puntos = rv.mapa_puntos(listo) if listo else []
    enc = Counter(e["encaje"] for b in rv.CLIENTE for e in ((listo.bloques or {}).get(b, []) if listo else []))
    return render(request, "roadmap_presentar.html", u, "roadmap", listo=listo, tarjetas=tarjetas, carriles=carriles,
                  horizontes=ROADMAP_HORIZONTES, madurez=rv.madurez(db, listo), top=rv.top_oportunidades(listo, 8) if listo else [],
                  mapa_svg=graficas.mapa_oportunidades(puntos) if puntos else None, encaje=enc,
                  avances={t.id: rv.avance_tarjeta(t) for t in tarjetas if t.proyecto_id})
