"""Sesiones con cliente (evidencia + análisis IA) y módulo Voz del Cliente."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import CUADRANTES, AgendaCliente, Area, Compromiso, Idea, SesionCliente, Usuario, VentaClienteMes, utcnow
from ..services import ia, vozcliente
from ..services.util import auditar, hoy
from .base import flash, ir, puede_actuar, render, requiere_lider, usuario_actual, OptInt

router = APIRouter()
MAX_BYTES_S3 = 25 * 1024 * 1024  # transcripción subida directo a S3 (texto)
MAX_BYTES = 2 * 1024 * 1024


def _clientes(db: Session) -> list[tuple[str, str]]:
    rows = db.execute(select(VentaClienteMes.rfc, VentaClienteMes.nombre).distinct().order_by(VentaClienteMes.nombre)).all()
    vistos, out = set(), []
    for rfc, nombre in rows:
        if rfc not in vistos:
            vistos.add(rfc)
            out.append((rfc, nombre or rfc))
    return out


def _puede_ver(u: Usuario, s: SesionCliente) -> bool:
    return u.es_direccion or s.autor_id == u.id or (u.rol == "lider" and u.area_id == s.area_id)


def _puede_cargar(u: Usuario, c: Compromiso | None) -> None:
    """Cargar una sesión: como evidencia de un compromiso, quien puede actuar sobre él (responsable, autor, líder o
    Dirección) aunque no tenga el menú Voz del cliente; una sesión suelta, solo con ese menú."""
    from ..services import accesos
    if c is not None:
        if not puede_actuar(u, c):
            raise HTTPException(403, "Solo el responsable del compromiso, su líder o Dirección cargan su evidencia.")
    elif not accesos.puede(u, "voz"):
        raise HTTPException(403, "No tienes acceso a esta sección. Pídelo a Dirección.")


def etiqueta_cliente(u: Usuario, s: SesionCliente) -> str:
    """El nombre del cliente lo ve todo el equipo (igual que en la agenda de clientes); las personas y la
    transcripción siguen restringidas."""
    return s.cliente_nombre or s.cliente_rfc or ("Prospecto sin nombre" if s.tipo == "venta_nueva" else "Cliente sin nombre")


@router.get("/sesiones/nueva")
def nueva(request: Request, compromiso: int | None = None, db: Session = Depends(get_db),
          u: Usuario = Depends(usuario_actual)):
    c = db.get(Compromiso, compromiso) if compromiso else None
    _puede_cargar(u, c)
    tipo = "objeciones" if (c and c.area and c.area.clave == "ventas") else "retencion"
    if c and c.predictiva and "prospect" in c.predictiva.nombre.lower():
        tipo = "venta_nueva"
    return render(request, "sesion_nueva.html", u, "voz", c=c, tipo=tipo, tipos=vozcliente.TIPOS_CARGA, clientes=_clientes(db) if u.puede_confidencial else [],
                  areas=list(db.scalars(select(Area).where(Area.activo.is_(True)).order_by(Area.nombre))))


@router.post("/sesiones")
async def crear_sesion(request: Request, fondo: BackgroundTasks, tipo: str = Form(...), fecha: date = Form(...), participantes: str = Form(""),
                       cliente: str = Form(""), cliente_nombre: str = Form(""), compromiso_id: OptInt = Form(None),
                       area_id: OptInt = Form(None), consentimiento: bool = Form(False),
                       p_nombre: list[str] = Form([]), p_email: list[str] = Form([]), p_lado: list[str] = Form([]),
                       archivo: UploadFile | None = File(None), subidas: list[str] = Form([]),
                       db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    if tipo not in vozcliente.TIPOS_CARGA:
        raise HTTPException(400)
    c = db.get(Compromiso, compromiso_id) if compromiso_id else None
    _puede_cargar(u, c)
    origen_s3 = None
    if subidas:  # el navegador la subió directo a S3: se lee de ahí y luego se borra el original
        from ..services import almacen
        from ..services import subidas as subidas_srv
        try:
            info = subidas_srv.recibir(subidas[0], u.id, "transcripcion")
        except subidas_srv.SubidaInvalida as e:
            raise HTTPException(400, str(e)) from e
        if info["bytes"] > MAX_BYTES_S3:
            raise HTTPException(400, "La transcripción pasa de 25 MB de texto; divídela en partes.")
        raw, origen_s3 = almacen.leer(info["ruta"]), info["ruta"]
    elif archivo is not None and archivo.filename:
        raw = await archivo.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise HTTPException(400, "La transcripción pasa de 2 MB; con el almacén S3 activo se aceptan archivos más grandes.")
        if not (archivo.filename or "").lower().endswith((".txt", ".vtt", ".srt", ".md")):
            raise HTTPException(400, "Sube la transcripción como archivo de texto (.txt).")
    else:
        raise HTTPException(400, "Adjunta la transcripción.")
    texto = vozcliente.decodificar(raw).strip()
    if len(texto.split()) < 80:
        raise HTTPException(400, "La transcripción es demasiado corta para analizarla (menos de 80 palabras).")
    rfc, nombre = "", cliente_nombre.strip()[:255]
    if cliente and "|" in cliente:
        rfc, nombre = cliente.split("|", 1)
    s = SesionCliente(tipo=tipo, area_id=(c.area_id if c else (area_id or u.area_id)), compromiso_id=c.id if c else None,
                      cliente_rfc=rfc[:13], cliente_nombre=nombre[:255], fecha=fecha, participantes=participantes[:300],
                      consentimiento=consentimiento, autor_id=u.id, transcripcion="",
                      participantes_det=vozcliente.limpiar_participantes(
                          [{"nombre": n, "email": (p_email[i] if i < len(p_email) else ""),
                            "lado": (p_lado[i] if i < len(p_lado) else "cliente")} for i, n in enumerate(p_nombre)]))
    if not s.participantes and s.participantes_det:
        s.participantes = ", ".join(p["nombre"] for p in s.participantes_det)[:300]
    if not s.area_id:
        raise HTTPException(400, "Indica el área.")
    vozcliente.guardar_texto(s, texto)
    db.add(s)
    db.flush()
    if origen_s3:
        from ..services import almacen
        almacen.borrar(origen_s3)  # ya quedó guardada (cifrada) aparte
    auditar(db, "cargar", "sesion_cliente", s.id, u.id, compromiso=s.compromiso_id, palabras=s.palabras)
    db.commit()
    vozcliente.marcar_en_analisis(db, s)
    fondo.add_task(vozcliente.analizar_en_fondo, s.id)
    flash(request, "Transcripción guardada. GuardIA la está analizando; esta pantalla se actualiza sola.")
    return ir(f"/sesiones/{s.id}")


@router.post("/sesiones/{sid}/borrar")
def borrar_sesion(sid: int, request: Request, motivo: str = Form(""), confirmo: str = Form(""),
                  db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    s = db.get(SesionCliente, sid)
    if not s or not _puede_ver(u, s):
        raise HTTPException(404)
    if not vozcliente.puede_borrar(u, s):
        raise HTTPException(403, "Solo el administrador o quien cargó la sesión pueden borrarla.")
    agenda = db.scalar(select(AgendaCliente).where(AgendaCliente.sesion_id == s.id))
    if s.estado == "analizando" and not vozcliente.analisis_atorado(s):
        flash(request, "GuardIA está analizando esta sesión; espera a que termine para borrarla.", "error")
        return ir(f"/sesiones/{sid}")
    if not confirmo:
        flash(request, "Marca la confirmación para borrar la sesión.", "error")
        return ir(f"/sesiones/{sid}")
    try:
        vozcliente.borrar_sesion(db, u, s, motivo)
    except ValueError as e:
        flash(request, str(e), "error")
        return ir(f"/sesiones/{sid}")
    db.commit()
    if agenda:
        flash(request, f"Se borró la sesión SES-{s.id:04d}. La cita quedó sin transcripción para que cargues la correcta.")
        return ir(f"/clientes/agenda/{agenda.id}")
    flash(request, f"Se borró la sesión SES-{s.id:04d}. Ya puedes cargarla de nuevo.")
    return ir("/sesiones/nueva" + (f"?compromiso={s.compromiso_id}" if s.compromiso_id else ""))


@router.get("/sesiones/{sid}")
def ver_sesion(sid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    s = db.get(SesionCliente, sid)
    if not s or not _puede_ver(u, s) or (s.estado == "borrada" and u.rol != "admin"):
        raise HTTPException(404)
    return render(request, "sesion.html", u, "voz", s=s, cliente=etiqueta_cliente(u, s), cuadrantes=CUADRANTES,
                  tipos=vozcliente.TIPOS_SESION, atorado=vozcliente.analisis_atorado(s), ve_personas=(u.puede_confidencial or u.es_direccion or s.autor_id == u.id),
                  puede_cerrar=bool(s.compromiso and puede_actuar(u, s.compromiso) and s.compromiso.estado == "abierto"),
                  agenda=db.scalar(select(AgendaCliente).where(AgendaCliente.sesion_id == s.id)) if s.tipo == "agenda" else None,
                  puede_borrar=vozcliente.puede_borrar(u, s) and s.estado != "borrada")


@router.post("/sesiones/{sid}/participantes")
def editar_participantes(sid: int, request: Request, p_nombre: list[str] = Form([]), p_email: list[str] = Form([]),
                         p_lado: list[str] = Form([]), p_rol: list[str] = Form([]), db: Session = Depends(get_db),
                         u: Usuario = Depends(usuario_actual)):
    s = db.get(SesionCliente, sid)
    if not s or not _puede_ver(u, s) or not (u.puede_confidencial or u.es_direccion or s.autor_id == u.id):
        raise HTTPException(403)
    prev = {p["nombre"].lower(): p.get("origen", "captura") for p in (s.participantes_det or [])}
    s.participantes_det = vozcliente.limpiar_participantes(
        [{"nombre": n, "email": p_email[i] if i < len(p_email) else "", "lado": p_lado[i] if i < len(p_lado) else "cliente",
          "rol": p_rol[i] if i < len(p_rol) else "", "origen": prev.get(n.strip().lower(), "captura")}
         for i, n in enumerate(p_nombre) if n.strip()])
    s.participantes = ", ".join(p["nombre"] for p in s.participantes_det)[:300]
    auditar(db, "editar_participantes", "sesion_cliente", s.id, u.id, n=len(s.participantes_det))
    db.commit()
    flash(request, "Participantes actualizados.")
    return ir(f"/sesiones/{s.id}")


@router.get("/sesiones/{sid}/transcripcion")
def ver_transcripcion(sid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    s = db.get(SesionCliente, sid)
    if not s or not (u.es_direccion or s.autor_id == u.id):
        raise HTTPException(403, "La transcripción completa solo la ven Dirección y quien la cargó.")
    auditar(db, "ver_transcripcion", "sesion_cliente", s.id, u.id)
    db.commit()
    return render(request, "transcripcion.html", u, "voz", s=s, texto=vozcliente.leer_texto(s), cliente=etiqueta_cliente(u, s))


@router.post("/sesiones/{sid}/analizar")
def reanalizar(sid: int, request: Request, fondo: BackgroundTasks, db: Session = Depends(get_db),
               u: Usuario = Depends(usuario_actual)):
    s = db.get(SesionCliente, sid)
    if not s or not _puede_ver(u, s) or s.estado == "borrada":
        raise HTTPException(404)
    if s.estado == "analizando" and not vozcliente.analisis_atorado(s):
        flash(request, "GuardIA ya está analizando esta sesión.")
        return ir(f"/sesiones/{sid}")
    if s.tipo == "agenda" and (a := db.scalar(select(AgendaCliente).where(AgendaCliente.sesion_id == s.id))):
        a.estado = "analizando"
    vozcliente.marcar_en_analisis(db, s)
    fondo.add_task(vozcliente.analizar_en_fondo, s.id)
    flash(request, "GuardIA está analizando de nuevo la sesión.")
    return ir(f"/sesiones/{sid}")


@router.post("/sesiones/{sid}/cumplido")
def cerrar_con_evidencia(sid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    s = db.get(SesionCliente, sid)
    if not s or not s.compromiso or not puede_actuar(u, s.compromiso):
        raise HTTPException(403)
    if not s.evidencia_verificada:
        flash(request, "La IA no confirmó que la sesión corresponda al compromiso, o falta el consentimiento del cliente.", "error")
        return ir(f"/sesiones/{sid}")
    c = s.compromiso
    c.estado, c.avance, c.cerrado = "cumplido", 100, utcnow()
    auditar(db, "cumplido_con_evidencia", "compromiso", c.id, u.id, sesion=s.id)
    db.commit()
    flash(request, "Compromiso cumplido con evidencia.")
    return ir(f"/compromisos/{c.id}")


@router.post("/hallazgos/{hid}/idea")
def hallazgo_a_idea(hid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    from ..models import Hallazgo
    h = db.get(Hallazgo, hid)
    if not h or not _puede_ver(u, h.sesion):
        raise HTTPException(404)
    if h.idea_id and db.get(Idea, h.idea_id):
        flash(request, "Este hallazgo ya se envió a Ideas.")
        return ir("/ideas?filtro=todas#idea-%d" % h.idea_id)
    innov = db.scalar(select(Area).where(Area.clave == "innovacion"))
    problema = f"Voz del cliente ({CUADRANTES.get(h.cuadrante, h.cuadrante)}): «{h.cita}»"
    if h.trabajo:
        problema = f"Trabajo del cliente: {h.trabajo}\n{problema}"
    i = Idea(autor_id=u.id, area_id=innov.id if innov else h.sesion.area_id, titulo=(h.oportunidad or h.tema)[:200],
             problema=problema, beneficio=(f"Atiende «{h.tema}»" if h.oportunidad else ""),
             origen="objecion_cliente" if h.sesion.tipo in ("objeciones", "venta_nueva") else "queja",
             sesion_id=h.sesion_id)
    db.add(i)
    db.flush()
    h.idea_id = i.id
    auditar(db, "hallazgo_a_idea", "hallazgo", h.id, u.id)
    db.commit()
    flash(request, "Oportunidad enviada a Ideas. Complétala y pásala por la evaluación de la IA.")
    return ir("/ideas?filtro=mias")


@router.get("/voz-cliente")
def voz_cliente(request: Request, tipo: str = "", semanas: int = 12, db: Session = Depends(get_db),
                u: Usuario = Depends(requiere_lider)):
    semanas = max(4, min(semanas, 52))
    r = vozcliente.resumen(db, semanas, tipo or None)
    evid: dict[int, list[int]] = {}
    for s in r["sesiones"]:
        if s.compromiso:
            d = evid.setdefault(s.compromiso.responsable_id, [0, 0])
            d[1] += 1
            d[0] += 1 if s.evidencia_verificada else 0
    nombres = {x.id: x for x in db.scalars(select(Usuario))}
    return render(request, "voz_cliente.html", u, "voz", r=r, tipo=tipo, semanas=semanas, evid=evid, nombres=nombres,
                  cuadrantes=CUADRANTES, etiqueta_cliente=etiqueta_cliente)
