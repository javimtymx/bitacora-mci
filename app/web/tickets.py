"""GuardIA Ticket: captura híbrida, triage, tablero de desarrollo y configuración."""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import (PROYECTO_ETAPAS, PendienteCliente, TICKET_CIERRES, TICKET_CIERRES_SIN_CAUSA, TICKET_ESTADOS, TICKET_IMPACTOS, TICKET_TIPOS, Ticket, TicketAnexo,
                      TicketComentario, TicketDiagnostico, TicketPrompt, TicketRegla, Usuario, utcnow)
from ..services import accesos, almacen, correo, ia
from ..services import subidas as subidas_srv
from ..services import cargas as cg
from ..services import tickets as tk
from .base import OptDate, OptInt, flash, ir, render, usuario_actual

router = APIRouter()
log = logging.getLogger("bitacora.web.tickets")


def _ticket(db: Session, tid: int, u: Usuario) -> Ticket:
    t = db.get(Ticket, tid)
    if not t or not tk.puede_ver(u, t):
        raise HTTPException(404, "Ticket no encontrado.")
    return t


def _exigir(u: Usuario, clave: str) -> None:
    if not accesos.puede(u, clave):
        raise HTTPException(403, "No tienes permiso para esta acción de tickets.")


def _avisar(bg: BackgroundTasks, evento: str, t: Ticket, u: Usuario | None, **x) -> None:
    """Correos del ticket en segundo plano (ver services/tickets_correo.py)."""
    from ..services import tickets_correo
    bg.add_task(tickets_correo.en_fondo, evento, t.id, u.id if u else None, **x)


async def _archivos(lista: list[UploadFile] | None) -> list[tuple[str, bytes]]:
    out = []
    for a in lista or []:
        if a and a.filename:
            out.append((a.filename, await a.read()))
    return out


# ---------------------------------------------------------------- usuario: mis tickets y alta

PESTANAS = {
    "pendientes": ("Pendientes", ("nuevo", "pendiente", "info")),
    "programados": ("Programados", ("planeado", "en_curso")),
    "revision": ("En revisión", ("revision",)),
    "vobo": ("V°B° cliente", ("vobo",)),
    "cerrados": ("Cerrados", ("cerrado",)),
    "todos": ("Todos", None),
}


@router.get("/tickets")
def lista(request: Request, tab: str = "pendientes", ver: str = "mios", q: str = "", db: Session = Depends(get_db),
          u: Usuario = Depends(usuario_actual)):
    tab = {"cerrar": "revision"}.get(tab, tab)  # ligas viejas a «Por cerrar»
    tab = tab if tab in PESTANAS else "pendientes"
    ver = ver if ver in ("mios", "equipo", "empresa") else "mios"
    equipo = db.scalars(select(Usuario.id).where(Usuario.jefe_id == u.id)).all()
    base = select(Ticket)
    if ver == "mios":
        base = base.where(or_(Ticket.creado_por == u.id, Ticket.asignado_id == u.id))
    elif ver == "equipo":
        base = base.where(Ticket.creado_por.in_([u.id, *equipo]))
    q = q.strip()[:120]
    if q:
        base = base.where(tk.filtro_busqueda(q))
    conteo = {}
    for k, (_, estados) in PESTANAS.items():
        cq = base.with_only_columns(func.count(Ticket.id))
        if estados:
            cq = cq.where(Ticket.estado.in_(estados))
        conteo[k] = db.scalar(cq) or 0
    estados = PESTANAS[tab][1]
    lq = base.where(Ticket.estado.in_(estados)) if estados else base
    if tab == "programados":
        lq = lq.order_by(Ticket.fecha_entrega.is_(None), Ticket.fecha_entrega, Ticket.id)
    elif tab == "cerrados":
        lq = lq.order_by(Ticket.cerrado_en.desc(), Ticket.id.desc())
    else:
        lq = lq.order_by(Ticket.creado.desc())
    ts = db.scalars(lq.limit(400)).all()
    return render(request, "tickets.html", u, "tickets", ts=ts, ver=ver, tab=tab, q=q, pestanas=PESTANAS,
                  conteo=conteo, tiene_equipo=bool(equipo), staff=tk.es_staff(u), hoy=date.today(),
                  estados=TICKET_ESTADOS, tipos=tk.tipos(db, True), vence_en=tk.vence_en)


