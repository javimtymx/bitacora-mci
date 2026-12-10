"""Proyectos de software y GuardIA Projects: Kanban de proyectos, detalle, tareas y soporte, semana del equipo,
daily e informe. Toda validación de avance se hace aquí en el servidor (el tablero solo la refleja)."""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (ChecklistPunto, ChecklistRegistro, Daily, Entrega, PlanDiario, Proyecto, ProyectoAnexo, ProyectoEvento,
                      PROYECTO_ETAPAS, Sprint, Tarea, TAREA_ESTADOS, Ticket, TICKET_ESTADOS, Usuario, utcnow)
from ..services import accesos, almacen, guardia_projects as gp, proyectos as pj
from ..services.util import auditar, hoy
from .base import flash, ir, render, usuario_actual

router = APIRouter()


def _quiere_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "")


def _fecha(v: str | None) -> date | None:
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


def _volver(request: Request, defecto: str) -> str:
    """Regresa a la página de donde vino (solo rutas del propio sitio)."""
    from urllib.parse import urlparse
    r = urlparse(request.headers.get("referer") or "")
    if r.path.startswith("/") and not r.path.startswith("//") and (not r.netloc or r.netloc == request.url.netloc):
        return r.path + (f"?{r.query}" if r.query else "")
    return defecto


def _proyecto(db: Session, pid: int) -> Proyecto:
    p = db.get(Proyecto, pid)
    if not p or p.eliminado_en:
        raise HTTPException(404)
    return p


def _acceso(u: Usuario) -> None:
    if not accesos.puede(u, "proyectos"):
        raise HTTPException(403, "No tienes acceso a Proyectos. Pídelo a Dirección.")


def _error(request: Request, e: Exception, destino: str):
    if _quiere_json(request):
        msg = str(e)
        return JSONResponse({"ok": False, "mensaje": msg, "faltan": msg.split(": ", 1)[1].split(" · ") if msg.startswith("Falta para avanzar") else []}, 400)
    flash(request, str(e), "error")
    return ir(destino)


async def _subir(db: Session, u: Usuario, p: Proyecto, archivo: UploadFile, tipo: str, entrega_id: int | None = None) -> ProyectoAnexo:
    from ..services import tickets as tk
    contenido = await archivo.read()
    try:
        mime = tk.validar_anexo(archivo.filename or "archivo", contenido)
        ruta = almacen.guardar(f"proyectos/{p.id}", tk._seguro(archivo.filename or "archivo"), contenido, mime)
    except (tk.TicketInvalido, almacen.AlmacenError) as e:
        raise pj.ProyectoInvalido(str(e)) from e
    a = ProyectoAnexo(proyecto_id=p.id, entrega_id=entrega_id, tipo=tipo, nombre=tk._seguro(archivo.filename or "archivo"),
                      ruta=ruta, mime=mime, bytes=len(contenido), subido_por=u.id)
    db.add(a)
    db.flush()
    pj._evento(db, p, "anexo", u, motivo=f"{tipo}: {a.nombre}", detalle={"anexo": a.id})
    return a


# ---------------------------------------------------------------- Kanban de proyectos