@router.get("/tickets/nuevo")
def nuevo(request: Request, pendiente: OptInt = None, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    pre = _prellenado_pendiente(db, u, pendiente) if pendiente else {}
    p = tk.prompt_vigente(db)
    cat = tk.catalogo(db)
    db.commit()
    tipos_act = tk.tipos(db)
    req = {t: tk.requeridos(p, t) for t in tipos_act}
    return render(request, "ticket_nuevo.html", u, "tickets", catalogo=cat, requeridos=req, campos_req=tk.CAMPOS_REQ,
                  tipos=tipos_act, impactos=tk.impactos(db), prompt_version=p.version,
                  ia_ok=ia.cliente().disponible, aceptar=",".join("." + e for e in tk.PERMITIDOS), pre=pre)


def _prellenado_pendiente(db: Session, u: Usuario, pid: int) -> dict:
    """Delegar a soporte un pendiente de cliente: el formulario de ticket llega con lo que ya se capturó."""
    from ..services import clientes as cl
    p = db.get(PendienteCliente, pid)
    if not p or not cl.puede_atender(u, p) or p.estado not in ("pendiente", "en_curso", "revision"):
        raise HTTPException(403, "Solo quien atiende el pendiente puede delegarlo a soporte.")
    if p.ticket and p.ticket.estado != "cerrado":
        raise HTTPException(400, f"Ya está delegado en {p.ticket.folio}.")
    partes = [f"{p.titulo}."]
    if p.detalle:
        partes.append(p.detalle)
    if p.cita:
        partes.append(f"Lo que dijo el cliente: «{p.cita}»")
    if p.agenda:
        partes.append(f"Salió de la sesión con el cliente del {p.agenda.fecha:%d/%m/%Y}.")
    return {"pendiente_id": p.id, "folio": p.folio, "descripcion": "\n".join(partes)[:4000], "producto": p.producto,
            "menu": p.menu, "cliente": (p.cliente_nombre or p.cliente_rfc) if cl.ve_cliente(u, p) else "",
            "referencia": p.folio, "tipo": "error" if p.tipo == "queja" else ""}


@router.post("/api/tickets/revisar")
async def api_revisar(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    """GuardIA revisa el formulario (y responde en el chat). Si no responde, la pantalla pasa a modo manual."""
    try:
        datos = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"ok": False, "mensaje": "Solicitud inválida."}, status_code=400)
    campos = datos.get("campos") or {}
    anexos = [str(x)[:200] for x in (datos.get("anexos") or [])][:20]
    historial = [h for h in (datos.get("historial") or []) if isinstance(h, dict)][-20:]
    mensaje = str(datos.get("mensaje") or "").strip()[:2000] or None
    try:
        r = tk.revisar(db, campos, anexos, historial, mensaje, solo_llenar=bool(datos.get("solo_llenar")),
                       omitidos=[str(x) for x in (datos.get("omitidos") or [])][:10])
    except ia.IANoDisponible as e:
        return JSONResponse({"ok": False, "sin_ia": True, "mensaje": str(e)})
    except Exception:  # noqa: BLE001 - cualquier falla de GuardIA lleva al modo manual, nunca bloquea
        log.exception("Revisión de ticket falló")
        return JSONResponse({"ok": False, "sin_ia": True, "mensaje": "GuardIA no respondió."})
    db.commit()  # el prompt inicial y el catálogo pudieron crearse
    return JSONResponse({"ok": True, **r})


@router.post("/api/tickets/nuevo")
async def api_nuevo(request: Request, bg: BackgroundTasks, descripcion: str = Form(""), producto: str = Form(""),
                    menu: str = Form(""), pantalla: str = Form(""), tipo: str = Form(""), impacto: str = Form(""),
                    titulo: str = Form(""), pasos: str = Form(""), esperado: str = Form(""), obtenido: str = Form(""),
                    referencia: str = Form(""), cliente: str = Form(""), validacion: str = Form("sin_ia"),
                    faltantes: str = Form("[]"), conversacion: str = Form("[]"), prompt_version: OptInt = Form(None),
                    archivos: list[UploadFile] | None = File(None), subidas: list[str] = Form([]), cc: str = Form(""),
                    pendiente_id: OptInt = Form(None), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    if pendiente_id:
        _prellenado_pendiente(db, u, pendiente_id)  # valida permiso y que no esté ya delegado
    campos = dict(descripcion=descripcion, producto=producto, menu=menu, pantalla=pantalla, tipo=tipo, impacto=impacto,
                  titulo=titulo, pasos=pasos, esperado=esperado, obtenido=obtenido, referencia=referencia, cliente=cliente)
    try:
        falt = [str(x) for x in json.loads(faltantes or "[]")][:10]
        conv = [h for h in json.loads(conversacion or "[]") if isinstance(h, dict)][-30:]
    except (json.JSONDecodeError, TypeError):
        falt, conv = [], []
    try:
        campos["producto"] = tk.producto_valido(db, producto) if producto.strip() else ""
        subidos = [subidas_srv.recibir(x, u.id, "ticket") for x in subidas]
        t = tk.crear(db, u, campos, await _archivos(archivos), validacion=validacion, faltantes=falt,
                     conversacion=[{"de": str(h.get("de"))[:2], "t": str(h.get("t", ""))[:2000]} for h in conv],
                     prompt_version=prompt_version, subidos=subidos, cc=tk.limpiar_cc(cc))
        if pendiente_id:
            from ..services import clientes as cl
            pc = db.get(PendienteCliente, pendiente_id)
            pc.ticket_id = t.id
            cl.evento(pc, u, f"Enviado a soporte como {t.folio}.", ticket=t.estado)
            tk.sincronizar_pendiente(db, t, u, p=pc)  # pasa a «Delegado a soporte» en el kanban desde ya
            db.add(TicketComentario(ticket_id=t.id, autor_id=u.id, tipo="sistema",
                                    texto=f"Viene del pendiente de cliente {pc.folio}: avanza junto con este ticket."))
        db.commit()
    except (tk.TicketInvalido, subidas_srv.SubidaInvalida) as e:
        db.rollback()
        return JSONResponse({"ok": False, "mensaje": str(e)}, status_code=400)
    bg.add_task(tk.triage_en_fondo, t.id)
    _avisar(bg, "nuevo", t, u)
    flash(request, f"Ticket {t.folio} levantado. Te avisaremos por correo cuando haya novedades.")
    return JSONResponse({"ok": True, "url": f"/clientes/pendientes/{pendiente_id}" if pendiente_id else f"/tickets/{t.id}",
                         "folio": t.folio})


@router.get("/tickets/{tid}")
def detalle(tid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    staff = tk.es_staff(u)
    sim = tk.similares(db, f"{t.titulo} {t.descripcion} {t.pantalla}", excluir_id=t.id) if staff else []
    return render(request, "ticket.html", u, "tickets", t=t, staff=staff, sim=sim,
                  triage=accesos.puede(u, "tickets-triage"), dev=accesos.puede(u, "tickets-tablero"),
                  estados=TICKET_ESTADOS, tipos=tk.tipos(db, True), impactos=tk.impactos(db, True), cierres=tk.cierres(db, True),
                  cierres_activos=tk.cierres(db), sin_causa=list(TICKET_CIERRES_SIN_CAUSA),
                  campos_req=tk.CAMPOS_REQ, asignables=tk.asignables(db) if staff else [], vence_en=tk.vence_en,
                  aceptar=",".join("." + e for e in tk.PERMITIDOS), ve_costos=tk.ve_costos(u),
                  edita_cc=tk.puede_editar_cc(u, t), hoy=date.today(), areas_u=tk.areas_usuario(db, True),
                  gente=tk.asignables(db) if accesos.puede(u, "tickets-tablero") else [],
                  puede_aceptar=t.estado in ("revision", "vobo") and tk.puede_aceptar(u, t), dias_revision=tk.dias_en_revision(t),
                  pendiente=db.scalar(select(PendienteCliente).where(PendienteCliente.ticket_id == t.id)),
                  pj_acceso=accesos.puede(u, "proyectos"), pj_lista=_proyectos_abiertos(db) if accesos.puede(u, "proyectos") else [], pj_etapas=PROYECTO_ETAPAS)


def _proyectos_abiertos(db: Session):
    from ..models import Proyecto
    return list(db.scalars(select(Proyecto).where(Proyecto.etapa != "cerrado", Proyecto.eliminado_en.is_(None)).order_by(Proyecto.nombre)))


@router.post("/tickets/{tid}/comentar")
async def comentar(tid: int, request: Request, bg: BackgroundTasks, texto: str = Form(""),
                   archivos: list[UploadFile] | None = File(None), subidas: list[str] = Form([]),
                   db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    era_info = t.estado == "info"
    lista_: list = []
    try:
        lista_ = await _archivos(archivos)
        for nombre, contenido in lista_:
            tk.guardar_anexo(db, t, nombre, contenido, u)
        for x in subidas:
            a = tk.registrar_subida(db, t, subidas_srv.recibir(x, u.id, "ticket"), u)
            lista_.append((a.nombre, b""))
        if texto.strip() or not lista_:
            tk.comentar(db, u, t, texto or "")
        elif era_info and u.id == t.creado_por:
            tk.comentar(db, u, t, "Adjunté " + ", ".join(n for n, _ in lista_) + ".")
        db.commit()
    except (tk.TicketInvalido, subidas_srv.SubidaInvalida) as e:
        db.rollback()
        flash(request, str(e), "error")
        return ir(f"/tickets/{tid}")
    texto_aviso = texto.strip() or ("Adjuntó: " + ", ".join(n for n, _ in lista_) if lista_ else "")
    if era_info and t.estado != "info":  # su respuesta regresa el ticket a atención: es cambio de estatus
        _avisar(bg, "respuesta", t, u, texto=texto_aviso)
    return ir(f"/tickets/{tid}#hilo")


@router.post("/tickets-img")
async def subir_imagen(imagen: UploadFile = File(...), ticket_id: OptInt = Form(None), db: Session = Depends(get_db),
                       u: Usuario = Depends(usuario_actual)):
    """Imagen pegada o arrastrada dentro del texto: se sube y regresa el código que se inserta en el texto."""
    t = _ticket(db, ticket_id, u) if ticket_id else None
    try:
        img = tk.guardar_imagen(db, u, await imagen.read(), t)
        db.commit()
    except tk.TicketInvalido as e:
        db.rollback()
        return JSONResponse({"ok": False, "mensaje": str(e)}, status_code=400)
    url = f"/tickets-img/{img.id}"
    return JSONResponse({"ok": True, "id": img.id, "url": url, "md": f"![imagen]({url})"})


@router.get("/tickets-img/{iid}")
def ver_imagen(iid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    from ..models import TicketImagen
    img = db.get(TicketImagen, iid)
    if not img or not tk.puede_ver_imagen(db, u, img):
        raise HTTPException(404, "Imagen no encontrada.")
    try:
        contenido = almacen.leer(img.ruta)
    except almacen.AlmacenError as e:
        raise HTTPException(404, str(e)) from e
    return Response(contenido, media_type=img.tipo, headers={
        "Content-Disposition": "inline", "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=86400", "Content-Security-Policy": "default-src 'none'"})


@router.get("/anexos-ticket/{aid}")
def descargar(aid: int, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    a = db.get(TicketAnexo, aid)
    if not a or not tk.puede_ver(u, a.ticket):
        raise HTTPException(404, "Archivo no encontrado.")
    if (a.bytes or 0) > 20 * 1024 * 1024 and (url := almacen.url_descarga(a.ruta, a.nombre, a.tipo)):
        return RedirectResponse(url, status_code=302)  # los grandes bajan directo de S3
    try:
        contenido = almacen.leer(a.ruta)
    except almacen.AlmacenError as e:
        raise HTTPException(404, str(e)) from e
    return Response(contenido, media_type=a.tipo or "application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(a.nombre)}",
                             "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------- desarrollo

@router.post("/tickets/{tid}/mover")
def mover(tid: int, request: Request, bg: BackgroundTasks, estado: str = Form(...), db: Session = Depends(get_db),
          u: Usuario = Depends(usuario_actual)):
    """Cambio de etapa (botones o arrastrar en el Kanban). Responde JSON cuando lo pide el Kanban."""
    _exigir(u, "tickets-tablero")
    t = _ticket(db, tid, u)
    quiere_json = "application/json" in (request.headers.get("accept") or "")
    try:
        antes = t.estado
        tk.mover(db, u, t, estado)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
        if t.estado != antes:
            _avisar(bg, "etapa", t, u)
    except tk.TicketInvalido as e:
        if quiere_json:
            return JSONResponse({"ok": False, "mensaje": str(e), "planear": "planéalo" in str(e),
                                 "resolver": "resolver" in str(e)}, status_code=400)
        flash(request, str(e), "error")
    if quiere_json:
        return JSONResponse({"ok": True, "estado": t.estado})
    destino = request.headers.get("referer") or f"/tickets/{tid}"
    return ir(destino if "/tickets" in destino else f"/tickets/{tid}")


@router.post("/tickets/{tid}/planear")
async def planear(tid: int, request: Request, bg: BackgroundTasks, horas: str = Form(""), fecha_entrega: OptDate = Form(None),
                  asignado_id: OptInt = Form(None), volver: str = Form(""), motivo: str = Form(""), despues: str = Form(""),
                  motivo_carga: str = Form(""), db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    form = await request.form()
    recorrer = {}
    for k, v in form.multi_items():  # afectados que el usuario confirmó recorrer (fecha_<id>=AAAA-MM-DD)
        if k.startswith("fecha_") and k[6:].isdigit():
            try:
                recorrer[int(k[6:])] = date.fromisoformat(str(v))
            except ValueError:
                pass
    t = _ticket(db, tid, u)
    asignado = db.get(Usuario, asignado_id) if asignado_id else None
    if asignado and asignado not in tk.asignables(db):
        raise HTTPException(400, "Esa persona no atiende tickets.")
    antes = t.estado
    try:
        tk.planear(db, u, t, horas=horas, fecha_entrega=fecha_entrega, asignado=asignado, motivo=motivo)
        if recorrer:
            cg.aplicar_fechas(db, u, {k: v for k, v in recorrer.items() if k != t.id}, motivo_carga or f"entró {t.folio}")
        if despues == "en_curso":  # se planeó desde el botón «En curso»
            tk.mover(db, u, t, despues)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
    except tk.TicketInvalido as e:
        db.rollback()
        flash(request, str(e), "error")
        return ir(f"/tickets/{tid}#planear")
    if t.estado != antes:  # correo solo si cambió de estatus (no por ajustar horas, fecha o ingeniero)
        _avisar(bg, "etapa", t, u)
    if despues == "revision":  # se planeó desde «En revisión»: ahora se captura la solución
        flash(request, f"{t.folio} planeado. Ahora captura cómo se resolvió para pasarlo a revisión.")
        return ir(f"/tickets/{tid}#cerrar")
    if despues == "en_curso":
        flash(request, f"{t.folio} planeado y movido a «{TICKET_ESTADOS[t.estado]}»: entrega {t.fecha_entrega:%d/%m/%Y}.")
    else:
        flash(request, f"{t.folio} {'planeado' if antes != t.estado else 'actualizado'}: entrega {t.fecha_entrega:%d/%m/%Y}.")
    return ir("/tickets-tablero" if volver == "tablero" else f"/tickets/{tid}")


@router.post("/tickets/{tid}/cc")
def editar_cc(tid: int, request: Request, cc: str = Form(""), db: Session = Depends(get_db),
              u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    if not tk.puede_editar_cc(u, t):
        raise HTTPException(403, "Solo quien levantó el ticket, su jefe o soporte cambian las copias.")
    try:
        t.cc = tk.limpiar_cc(cc)
        db.commit()
        flash(request, "Copias actualizadas.")
    except tk.TicketInvalido as e:
        flash(request, str(e), "error")
    return ir(f"/tickets/{tid}")


@router.post("/tickets/{tid}/pedir-info")
def pedir_info(tid: int, request: Request, bg: BackgroundTasks, pregunta: str = Form(""), regla: str = Form(""),
               db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    t = _ticket(db, tid, u)
    try:
        r = tk.pedir_info(db, u, t, pregunta, regla)
        db.commit()
    except tk.TicketInvalido as e:
        flash(request, str(e), "error")
        return ir(f"/tickets/{tid}")
    _avisar(bg, "pedir_info", t, u, pregunta=pregunta.strip())
    flash(request, "Se pidió la información al usuario." + (" Tu regla quedó para revisión en Configurar GuardIA Ticket." if r else ""))
    return ir(f"/tickets/{tid}")


@router.post("/tickets/{tid}/paquete")
def paquete(tid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    t = _ticket(db, tid, u)
    tk.generar_paquete(db, t)
    db.commit()
    return ir(f"/tickets/{tid}#paquete")


@router.post("/tickets/{tid}/resolver")
def resolver(tid: int, request: Request, bg: BackgroundTasks, tipo_cierre: str = Form(""), causa: str = Form(""),
             solucion: str = Form(""), modulos: str = Form(""), horas_reales: str = Form(""), db: Session = Depends(get_db),
             u: Usuario = Depends(usuario_actual)):
    """El ingeniero lo resolvió: captura la base de conocimiento y pasa a revisión de quien lo levantó."""
    _exigir(u, "tickets-tablero")
    t = _ticket(db, tid, u)
    try:
        tk.resolver(db, u, t, tipo_cierre=tipo_cierre, causa=causa, solucion=solucion, modulos=modulos,
                    horas_reales=horas_reales or None)
        if t.creado_por == u.id:  # si quien lo resolvió es quien lo levantó, no tiene caso revisarlo
            tk.aceptar(db, u, t)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
    except tk.TicketInvalido as e:
        flash(request, str(e), "error")
        return ir(f"/tickets/{tid}")
    _avisar(bg, "revision" if t.estado == "revision" else "cerrado", t, u)
    flash(request, f"{t.folio} resuelto." + (f" Ahora lo revisa {t.autor.nombre}; se le avisó por correo." if t.estado == "revision" else ""))
    return ir(f"/tickets/{tid}")


def _resp_revision(request: Request, tid: int, ok: bool, mensaje: str):
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": ok, "mensaje": mensaje}, status_code=200 if ok else 400)
    flash(request, mensaje, "info" if ok else "error")
    return ir(f"/tickets/{tid}")


@router.post("/tickets/{tid}/aceptar")
def aceptar(tid: int, request: Request, bg: BackgroundTasks, comentario: str = Form(""), db: Session = Depends(get_db),
            u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    if not tk.puede_aceptar(u, t):
        return _resp_revision(request, tid, False, "Lo cierra quien levantó el ticket o quien tenga el permiso "
                                                   "«Revisa tickets de otros» en su perfil.")
    try:
        tk.aceptar(db, u, t, comentario)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
    except tk.TicketInvalido as e:
        db.rollback()
        return _resp_revision(request, tid, False, str(e))
    _avisar(bg, "aceptado", t, u, comentario=comentario.strip())
    return _resp_revision(request, tid, True, f"{t.folio} cerrado." + (" Gracias por revisarlo." if u.id == t.creado_por else ""))


@router.post("/tickets/{tid}/vobo")
def vobo(tid: int, request: Request, bg: BackgroundTasks, nota: str = Form(""), db: Session = Depends(get_db),
         u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)  # cualquiera que vea el ticket puede indicar que depende del cliente (queda quién y por qué)
    try:
        tk.pasar_vobo(db, u, t, nota)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
    except tk.TicketInvalido as e:
        db.rollback()
        return _resp_revision(request, tid, False, str(e))
    _avisar(bg, "vobo", t, u, nota=nota.strip())
    return _resp_revision(request, tid, True, f"{t.folio} en «V°B° cliente»: ya no cuenta como atraso de sistemas.")


@router.post("/tickets/{tid}/rechazar")
def rechazar(tid: int, request: Request, bg: BackgroundTasks, motivo: str = Form(""), db: Session = Depends(get_db),
             u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    if not tk.puede_aceptar(u, t):
        return _resp_revision(request, tid, False, "Lo regresa quien levantó el ticket o quien tenga el permiso "
                                                   "«Revisa tickets de otros» en su perfil.")
    try:
        tk.rechazar(db, u, t, motivo)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
    except tk.TicketInvalido as e:
        db.rollback()
        return _resp_revision(request, tid, False, str(e))
    _avisar(bg, "rechazado", t, u, motivo=motivo.strip())
    return _resp_revision(request, tid, True, f"{t.folio} regresó a «En curso» con el ingeniero.")


@router.post("/tickets-revision/recordar")
def recordar_revision(request: Request, bg: BackgroundTasks, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    from ..services import tickets_correo
    n_t = db.query(Ticket).filter(Ticket.estado == "revision").count()
    if not n_t:
        flash(request, "No hay tickets en revisión.", "error")
    else:
        bg.add_task(_recordar_en_fondo, u.id)
        flash(request, f"Se envía el recordatorio de {n_t} ticket(s) en revisión a quienes los levantaron y a sus jefes.")
    destino = request.headers.get("referer") or "/tickets-tablero"
    return ir(destino if "/tickets" in destino else "/tickets-tablero")


@router.post("/tickets-info/recordar")
def recordar_info(request: Request, bg: BackgroundTasks, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    n_t = db.query(Ticket).filter(Ticket.estado == "info").count()
    if not n_t:
        flash(request, "No hay tickets esperando información.", "error")
    else:
        bg.add_task(_recordar_info_en_fondo, u.id)
        flash(request, f"Se envía el recordatorio de {n_t} ticket(s) esperando información a quienes los levantaron y a sus jefes.")
    destino = request.headers.get("referer") or "/tickets-tablero"
    return ir(destino if "/tickets" in destino else "/tickets-tablero")


def _recordar_info_en_fondo(uid: int) -> None:
    from ..db import SessionLocal
    from ..services import tickets_correo
    with SessionLocal() as db:
        tickets_correo.recordar_info(db, db.get(Usuario, uid))


def _recordar_en_fondo(uid: int) -> None:
    from ..db import SessionLocal
    from ..services import tickets_correo
    with SessionLocal() as db:
        tickets_correo.recordar_revision(db, db.get(Usuario, uid))


@router.post("/tickets/{tid}/cerrar")
def cerrar(tid: int, request: Request, bg: BackgroundTasks, tipo_cierre: str = Form(""), causa: str = Form(""),
           solucion: str = Form(""), modulos: str = Form(""), horas_reales: str = Form(""), db: Session = Depends(get_db),
           u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    t = _ticket(db, tid, u)
    if not (u.es_direccion or t.creado_por == u.id):
        raise HTTPException(403, "El cierre lo da quien levantó el ticket al revisarlo; resuélvelo para pasarlo a revisión.")
    try:
        tk.cerrar(db, u, t, tipo_cierre=tipo_cierre, causa=causa, solucion=solucion, modulos=modulos,
                  horas_reales=horas_reales or None)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
    except tk.TicketInvalido as e:
        flash(request, str(e), "error")
        return ir(f"/tickets/{tid}")
    _avisar(bg, "cerrado", t, u)
    flash(request, f"{t.folio} cerrado. La solución queda disponible para tickets parecidos.")
    return ir(f"/tickets/{tid}")


@router.post("/tickets/{tid}/reabrir")
def reabrir(tid: int, request: Request, bg: BackgroundTasks, motivo: str = Form(""), db: Session = Depends(get_db),
            u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    if not (u.id == t.creado_por or accesos.puede(u, "tickets-tablero")):
        raise HTTPException(403, "No puedes reabrir este ticket.")
    try:
        tk.reabrir(db, u, t, motivo)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
        _avisar(bg, "reabierto", t, u, motivo=motivo.strip())
    except tk.TicketInvalido as e:
        flash(request, str(e), "error")
    return ir(f"/tickets/{tid}")


@router.get("/tickets-tablero")
def tablero(request: Request, persona: OptInt = None, buscar: str = "", cerrados: bool = False, vista: str = "kanban",
            db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    if vista in ("gantt", "cargas"):
        return _vista_planeacion(request, vista, persona, db, u)
    buscar = buscar.strip()
    if buscar:  # por folio (ONE-12 o 12) o palabras; por omisión solo en tickets activos
        q = select(Ticket).where(tk.filtro_busqueda(buscar))
        if not cerrados:
            q = q.where(Ticket.estado != "cerrado")
    else:
        q = select(Ticket).where(or_(Ticket.estado.in_(tk.ABIERTOS_TABLERO),
                                     Ticket.cerrado_en >= utcnow() - timedelta(days=7)))
    if persona:
        q = q.where(Ticket.asignado_id == persona)
    orden = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}
    ts = sorted(db.scalars(q).all(), key=lambda t: (orden.get(t.prioridad or "", 4), t.sla_vence or t.creado))
    columnas = [(e, TICKET_ESTADOS[e], [t for t in ts if t.estado == e])
                for e in (("nuevo",) if buscar and any(t.estado == "nuevo" for t in ts) else ())
                + ("pendiente", "planeado", "en_curso", "revision", "vobo", "info", "cerrado")]
    n_nuevos = len(db.scalars(select(Ticket.id).where(Ticket.estado == "nuevo")).all())
    return render(request, "tickets_tablero.html", u, "tickets-tablero", columnas=columnas, persona=persona,
                  gente=tk.asignables(db), vence_en=tk.vence_en, n_nuevos=n_nuevos, hoy=date.today(), tipos=tk.tipos(db, True),
                  buscar=buscar, cerrados=cerrados, dias_revision=tk.dias_en_revision,
                  puede_revisar=tk.puede_aceptar)


# ---------------------------------------------------------------- Gantt y cargas (planeación de soporte)

def _vista_planeacion(request: Request, vista: str, persona, db: Session, u: Usuario):
    _exigir(u, "tickets-tablero")
    gente = tk.asignables(db)
    if vista == "gantt":
        sel = [g for g in gente if g.id == persona] if persona else gente
        return render(request, "tickets_gantt.html", u, "tickets-tablero", vista=vista, gente=gente, persona=persona,
                      g=cg.gantt(db, sel), hoy=date.today())
    ing = next((g for g in gente if g.id == persona), None)
    if ing is None:  # el más cargado primero
        cargados = sorted(((sum(float(t.horas_estimadas or 0) for t in cg.cola(db, g.id)), g) for g in gente),
                          key=lambda x: -x[0])
        ing = cargados[0][1] if cargados else None
    datos = cg.cargas(db, ing) if ing else None
    return render(request, "tickets_cargas.html", u, "tickets-tablero", vista=vista, gente=gente, persona=ing.id if ing else None,
                  c=datos, hoy=date.today(), resumen=[(g, cg.cargas(db, g, 10)) for g in gente])


@router.get("/api/tickets/{tid}/sugerencia")
def api_sugerencia(tid: int, horas: str = "", asignado_id: OptInt = None, db: Session = Depends(get_db),
                   u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    t = _ticket(db, tid, u)
    try:
        h = round(float(str(horas).replace(",", ".")), 2)
    except ValueError:
        h = 0
    if not 0 < h <= 2000:
        return JSONResponse({"ok": False, "mensaje": "Indica las horas para calcular la fecha."})
    gente = tk.asignables(db)
    opciones = cg.disponibilidad(db, t, h, gente)
    elegido = next((o for o in opciones if o["ingeniero"] == asignado_id), None)
    return JSONResponse({"ok": True, "elegido": elegido, "opciones": opciones[:6], "capacidad_default": cg.HORAS_DIA})


@router.post("/tickets-cargas/orden")
def cargas_orden(persona: int = Form(...), ids: str = Form(""), db: Session = Depends(get_db),
                 u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    ing = db.get(Usuario, persona)
    if not ing:
        raise HTTPException(404)
    lista = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    cg.fijar_orden(db, u, ing, lista)
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/tickets-cargas/inicio")
def cargas_inicio(request: Request, tid: int = Form(...), inicio: OptDate = Form(None), db: Session = Depends(get_db),
                  u: Usuario = Depends(usuario_actual)):
    _exigir(u, "tickets-tablero")
    t = _ticket(db, tid, u)
    try:
        cg.fijar_inicio(db, u, t, inicio)
        db.commit()
    except tk.TicketInvalido as e:
        db.rollback()
        flash(request, str(e), "error")
    return ir(f"/tickets-tablero?vista=cargas&persona={t.asignado_id or ''}")


@router.post("/tickets-cargas/fechas")
async def cargas_fechas(request: Request, persona: OptInt = Form(None), motivo: str = Form(""), db: Session = Depends(get_db),
                        u: Usuario = Depends(usuario_actual)):
    """Confirma las fechas de entrega propuestas por la carga (casillas fecha_<id>=AAAA-MM-DD marcadas)."""
    _exigir(u, "tickets-tablero")
    form = await request.form()
    cambios = {}
    for k, v in form.multi_items():
        if k.startswith("fecha_") and k[6:].isdigit():
            try:
                cambios[int(k[6:])] = date.fromisoformat(str(v))
            except ValueError:
                continue
    try:
        n = cg.aplicar_fechas(db, u, cambios, motivo)
        db.commit()
        flash(request, f"{n} fecha(s) de entrega actualizadas; quedó el motivo en cada ticket." if n else "No se cambió ninguna fecha.")
    except tk.TicketInvalido as e:
        db.rollback()
        flash(request, str(e), "error")
    return ir(f"/tickets-tablero?vista=cargas&persona={persona or ''}")


# ---------------------------------------------------------------- triage

@router.get("/tickets-triage")
def triage_lista(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    nuevos = db.scalars(select(Ticket).where(Ticket.estado == "nuevo").order_by(Ticket.creado)).all()
    recientes = db.scalars(select(Ticket).where(Ticket.triage_en.is_not(None)).order_by(Ticket.triage_en.desc()).limit(300)).all()
    gente = tk.asignables(db)
    hace = utcnow() - timedelta(minutes=3)
    esperando = {t.id for t in nuevos if not t.ia_triage and (t.creado >= hace or t.actualizado >= hace)}
    return render(request, "tickets_triage.html", u, "tickets-triage", nuevos=nuevos, recientes=recientes, gente=gente,
                  esperando=esperando,
                  nombres={g.id: g.nombre for g in gente}, tipos=tk.tipos(db, True), impactos=tk.impactos(db, True),
                  campos_req=tk.CAMPOS_REQ, estados=TICKET_ESTADOS)


@router.post("/tickets-triage/{tid}")
def triage_guardar(tid: int, request: Request, bg: BackgroundTasks, prioridad: str = Form(""),
                   asignado_id: OptInt = Form(None), nota: str = Form(""), db: Session = Depends(get_db),
                   u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    asignado = db.get(Usuario, asignado_id) if asignado_id else None
    if asignado and asignado not in tk.asignables(db):
        raise HTTPException(400, "Esa persona no atiende tickets.")
    try:
        tk.triage(db, u, t, prioridad, asignado, nota)
        tk.sincronizar_pendiente(db, t, u)
        db.commit()
    except tk.TicketInvalido as e:
        flash(request, str(e), "error")
        return ir("/tickets-triage")
    _avisar(bg, "triage", t, u)
    flash(request, f"{t.folio}: {t.prioridad}" + (f" para {asignado.nombre}" if asignado else "") + ".")
    return ir("/tickets-triage")


@router.post("/tickets-triage/{tid}/ia")
def triage_regenerar(tid: int, request: Request, bg: BackgroundTasks, db: Session = Depends(get_db),
                     u: Usuario = Depends(usuario_actual)):
    t = _ticket(db, tid, u)
    t.ia_triage, t.actualizado = {}, utcnow()
    db.commit()
    bg.add_task(tk.triage_en_fondo, t.id)
    return ir("/tickets-triage")


# ---------------------------------------------------------------- configuración

@router.get("/tickets-config")
def config(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    p = tk.prompt_vigente(db)
    tk.catalogo(db)
    tk.tipos(db), tk.impactos(db), tk.productos(db), tk.cierres(db)  # en una instalación nueva crea las opciones iniciales
    db.commit()
    versiones = db.scalars(select(TicketPrompt).order_by(TicketPrompt.version.desc()).limit(20)).all()
    reglas = db.scalars(select(TicketRegla).where(TicketRegla.estado == "pendiente").order_by(TicketRegla.creado)).all()
    return render(request, "tickets_config.html", u, "tickets-config", p=p, versiones=versiones, reglas=reglas,
                  tipos=tk.tipos(db), campos_req=tk.CAMPOS_REQ, catalogo_txt=tk.catalogo_texto(db),
                  op_tipo=tk.opciones(db, "tipo", True), op_impacto=tk.opciones(db, "impacto", True),
                  uso_tipo=tk.en_uso(db, "tipo"), uso_impacto=tk.en_uso(db, "impacto"),
                  op_producto=tk.opciones(db, "producto", True), uso_producto=tk.en_uso(db, "producto"),
                  op_cierre=tk.opciones(db, "cierre", True), uso_cierre=tk.en_uso(db, "cierre"),
                  metricas=tk.regresados_por_version(db))


@router.post("/tickets-config/prompt")
async def config_prompt(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    form = await request.form()
    req = {t: [c for c in tk.CAMPOS_REQ if form.get(f"req_{t}_{c}")] for t in tk.tipos(db)}
    try:
        p = tk.nueva_version(db, u, instrucciones=str(form.get("instrucciones") or ""),
                             reglas=str(form.get("reglas") or "").splitlines(), requeridos_=req,
                             motivo=str(form.get("motivo") or ""))
        db.commit()
        flash(request, f"Versión {p.version} activa: GuardIA ya revisa los tickets nuevos con estas instrucciones.")
    except tk.TicketInvalido as e:
        db.rollback()
        flash(request, str(e), "error")
    return ir("/tickets-config")


@router.post("/tickets-config/opciones/{catalogo}")
async def config_opciones(catalogo: str, request: Request, db: Session = Depends(get_db),
                          u: Usuario = Depends(usuario_actual)):
    form = await request.form()
    filas = []
    for i in range(60):
        if f"etiqueta_{i}" not in form:
            continue
        oid = str(form.get(f"id_{i}") or "")
        filas.append({"id": int(oid) if oid.isdigit() else None, "etiqueta": str(form.get(f"etiqueta_{i}") or ""),
                      "orden": str(form.get(f"orden_{i}") or "0").strip() or "0", "activo": bool(form.get(f"activo_{i}")),
                      "prioridad": str(form.get(f"prioridad_{i}") or ""), "menor": bool(form.get(f"menor_{i}"))})
    for f in filas:
        f["orden"] = int(f["orden"]) if str(f["orden"]).lstrip("-").isdigit() else 0
    try:
        n = tk.guardar_opciones(db, u, catalogo, filas)
        db.commit()
        nombre = {"tipo": "tipos", "impacto": "impactos", "producto": "productos",
                  "cierre": "«¿Cómo se resolvió?»"}.get(catalogo, catalogo)
        flash(request, f"Catálogo de {nombre} guardado ({n} opción(es)).")
    except tk.TicketInvalido as e:
        db.rollback()
        flash(request, str(e), "error")
    return ir("/tickets-config#" + ("productos" if catalogo == "producto" else "opciones"))


@router.post("/tickets-config/catalogo")
def config_catalogo(request: Request, catalogo: str = Form(""), db: Session = Depends(get_db),
                    u: Usuario = Depends(usuario_actual)):
    n = tk.guardar_catalogo(db, u, catalogo)
    db.commit()
    flash(request, f"Catálogo guardado: {n} líneas.")
    return ir("/tickets-config#catalogo")


@router.post("/tickets-config/reglas/{rid}")
def config_regla(rid: int, request: Request, accion: str = Form(...), texto: str = Form(""),
                 db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    r = db.get(TicketRegla, rid)
    if not r or r.estado != "pendiente":
        raise HTTPException(404, "Solicitud no encontrada.")
    if accion == "aprobar":
        p = tk.aprobar_regla(db, u, r, texto)
        flash(request, f"Regla agregada: versión {p.version} del prompt activa.")
    else:
        r.estado, r.resuelto_por, r.resuelto_en = "descartada", u.id, utcnow()
        flash(request, "Solicitud descartada.")
    db.commit()
    return ir("/tickets-config")


@router.post("/tickets-config/restaurar/{version}")
def config_restaurar(version: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    v = db.scalar(select(TicketPrompt).where(TicketPrompt.version == version))
    if not v:
        raise HTTPException(404, "Versión no encontrada.")
    p = tk.nueva_version(db, u, instrucciones=v.instrucciones, reglas=list(v.reglas or []),
                         requeridos_=v.requeridos or tk.REQUERIDOS_DEFAULT, motivo=f"Se restauró la versión {version}")
    db.commit()
    flash(request, f"Se restauró la versión {version} como versión {p.version}.")
    return ir("/tickets-config")


# ---------------------------------------------------------------- analítica y diagnóstico

@router.get("/tickets-analitica")
def analitica(request: Request, dias: int = 30, por: str = "area", db: Session = Depends(get_db),
              u: Usuario = Depends(usuario_actual)):
    from ..services import tickets_analitica as ta
    dias = dias if dias in (7, 30, 90, 180) else 30
    por = por if por in ta.DIMENSIONES else "area"
    m = ta.metricas(db, dias, por)
    diag = db.scalar(select(TicketDiagnostico).where(TicketDiagnostico.dimension == por)
                     .order_by(TicketDiagnostico.creado.desc()).limit(1))
    generando = bool(diag and diag.estado == "generando" and diag.creado >= utcnow() - timedelta(minutes=5))
    maximo = max([s["levantados"] for s in m["semanas"]] + [s["cerrados"] for s in m["semanas"]] + [1])
    return render(request, "tickets_analitica.html", u, "tickets-analitica", m=m, diag=diag, generando=generando,
                  dimensiones=ta.DIMENSIONES, maximo=maximo)


@router.post("/tickets-analitica/diagnostico")
def analitica_diagnostico(request: Request, bg: BackgroundTasks, por: str = Form("area"), dias: int = Form(30),
                          db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    from ..services import tickets_analitica as ta
    por = por if por in ta.DIMENSIONES else "area"
    dias = dias if dias in (7, 30, 90, 180) else 30
    d = TicketDiagnostico(dimension=por, dias=dias, generado_por=u.id)
    db.add(d)
    db.commit()
    bg.add_task(ta.generar_en_fondo, d.id)
    return ir(f"/tickets-analitica?dias={dias}&por={por}#diagnostico")