@router.get("/proyectos")
def kanban(request: Request, responsable: str = "", q: str = "", cerrados: bool = False, db: Session = Depends(get_db),
           u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    proys = list(db.scalars(select(Proyecto).where(Proyecto.eliminado_en.is_(None)).order_by(Proyecto.fecha_objetivo.is_(None), Proyecto.fecha_objetivo, Proyecto.id)))
    if responsable.isdigit():
        proys = [p for p in proys if p.responsable_id == int(responsable)]
    if q.strip():
        qq = q.strip().lower()
        proys = [p for p in proys if qq in f"pr-{p.id} {p.nombre} {p.objetivo}".lower()]
    hace30 = utcnow() - timedelta(days=30)
    proys = [p for p in proys if p.etapa != "cerrado" or cerrados or (p.cerrado_en and p.cerrado_en >= hace30)]
    cols = [(k, t, [pj.tarjeta(db, p) for p in proys if p.etapa == k]) for k, t in PROYECTO_ETAPAS.items()]
    gente = list(db.scalars(select(Usuario).where(Usuario.activo.is_(True)).order_by(Usuario.nombre)))
    return render(request, "proyectos.html", u, "proyectos", columnas=cols, gente=gente, f={"responsable": responsable, "q": q, "cerrados": cerrados},
                  puede=pj.puede_editar(u))


@router.post("/proyectos")
def crear(request: Request, nombre: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    if not pj.puede_editar(u):
        raise HTTPException(403)
    try:
        p = pj.crear(db, u, nombre)
    except pj.ProyectoInvalido as e:
        return _error(request, e, "/proyectos")
    db.commit()
    flash(request, "Proyecto creado en Backlog. Completa sus datos al avanzarlo.")
    return ir(f"/proyectos/{p.id}")


@router.post("/proyectos/{pid}/avanzar")
def avanzar(pid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    try:
        etapa = pj.avanzar(db, u, p)
    except pj.ProyectoInvalido as e:
        db.rollback()
        return _error(request, e, f"/proyectos/{pid}#etapa")
    db.commit()
    msg = f"«{p.nombre}» pasó a {PROYECTO_ETAPAS[etapa]}."
    if _quiere_json(request):
        return JSONResponse({"ok": True, "etapa": etapa, "mensaje": msg})
    flash(request, msg)
    return ir(f"/proyectos/{pid}#etapa")


@router.get("/proyectos/{pid}/faltantes")
def faltantes(pid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    return JSONResponse({"transicion": pj.transicion_siguiente(p), "faltan": pj.faltantes(db, p)})


@router.post("/proyectos/{pid}/regresar")
def regresar(pid: int, request: Request, a: str = Form(...), motivo: str = Form(""), db: Session = Depends(get_db),
             u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    try:
        pj.regresar(db, u, p, a, motivo)
    except pj.ProyectoInvalido as e:
        return _error(request, e, f"/proyectos/{pid}#etapa")
    db.commit()
    flash(request, f"Regresó a {PROYECTO_ETAPAS[a]}. Motivo registrado en el historial.")
    return ir(f"/proyectos/{pid}#etapa")


# ---------------------------------------------------------------- detalle

@router.get("/proyectos/{pid}")
def detalle(pid: int, request: Request, sprint: str = "", db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    tr = pj.transicion_siguiente(p)
    e = pj.entrega_actual(p)
    regs = pj.registros(db, p)
    puntos = pj.plantilla(db)
    por_tr = {}
    for pt in puntos:
        ent = e if pt.transicion in pj.POR_ENTREGA else None
        r = next((x for x in regs if x.punto_id == pt.id and x.entrega_id == (ent.id if ent else None)), None)
        por_tr.setdefault(pt.transicion, []).append({"pt": pt, "r": r})
    anexos = list(db.scalars(select(ProyectoAnexo).where(ProyectoAnexo.proyecto_id == p.id).order_by(ProyectoAnexo.id.desc())))
    tickets = list(db.scalars(select(Ticket).where(Ticket.proyecto_id == p.id).order_by(Ticket.id)))
    eventos = list(db.scalars(select(ProyectoEvento).where(ProyectoEvento.proyecto_id == p.id).order_by(ProyectoEvento.en.desc())))
    sp = int(sprint) if sprint.isdigit() else None
    tareas = [t for t in p.tareas if sp is None or t.sprint_id == sp]
    cols = [(k, t, [x for x in tareas if x.estado == k]) for k, t in TAREA_ESTADOS.items()]
    gente = list(db.scalars(select(Usuario).where(Usuario.activo.is_(True)).order_by(Usuario.nombre)))
    abiertos = [t for t in db.scalars(select(Ticket).where(Ticket.proyecto_id.is_(None), Ticket.estado != "cerrado").order_by(Ticket.id.desc()).limit(200))]
    return render(request, "proyecto.html", u, "proyectos", p=p, tr=tr, entrega=e, faltan=pj.faltantes(db, p) if tr else [],
                  checklist=por_tr, transiciones=pj.TRANSICIONES, anexos=anexos, anexos_por_id={a.id: a for a in anexos},
                  tickets=tickets, eventos=eventos, columnas=cols, sprint_sel=sp, gente=gente, ingenieros=pj.ingenieros(db),
                  etapas=PROYECTO_ETAPAS, avance=pj.avance(p), salud=pj.salud(p), sprint_act=pj.sprint_activo(p),
                  puede=pj.puede_editar(u, p), tickets_abiertos=abiertos, estados_ticket=TICKET_ESTADOS,
                  columna_ticket=pj.COLUMNA_TICKET, tareas_de_entrega=pj.tareas_de_entrega, orden=pj.ORDEN,
                  tarea_sel=request.query_params.get("tarea"), hoy_=hoy())


@router.post("/proyectos/{pid}/datos")
def datos(pid: int, request: Request, nombre: str = Form(...), objetivo: str = Form(""), area: str = Form(""),
          alcance: str = Form(""), criterios: str = Form(""), responsable_id: str = Form(""), fecha_inicio: str = Form(""),
          fecha_objetivo: str = Form(""), motivo_fecha: str = Form(""), firmantes: str = Form(""),
          db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    if not pj.puede_editar(u, p):
        raise HTTPException(403)
    try:
        pj.cambiar_fechas(db, u, p, _fecha(fecha_inicio), _fecha(fecha_objetivo), motivo_fecha)
    except pj.ProyectoInvalido as e:
        return _error(request, e, f"/proyectos/{pid}#datos")
    if nombre.strip():
        try:
            pj.renombrar(db, u, p, nombre)
        except pj.ProyectoInvalido as e:
            return _error(request, e, f"/proyectos/{pid}#datos")
    p.objetivo, p.area_solicitante, p.alcance, p.criterios = objetivo.strip(), area.strip()[:80], alcance.strip(), criterios.strip()
    p.responsable_id = int(responsable_id) if responsable_id.isdigit() else None
    fs = []
    for linea in firmantes.splitlines():
        if linea.strip():
            n, _, r = linea.partition("-")
            fs.append({"nombre": n.strip()[:120], "rol": r.strip()[:80]})
    p.firmantes, p.actualizado = fs, utcnow()
    db.commit()
    flash(request, "Datos del proyecto guardados.")
    return ir(f"/proyectos/{pid}#datos")


@router.post("/proyectos/{pid}/nombre")
def renombrar(pid: int, request: Request, nombre: str = Form(...), motivo: str = Form(""),
              db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    try:
        cambio = pj.renombrar(db, u, p, nombre, motivo)
    except pj.ProyectoInvalido as e:
        return _error(request, e, f"/proyectos/{pid}")
    db.commit()
    flash(request, "Título actualizado; el anterior queda en el historial." if cambio else "El título no cambió.")
    return ir(f"/proyectos/{pid}")


@router.post("/proyectos/{pid}/eliminar")
def eliminar_proyecto(pid: int, request: Request, motivo: str = Form(""), confirmacion: str = Form(""),
                      db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    try:
        pj.eliminar_proyecto(db, u, p, motivo, confirmacion)
    except pj.ProyectoInvalido as e:
        return _error(request, e, f"/proyectos/{pid}")
    db.commit()
    flash(request, f"Se eliminó el proyecto PR-{pid}. El registro y su motivo quedan en la auditoría.")
    return ir("/proyectos")


@router.post("/proyectos-tarea/{tid}/eliminar")
def eliminar_tarea(tid: int, request: Request, motivo_eliminar: str = Form(""), db: Session = Depends(get_db),
                   u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    t = db.get(Tarea, tid)
    if not t or t.eliminado_en or t.proyecto.eliminado_en:
        raise HTTPException(404)
    pid = t.proyecto_id
    try:
        pj.eliminar_tarea(db, u, t, motivo_eliminar)
    except pj.ProyectoInvalido as e:
        return _error(request, e, f"/proyectos/{pid}#tareas")
    db.commit()
    flash(request, f"Se eliminó la tarea TA-{tid}; queda en el historial del proyecto.")
    return ir(f"/proyectos/{pid}#tareas")


@router.post("/proyectos/{pid}/anexos")
async def anexar(pid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    form = await request.form()
    try:
        for f in form.getlist("archivos"):
            if getattr(f, "filename", ""):
                await _subir(db, u, p, f, str(form.get("tipo") or "evidencia"),
                             int(form["entrega_id"]) if str(form.get("entrega_id") or "").isdigit() else None)
    except pj.ProyectoInvalido as e:
        return _error(request, e, f"/proyectos/{pid}#evidencias")
    db.commit()
    flash(request, "Evidencia anexada.")
    return ir(f"/proyectos/{pid}#evidencias")


@router.get("/proyectos/{pid}/anexos/{aid}")
def descargar(pid: int, aid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    a = db.get(ProyectoAnexo, aid)
    if not a or a.proyecto_id != pid:
        raise HTTPException(404)
    return Response(almacen.leer(a.ruta), media_type=a.mime or "application/octet-stream",
                    headers={"Content-Disposition": f'inline; filename="{a.nombre}"'})


@router.post("/proyectos/{pid}/checklist/{punto_id}")
async def marcar(pid: int, punto_id: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    pt = db.get(ChecklistPunto, punto_id)
    if not pt:
        raise HTTPException(404)
    form = await request.form()
    e = pj.entrega_actual(p)
    try:
        ids = [int(x) for x in form.getlist("anexo_ids") if str(x).isdigit()]
        archivo = form.get("archivo")
        if archivo is not None and getattr(archivo, "filename", ""):
            ids.append((await _subir(db, u, p, archivo, "evidencia", e.id if (e and pt.transicion in pj.POR_ENTREGA) else None)).id)
        pj.marcar_punto(db, u, p, pt, str(form.get("nota") or ""), str(form.get("vinculo") or ""), ids, e)
    except pj.ProyectoInvalido as e_:
        db.rollback()
        return _error(request, e_, f"/proyectos/{pid}#etapa")
    db.commit()
    return ir(f"/proyectos/{pid}#etapa")


@router.post("/proyectos/{pid}/checklist/registro/{rid}/reabrir")
def reabrir(pid: int, rid: int, request: Request, motivo: str = Form(""), db: Session = Depends(get_db),
            u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    r = db.get(ChecklistRegistro, rid)
    if not r or r.proyecto_id != pid:
        raise HTTPException(404)
    try:
        pj.desmarcar_punto(db, u, p, r, motivo)
    except pj.ProyectoInvalido as e:
        return _error(request, e, f"/proyectos/{pid}#etapa")
    db.commit()
    return ir(f"/proyectos/{pid}#etapa")


# ---------------------------------------------------------------- sprints y entregas

@router.post("/proyectos/{pid}/sprints")
def nuevo_sprint(pid: int, request: Request, nombre: str = Form(...), inicio: str = Form(...), fin: str = Form(...),
                 objetivo: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    i, f = _fecha(inicio), _fecha(fin)
    if not pj.puede_editar(u, p) or not i or not f or f < i:
        flash(request, "Revisa las fechas del sprint (el fin no puede ser antes del inicio).", "error")
        return ir(f"/proyectos/{pid}#sprints")
    s = Sprint(proyecto_id=p.id, nombre=nombre.strip()[:120] or f"Sprint {len(p.sprints) + 1}", inicio=i, fin=f,
               objetivo=objetivo.strip(), cierre={})
    db.add(s)
    db.flush()
    pj._evento(db, p, "sprint", u, a="creado", motivo=f"{s.nombre} ({i:%d/%m} – {f:%d/%m})")
    db.commit()
    return ir(f"/proyectos/{pid}#sprints")


@router.post("/proyectos/{pid}/sprints/{sid}/{accion}")
def sprint_accion(pid: int, sid: int, accion: str, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    s = db.get(Sprint, sid)
    if not s or s.proyecto_id != pid or not pj.puede_editar(u, p):
        raise HTTPException(404)
    if accion == "activar":
        for x in p.sprints:
            if x.estado == "activo":
                x.estado = "planeado"
        s.estado = "activo"
        pj._evento(db, p, "sprint", u, a="activo", motivo=s.nombre)
    elif accion == "cerrar":
        pj.cerrar_sprint(db, u, p, s)
    db.commit()
    return ir(f"/proyectos/{pid}#sprints")


@router.post("/proyectos/{pid}/entregas")
async def nueva_entrega(pid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    if not pj.puede_editar(u, p):
        raise HTTPException(403)
    form = await request.form()
    e = Entrega(proyecto_id=p.id, nombre=str(form.get("nombre") or f"Entrega {len(p.entregas) + 1}")[:120],
                version=str(form.get("version") or "")[:60], alcance=str(form.get("alcance") or ""),
                sprints=[int(x) for x in form.getlist("sprints") if str(x).isdigit()], comprometida=bool(form.get("comprometida")),
                fecha_prevista=_fecha(str(form.get("fecha_prevista") or "")), qa={}, vobo={}, vobo_historial=[], implementacion={})
    db.add(e)
    db.flush()
    pj._evento(db, p, "entrega", u, entrega=e, a="creada", motivo=e.nombre)
    db.commit()
    return ir(f"/proyectos/{pid}#entregas")


@router.post("/proyectos/{pid}/entregas/{eid}")
async def editar_entrega(pid: int, eid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    e = db.get(Entrega, eid)
    if not e or e.proyecto_id != pid:
        raise HTTPException(404)
    form = await request.form()
    try:
        pj.editar_entrega(db, u, p, e, {"nombre": form.get("nombre"), "version": form.get("version"), "alcance": form.get("alcance"),
                                        "comprometida": bool(form.get("comprometida")), "sprints": form.getlist("sprints"),
                                        "fecha_prevista": _fecha(str(form.get("fecha_prevista") or ""))})
    except pj.ProyectoInvalido as e_:
        return _error(request, e_, f"/proyectos/{pid}#entregas")
    db.commit()
    return ir(f"/proyectos/{pid}#entregas")


@router.post("/proyectos/{pid}/entregas/{eid}/qa")
def qa(pid: int, eid: int, request: Request, casos: str = Form(""), resultados: str = Form(""), defectos: str = Form(""),
       db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    e = db.get(Entrega, eid)
    if not e or e.proyecto_id != pid:
        raise HTTPException(404)
    try:
        pj.registrar_qa(db, u, p, e, casos, resultados, defectos)
    except pj.ProyectoInvalido as e_:
        return _error(request, e_, f"/proyectos/{pid}#etapa")
    db.commit()
    flash(request, "QA registrado.")
    return ir(f"/proyectos/{pid}#etapa")


@router.post("/proyectos/{pid}/entregas/{eid}/vobo")
async def vobo(pid: int, eid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    e = db.get(Entrega, eid)
    if not e or e.proyecto_id != pid:
        raise HTTPException(404)
    form = await request.form()
    try:
        if not (u.autoriza_vobo or u.rol == "admin"):
            raise pj.ProyectoInvalido("Solo una persona autorizada de Operaciones puede registrar el VoBo.")
        archivo = form.get("documento")
        if archivo is None or not getattr(archivo, "filename", ""):
            raise pj.ProyectoInvalido("Anexa el documento firmado del VoBo.")
        a = await _subir(db, u, p, archivo, "vobo", e.id)
        firmas = [str(x) for x in form.getlist("firmas")] + [x.strip() for x in str(form.get("otras_firmas") or "").split(",") if x.strip()]
        pj.registrar_vobo(db, u, p, e, a.id, firmas, str(form.get("nota") or ""))
    except pj.ProyectoInvalido as e_:
        db.rollback()
        return _error(request, e_, f"/proyectos/{pid}#etapa")
    db.commit()
    flash(request, "VoBo de Operaciones registrado con el documento firmado.")
    return ir(f"/proyectos/{pid}#etapa")


@router.post("/proyectos/{pid}/entregas/{eid}/implementacion")
def implementacion(pid: int, eid: int, request: Request, fecha_real: str = Form(""), version: str = Form(""),
                   validacion: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    e = db.get(Entrega, eid)
    if not e or e.proyecto_id != pid:
        raise HTTPException(404)
    try:
        pj.registrar_implementacion(db, u, p, e, _fecha(fecha_real), version, validacion)
    except pj.ProyectoInvalido as e_:
        return _error(request, e_, f"/proyectos/{pid}#etapa")
    db.commit()
    flash(request, "Implementación registrada.")
    return ir(f"/proyectos/{pid}#etapa")


# ---------------------------------------------------------------- tareas

@router.post("/proyectos/{pid}/tareas")
def nueva_tarea(pid: int, request: Request, titulo: str = Form(...), asignado_id: str = Form(""), sprint_id: str = Form(""),
                fecha_entrega: str = Form(""), horas: str = Form(""), estado: str = Form("backlog"),
                db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    if not pj.puede_editar(u, p) or len(titulo.strip()) < 3:
        flash(request, "Escribe el título de la tarea.", "error")
        return ir(f"/proyectos/{pid}#tareas")
    try:
        h = float(horas.replace(",", ".")) if horas.strip() else None
    except ValueError:
        h = None
    t = Tarea(proyecto_id=p.id, titulo=titulo.strip()[:250], asignado_id=int(asignado_id) if asignado_id.isdigit() else None,
              sprint_id=int(sprint_id) if sprint_id.isdigit() else None, fecha_entrega=_fecha(fecha_entrega), horas=h,
              estado=estado if estado in TAREA_ESTADOS else "backlog", creado_por=u.id, descripcion="", bloqueo="")
    db.add(t)
    db.commit()
    return ir(_volver(request, f"/proyectos/{pid}#tareas"))


@router.get("/proyectos/{pid}/tareas/plantilla")
def plantilla_tareas(pid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    from ..services import tareas_excel as tx
    return Response(tx.plantilla(db, p), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="plantilla_tareas_PR-{p.id}.xlsx"'})


@router.post("/proyectos/{pid}/tareas/excel")
async def cargar_tareas(pid: int, request: Request, archivo: UploadFile, db: Session = Depends(get_db),
                        u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    p = _proyecto(db, pid)
    if not pj.puede_editar(u, p):
        raise HTTPException(403)
    from ..services import tareas_excel as tx
    contenido = await archivo.read(5 * 1024 * 1024 + 1)
    if len(contenido) > 5 * 1024 * 1024:
        r = tx.Resultado(errores=[(0, "Archivo", "El archivo pesa más de 5 MB.")])
    else:
        r = tx.validar(db, p, contenido)
    if r.ok:
        n = tx.importar(db, u, p, r)
        db.commit()
        flash(request, f"Se cargaron {n} tarea(s) desde Excel.")
        return ir(f"/proyectos/{pid}#tareas")
    return render(request, "proyecto_carga_tareas.html", u, "proyectos", p=p, r=r, archivo=archivo.filename or "")


@router.post("/proyectos-tarea/{tid}")
def editar_tarea(tid: int, request: Request, titulo: str = Form(...), descripcion: str = Form(""), asignado_id: str = Form(""),
                 sprint_id: str = Form(""), entrega_id: str = Form(""), fecha_entrega: str = Form(""), horas: str = Form(""),
                 bloqueo: str = Form(""), estado: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    t = db.get(Tarea, tid)
    if not t or t.eliminado_en or t.proyecto.eliminado_en:
        raise HTTPException(404)
    if not pj.puede_editar(u, t.proyecto) and t.asignado_id != u.id:
        raise HTTPException(403)
    if t.fecha_entrega != _fecha(fecha_entrega) and t.fecha_entrega:
        pj._evento(db, t.proyecto, "fecha", u, de=str(t.fecha_entrega), a=fecha_entrega or "", motivo=f"TA-{t.id} {t.titulo}"[:200])
    t.titulo, t.descripcion = titulo.strip()[:250] or t.titulo, descripcion.strip()
    t.asignado_id = int(asignado_id) if asignado_id.isdigit() else None
    t.sprint_id = int(sprint_id) if sprint_id.isdigit() else None
    t.entrega_id = int(entrega_id) if entrega_id.isdigit() else None
    t.fecha_entrega = _fecha(fecha_entrega)
    try:
        t.horas = float(horas.replace(",", ".")) if horas.strip() else None
    except ValueError:
        pass
    if bloqueo.strip() != (t.bloqueo or ""):
        pj._evento(db, t.proyecto, "bloqueo", u, a="bloqueada" if bloqueo.strip() else "desbloqueada", motivo=f"TA-{t.id}: {bloqueo.strip()}"[:300])
    t.bloqueo = bloqueo.strip()
    if estado in TAREA_ESTADOS and estado != t.estado:
        pj.mover_tarea(db, u, t, estado)
    t.actualizado = utcnow()
    db.commit()
    return ir(f"/proyectos/{t.proyecto_id}#tareas")


@router.post("/proyectos-tarea/{tid}/mover")
def mover(tid: int, request: Request, estado: str = Form(...), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    t = db.get(Tarea, tid)
    if not t or t.eliminado_en or t.proyecto.eliminado_en:
        raise HTTPException(404)
    try:
        pj.mover_tarea(db, u, t, estado)
    except pj.ProyectoInvalido as e:
        return JSONResponse({"ok": False, "mensaje": str(e)}, 400)
    db.commit()
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------- tickets ↔ proyectos

@router.post("/tickets/{tid}/convertir-proyecto")
def convertir(tid: int, request: Request, bg: BackgroundTasks, db: Session = Depends(get_db),
              u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    if not pj.puede_editar(u):
        raise HTTPException(403)
    t = db.get(Ticket, tid)
    if not t:
        raise HTTPException(404)
    p, nuevo = pj.convertir_ticket(db, u, t, True)  # el trabajo pasa completo al proyecto
    cerrado = _cerrar_ticket_por_proyecto(db, u, t, p)
    db.commit()
    if cerrado:
        from ..services import tickets_correo
        bg.add_task(tickets_correo.en_fondo, "proyecto", t.id, u.id, proyecto_id=p.id, nuevo=nuevo)
    flash(request, (f"Se creó el proyecto PR-{p.id} desde ONE-{t.id}" + (" y el ticket quedó cerrado" if cerrado else "")
                    + ": completa sus datos (objetivo, alcance, responsable y fechas). Se avisó a quien lo levantó y al PM.")
          if nuevo else f"Este ticket ya era el origen del proyecto PR-{p.id}; no se duplicó.")
    return ir(f"/proyectos/{p.id}#datos" if nuevo else f"/proyectos/{p.id}")


def _cerrar_ticket_por_proyecto(db: Session, u: Usuario, t: Ticket, p: Proyecto) -> bool:
    from ..services import tickets as tk
    return tk.cerrar_por_proyecto(db, u, t, p)


@router.post("/tickets/{tid}/vincular-proyecto")
def vincular(tid: int, request: Request, bg: BackgroundTasks, proyecto_id: str = Form(""), cerrar: bool = Form(False),
             db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    t = db.get(Ticket, tid)
    if not t:
        raise HTTPException(404)
    p = db.get(Proyecto, int(proyecto_id)) if proyecto_id.isdigit() else None
    try:
        pj.vincular_ticket(db, u, t, p)
    except pj.ProyectoInvalido as e:
        return _error(request, e, request.headers.get("referer") or f"/tickets/{tid}")
    cerrado = bool(p and cerrar and _cerrar_ticket_por_proyecto(db, u, t, p))
    db.commit()
    if cerrado:
        from ..services import tickets_correo
        bg.add_task(tickets_correo.en_fondo, "proyecto", t.id, u.id, proyecto_id=p.id, nuevo=False)
        flash(request, f"El ticket pasó a PR-{p.id} y quedó cerrado; se avisó a quien lo levantó y al PM.")
    return ir(_volver(request, f"/tickets/{tid}"))


# ---------------------------------------------------------------- Kanban de tareas y soporte

@router.get("/proyectos-tareas")
def tareas(request: Request, proyecto: str = "", sprint: str = "", persona: str = "", soporte: bool = True,
           db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    ts = list(db.scalars(select(Tarea).where(Tarea.eliminado_en.is_(None), Tarea.proyecto_id.in_(pj.vivos())).order_by(Tarea.fecha_entrega.is_(None), Tarea.fecha_entrega, Tarea.id)))
    hace14 = utcnow() - timedelta(days=14)
    ts = [t for t in ts if t.estado != "hecho" or (t.hecho_en and t.hecho_en >= hace14)]
    if proyecto.isdigit():
        ts = [t for t in ts if t.proyecto_id == int(proyecto)]
    if sprint.isdigit():
        ts = [t for t in ts if t.sprint_id == int(sprint)]
    tks = [t for t in db.scalars(select(Ticket).where(Ticket.estado != "nuevo").order_by(Ticket.fecha_entrega.is_(None), Ticket.fecha_entrega, Ticket.id))
           if (t.estado != "cerrado" or (t.cerrado_en and t.cerrado_en >= hace14)) and not t.trabajo_migrado]
    if persona.isdigit():
        ts = [t for t in ts if t.asignado_id == int(persona)]
        tks = [t for t in tks if t.asignado_id == int(persona)]
    planes = {}
    for pl in db.scalars(select(PlanDiario).where(PlanDiario.estado == "pendiente", PlanDiario.fecha >= hoy())):
        planes.setdefault((pl.tipo, pl.item_id), pl)
    cols = list(TAREA_ESTADOS.items())
    proys = list(db.scalars(select(Proyecto).where(Proyecto.etapa != "cerrado", Proyecto.eliminado_en.is_(None)).order_by(Proyecto.nombre)))
    sprints = list(db.scalars(select(Sprint).where(Sprint.proyecto_id == int(proyecto)))) if proyecto.isdigit() else []
    return render(request, "proyectos_tareas.html", u, "proyectos-tareas", columnas=cols, tareas=ts, tickets=tks if soporte else [],
                  columna_ticket=pj.COLUMNA_TICKET, planes=planes, proyectos=proys, sprints=sprints, gente=pj.ingenieros(db),
                  f={"proyecto": proyecto, "sprint": sprint, "persona": persona, "soporte": soporte}, hoy=hoy(), hoy_=hoy(), global_=True,
                  estados_ticket=TICKET_ESTADOS)


# ---------------------------------------------------------------- semana del equipo y plan diario

@router.get("/proyectos-semana")
def semana(request: Request, dia: str = "", db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    d = _fecha(dia) or hoy()
    s = pj.semana(db, d)
    db.commit()  # guarda la evaluación de acuerdos vencidos
    return render(request, "proyectos_semana.html", u, "proyectos-semana", s=s, hoy=d, puede=pj.puede_editar(u))


@router.post("/proyectos-semana/planear")
def planear(request: Request, tipo: str = Form(...), item_id: int = Form(...), fecha: str = Form(""), avance: str = Form(""),
            ingeniero_id: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    if not pj.puede_editar(u):
        raise HTTPException(403)
    try:
        pj.planear(db, u, tipo, item_id, _fecha(fecha) or hoy(), int(ingeniero_id) if ingeniero_id.isdigit() else None, avance)
    except pj.ProyectoInvalido as e:
        return _error(request, e, "/proyectos-semana")
    db.commit()
    if _quiere_json(request):
        return JSONResponse({"ok": True})
    flash(request, "Planeado para " + ("hoy." if (_fecha(fecha) or hoy()) == hoy() else _fecha(fecha).strftime("%d/%m.")))
    return ir(_volver(request, "/proyectos-semana"))


@router.post("/proyectos-plan/{plid}/evaluar")
def evaluar(plid: int, request: Request, estado: str = Form(...), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    pl = db.get(PlanDiario, plid)
    if not pl or estado not in ("cumplido", "incumplido") or not pj.puede_editar(u):
        raise HTTPException(400)
    pl.estado, pl.evaluado_por, pl.evaluado_en = estado, u.id, utcnow()
    db.commit()
    return ir(_volver(request, "/proyectos-daily"))


# ---------------------------------------------------------------- daily (GuardIA Projects)

@router.get("/proyectos-daily")
def daily(request: Request, did: str = "", db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    dl = db.get(Daily, int(did)) if did.isdigit() else db.scalar(select(Daily).where(Daily.fecha == hoy()).order_by(Daily.id.desc()).limit(1))
    previas = list(db.scalars(select(Daily).order_by(Daily.id.desc()).limit(15)))
    gente = {g.id: g for g in pj.ingenieros(db)}
    return render(request, "proyectos_daily.html", u, "proyectos-daily", dl=dl, previas=previas, gente=gente, hoy=hoy(),
                  por_evaluar=gp.por_evaluar(db, hoy()), puede=pj.puede_editar(u))


@router.post("/proyectos-daily/preparar")
def preparar(request: Request, fondo: BackgroundTasks, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    if not pj.puede_editar(u):
        raise HTTPException(403)
    dl = Daily(fecha=hoy(), estado="generando", datos={}, diagnostico={}, generado_por=u.id)
    db.add(dl)
    db.commit()
    fondo.add_task(gp.en_fondo, dl.id)
    flash(request, "GuardIA Projects está preparando la daily (un minuto). La página se actualiza sola.")
    return ir(f"/proyectos-daily?did={dl.id}")


@router.post("/proyectos-daily/{did}/confirmar")
async def confirmar(did: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    dl = db.get(Daily, did)
    if not dl or not pj.puede_editar(u):
        raise HTTPException(404)
    form = await request.form()
    plan = []
    for k in form.getlist("filas"):
        if form.get(f"ok_{k}"):
            tipo, _, iid = str(form.get(f"item_{k}") or "").partition(":")
            if tipo in ("ticket", "tarea") and iid.isdigit():
                ing = str(form.get(f"ing_{k}") or "")
                plan.append({"tipo": tipo, "id": int(iid), "ingeniero_id": int(ing) if ing.isdigit() else None,
                             "avance_esperado": str(form.get(f"avance_{k}") or "")})
    ev = {int(k[5:]): str(v) for k, v in form.items() if k.startswith("eval_") and k[5:].isdigit()}
    n = gp.confirmar(db, u, dl, plan, ev)
    db.commit()
    flash(request, f"Daily confirmada: {n} acuerdo(s) para hoy con su responsable.")
    return ir(f"/proyectos-daily?did={did}")


# ---------------------------------------------------------------- informe

@router.get("/proyectos-informe")
def informe(request: Request, desde: str = "", hasta: str = "", db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _acceso(u)
    h = _fecha(hasta) or hoy()
    d = _fecha(desde) or (h - timedelta(days=13))
    inf = pj.informe(db, d, h)
    db.commit()
    return render(request, "proyectos_informe.html", u, "proyectos-informe", inf=inf, etapas=PROYECTO_ETAPAS)


# ---------------------------------------------------------------- configurar checklist

@router.get("/proyectos-config")
def config(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    puntos = pj.plantilla(db, todos=True)
    db.commit()
    return render(request, "proyectos_config.html", u, "proyectos-config", puntos=puntos, transiciones=pj.TRANSICIONES)


@router.post("/proyectos-config")
async def config_guardar(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    if not u.es_direccion:
        raise HTTPException(403)
    form = await request.form()
    for pt in pj.plantilla(db, todos=True):
        k = str(pt.id)
        if f"texto_{k}" in form:
            pt.texto = str(form.get(f"texto_{k}") or pt.texto).strip()[:300] or pt.texto
            pt.obligatorio, pt.evidencia, pt.activo = bool(form.get(f"ob_{k}")), bool(form.get(f"ev_{k}")), bool(form.get(f"ac_{k}"))
    nuevo = str(form.get("nuevo_texto") or "").strip()
    if nuevo and str(form.get("nuevo_transicion")) in pj.TRANSICIONES:
        db.add(ChecklistPunto(transicion=str(form.get("nuevo_transicion")), texto=nuevo[:300], obligatorio=bool(form.get("nuevo_ob")),
                              evidencia=bool(form.get("nuevo_ev")), orden=99))
    auditar(db, "checklist_proyectos", "proyecto_checklist", 0, u.id)
    db.commit()
    flash(request, "Checklist de proyectos guardado.")
    return ir("/proyectos-config")


# ---------------------------------------------------------------- foto de perfil

@router.post("/perfil/foto")
async def foto(request: Request, archivo: UploadFile, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    contenido = await archivo.read()
    mime = (archivo.content_type or "").lower()
    if mime not in ("image/png", "image/jpeg", "image/webp") or not contenido or len(contenido) > 4 * 1024 * 1024:
        flash(request, "Sube una imagen PNG, JPG o WEBP de hasta 4 MB.", "error")
        return ir("/perfil")
    try:
        u.foto = almacen.guardar(f"fotos/{u.id}", f"foto-{utcnow():%Y%m%d%H%M%S}.{mime.split('/')[1]}", contenido, mime)
    except almacen.AlmacenError as e:
        flash(request, str(e), "error")
        return ir("/perfil")
    db.commit()
    flash(request, "Foto actualizada.")
    return ir("/perfil")


@router.get("/usuarios/{uid}/foto")
def ver_foto(uid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    x = db.get(Usuario, uid)
    if not x or not x.foto:
        raise HTTPException(404)
    ext = x.foto.rsplit(".", 1)[-1].lower()
    return Response(almacen.leer(x.foto), media_type={"png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg"),
                    headers={"Cache-Control": "private, max-age=86400"})
