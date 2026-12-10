"""Administración: usuarios (alta y baja), parámetros con historial y catálogo estratégico versionado."""
from __future__ import annotations

import secrets
from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import (
    ROLES,
    Area,
    Compromiso,
    Estrategia,
    Mci,
    ParametroHistorial,
    Predictiva,
    Usuario,
    utcnow,
)
from ..services import catalogo, cfdi, correo, parametros, ventas_auto
from ..services.util import auditar
from ..config import get_settings
from ..services import accesos
from .base import flash, hash_password, ir, render, requiere_direccion, usuario_actual, OptInt, OptFloat, OptDate

router = APIRouter(prefix="/admin")


def _areas(db: Session) -> list[Area]:
    return list(db.scalars(select(Area).order_by(Area.nombre)))


def _areas_usuario(db: Session) -> list:
    from ..services import tickets as tk
    return tk.opciones(db, "area", todas=True)


def _area_valida(db: Session, clave: str) -> str | None:
    clave = (clave or "").strip()
    if not clave:
        return None
    if clave not in {o.clave for o in _areas_usuario(db)}:
        raise HTTPException(400, "Área de usuario inválida.")
    return clave


# ---------------------------------------------------------------- usuarios

@router.get("/usuarios")
def usuarios(request: Request, ver: str = "activos", db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    q = select(Usuario).where(Usuario.activo.is_(ver == "activos"))
    from ..models import PUESTOS
    return render(request, "admin_usuarios.html", u, "admin", puestos=PUESTOS, lista=list(db.scalars(q.order_by(Usuario.nombre))),
                  areas=_areas(db), roles=ROLES, ver=ver, menus=[m for m in accesos.MENUS if not m.padre], grupos={**dict((g, t) for g, t, _ in accesos.GRUPOS), "configurar": "Configurar"},
                  por_rol=accesos.por_rol, areas_u=_areas_usuario(db),
                  activos=list(db.scalars(select(Usuario).where(Usuario.activo.is_(True)).order_by(Usuario.nombre))))


@router.post("/usuarios")
def alta_usuario(request: Request, nombre: str = Form(...), email: str = Form(...), rol: str = Form("colaborador"),
                 area_id: OptInt = Form(None), puede_confidencial: bool = Form(False), area_ticket: str = Form(""),
                 enviar_invitacion: bool = Form(False), db: Session = Depends(get_db),
                 u: Usuario = Depends(requiere_direccion)):
    email = email.strip().lower()
    if rol not in ROLES:
        raise HTTPException(400)
    if rol == "admin" and u.rol != "admin":
        raise HTTPException(403, "Solo un administrador puede crear administradores.")
    existente = db.scalar(select(Usuario).where(Usuario.email == email))
    if existente and existente.activo:
        flash(request, "Ya existe un usuario activo con ese correo.", "error")
        return ir("/admin/usuarios")
    temporal = secrets.token_urlsafe(9)
    if existente:  # reactivación: conserva su histórico
        nu = existente
        nu.activo, nu.baja_en, nu.baja_motivo = True, None, None
        nu.nombre, nu.rol, nu.area_id, nu.puede_confidencial = nombre.strip(), rol, area_id or None, puede_confidencial
        nu.password_hash = hash_password(temporal)
    else:
        nu = Usuario(nombre=nombre.strip(), email=email, rol=rol, area_id=area_id or None,
                     puede_confidencial=puede_confidencial, password_hash=hash_password(temporal))
        db.add(nu)
    nu.area_ticket = _area_valida(db, area_ticket)
    db.flush()
    auditar(db, "alta", "usuario", nu.id, u.id, rol=rol, confidencial=puede_confidencial)
    db.commit()
    if enviar_invitacion:
        s = get_settings()
        correo.enviar([email], "Tu acceso a la Bitácora MCI",
                      f"Hola {nombre.split()[0]}:\n\nYa tienes acceso a la Bitácora MCI de OneCore.\n\n"
                      f"Usuario: {email}\nContraseña temporal: {temporal}\n\nCámbiala al entrar.", f"{s.base_url}/login")
        flash(request, f"Usuario creado y se envió la invitación a {email}.")
    else:
        flash(request, f"Usuario creado. Contraseña temporal: {temporal} (compártela por un canal seguro).")
    return ir("/admin/usuarios")


@router.post("/usuarios/{uid}")
def editar_usuario(uid: int, request: Request, nombre: str = Form(...), rol: str = Form(...),
                   area_id: OptInt = Form(None), puede_confidencial: bool = Form(False),
                   recibe_correos: bool = Form(False), menus: list[str] = Form([]), menus_form: str = Form(""),
                   en_indicador_personas: bool = Form(False), jefe_id: OptInt = Form(None),
                   costo_hora: str = Form("__sin_cambio__"), area_ticket: str = Form("__sin_cambio__"),
                   avisos_triage: bool = Form(False), puesto: str = Form("__sin_cambio__"), avisos_agenda: bool = Form(False),
                   revisa_tickets: bool = Form(False), horas_dia: str = Form(""), es_ingeniero: bool = Form(False),
                   autoriza_vobo: bool = Form(False), puede_borrar_proyectos: bool = Form(False), db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    x = db.get(Usuario, uid)
    if not x or rol not in ROLES:
        raise HTTPException(400)
    if (rol == "admin" or x.rol == "admin") and u.rol != "admin":
        raise HTTPException(403)
    cambios = {"rol": (x.rol, rol), "confidencial": (x.puede_confidencial, puede_confidencial)}
    x.nombre, x.rol, x.area_id = nombre.strip(), rol, area_id or None
    x.puede_confidencial, x.recibe_correos = puede_confidencial, recibe_correos
    if menus_form:  # el formulario completo de edición trae también jefe, costo y casilla del indicador
        if x.avisos_triage != avisos_triage:
            cambios["avisos_triage"] = (x.avisos_triage, avisos_triage)
        x.avisos_triage = avisos_triage
        if puesto != "__sin_cambio__":
            from ..models import PUESTOS
            nuevo_p = puesto if puesto in PUESTOS else None
            cambios["puesto"] = (x.puesto, nuevo_p)
            x.puesto = nuevo_p
        if bool(x.revisa_tickets) != revisa_tickets:
            cambios["revisa_tickets"] = (bool(x.revisa_tickets), revisa_tickets)
        x.revisa_tickets = revisa_tickets
        for campo, v in (("es_ingeniero", es_ingeniero), ("autoriza_vobo", autoriza_vobo),
                         ("puede_borrar_proyectos", puede_borrar_proyectos)):  # proyectos
            if bool(getattr(x, campo)) != v:
                cambios[campo] = (bool(getattr(x, campo)), v)
                setattr(x, campo, v)
        try:
            hd = round(float(horas_dia.replace(",", ".")), 1) if horas_dia.strip() else None
        except ValueError:
            hd = None
        if hd is not None and not 0 < hd <= 12:
            hd = None
        if (float(x.horas_dia) if x.horas_dia is not None else None) != hd:
            cambios["horas_dia"] = (float(x.horas_dia) if x.horas_dia is not None else None, hd)
        x.horas_dia = hd
        if avisos_agenda != x.recibe_agenda:
            cambios["avisos_agenda"] = (x.recibe_agenda, avisos_agenda)
            x.avisos_agenda = avisos_agenda
        if jefe_id:
            j, vistos = db.get(Usuario, jefe_id), {x.id}
            while j is not None:  # sin ciclos: nadie puede ser jefe de su propio jefe
                if j.id in vistos:
                    raise HTTPException(400, "Ese jefe crearía un ciclo en la jerarquía.")
                vistos.add(j.id)
                j = j.jefe
        cambios["jefe"] = (x.jefe_id, jefe_id or None)
        x.jefe_id = jefe_id or None
        if costo_hora != "__sin_cambio__":
            txt = costo_hora.strip().replace("$", "").replace(",", "")
            try:
                nuevo = round(float(txt), 2) if txt else None
            except ValueError:
                raise HTTPException(400, "El costo por hora debe ser un número.")
            if nuevo is not None and nuevo < 0:
                raise HTTPException(400, "El costo por hora no puede ser negativo.")
            cambios["costo_hora"] = (float(x.costo_hora) if x.costo_hora is not None else None, nuevo)
            x.costo_hora = nuevo
        if area_ticket != "__sin_cambio__":
            nueva = _area_valida(db, area_ticket)
            cambios["area_usuario"] = (x.area_ticket, nueva)
            x.area_ticket = nueva
        cambios["indicador_personas"] = (x.en_indicador_personas, en_indicador_personas)
        x.en_indicador_personas = en_indicador_personas
        bloq = sorted(m.clave for m in accesos.MENUS if not m.opt_in and accesos.por_rol(rol, m) and m.clave not in menus)
        extra = sorted(m.clave for m in accesos.MENUS if m.opt_in and m.clave in menus)
        cambios["menus_bloqueados"] = (sorted(x.menus_bloqueados or []), bloq)
        cambios["menus_otorgados"] = (sorted(x.menus_extra or []), extra)
        x.menus_bloqueados = bloq or None
        x.menus_extra = extra or None
    auditar(db, "editar", "usuario", x.id, u.id, **{k: list(v) for k, v in cambios.items() if v[0] != v[1]})
    db.commit()
    flash(request, "Usuario actualizado.")
    return ir("/admin/usuarios")


@router.get("/areas-usuario")
def areas_usuario(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    from sqlalchemy import func
    from ..models import Ticket
    ops = _areas_usuario(db)
    db.commit()
    personas = dict(db.execute(select(Usuario.area_ticket, func.count(Usuario.id)).where(Usuario.activo.is_(True))
                               .group_by(Usuario.area_ticket)).all())
    tickets = dict(db.execute(select(Ticket.area, func.count(Ticket.id)).group_by(Ticket.area)).all())
    sin_area = list(db.scalars(select(Usuario).where(Usuario.activo.is_(True), Usuario.area_ticket.is_(None))
                               .order_by(Usuario.nombre)))
    return render(request, "admin_areas_usuario.html", u, "admin", ops=ops, personas=personas, tickets=tickets,
                  sin_area=sin_area)


@router.post("/areas-usuario")
async def guardar_areas_usuario(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    from ..services import tickets as tk
    form = await request.form()
    filas = []
    for i in range(200):
        if f"etiqueta_{i}" not in form:
            continue
        oid = str(form.get(f"id_{i}") or "")
        orden = str(form.get(f"orden_{i}") or "0").strip()
        filas.append({"id": int(oid) if oid.isdigit() else None, "etiqueta": str(form.get(f"etiqueta_{i}") or ""),
                      "orden": int(orden) if orden.lstrip("-").isdigit() else 0, "activo": bool(form.get(f"activo_{i}"))})
    try:
        n = tk.guardar_opciones(db, u, "area", filas)
        db.commit()
        flash(request, f"Áreas de usuarios guardadas ({n}).")
    except tk.TicketInvalido as e:
        db.rollback()
        flash(request, str(e), "error")
    return ir("/admin/areas-usuario")


@router.post("/usuarios/{uid}/password")
def reset_password(uid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    x = db.get(Usuario, uid)
    if not x:
        raise HTTPException(404)
    temporal = secrets.token_urlsafe(9)
    x.password_hash = hash_password(temporal)
    auditar(db, "reset_password", "usuario", x.id, u.id)
    db.commit()
    flash(request, f"Nueva contraseña temporal para {x.nombre}: {temporal}")
    return ir("/admin/usuarios")


@router.post("/usuarios/{uid}/baja")
def baja_usuario(uid: int, request: Request, motivo: str = Form(...), reasignar_a: OptInt = Form(None),
                 db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    """Baja lógica: el histórico se conserva; los compromisos abiertos se reasignan o se cancelan."""
    x = db.get(Usuario, uid)
    if not x or x.id == u.id:
        raise HTTPException(400, "No puedes darte de baja a ti mismo.")
    abiertos = list(db.scalars(select(Compromiso).where(Compromiso.responsable_id == x.id, Compromiso.estado == "abierto")))
    destino = db.get(Usuario, reasignar_a) if reasignar_a else None
    for c in abiertos:
        if destino and destino.activo:
            c.responsable_id = destino.id
        else:
            c.estado, c.cerrado = "cancelado", utcnow()
    for est in db.scalars(select(Estrategia).where(Estrategia.responsable_id == x.id)):
        est.responsable_id = destino.id if destino else None
    x.activo, x.baja_en, x.baja_motivo = False, utcnow(), motivo.strip()
    x.password_hash = hash_password(secrets.token_urlsafe(24))
    auditar(db, "baja", "usuario", x.id, u.id, motivo=motivo, compromisos=len(abiertos),
            reasignados_a=destino.id if destino else None)
    db.commit()
    flash(request, f"{x.nombre} dado de baja. {len(abiertos)} compromisos abiertos "
                   f"{'reasignados a ' + destino.nombre if destino else 'cancelados'}; su histórico se conserva.")
    return ir("/admin/usuarios")


# ---------------------------------------------------------------- parámetros

@router.get("/parametros")
def ver_parametros(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    hist = list(db.scalars(select(ParametroHistorial).order_by(ParametroHistorial.creado.desc()).limit(50)))
    nombres = {x.id: x.nombre for x in db.scalars(select(Usuario))}
    return render(request, "admin_parametros.html", u, "admin", params=parametros.todos(db), hist=hist, nombres=nombres)


@router.post("/parametros")
async def guardar_parametros(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    form = await request.form()
    motivo = str(form.get("motivo") or "").strip()
    if not motivo:
        flash(request, "Indica el motivo del cambio; queda en el historial.", "error")
        return ir("/admin/parametros")
    n = 0
    for p in parametros.todos(db):
        k = p["clave"]
        if isinstance(p["default"], bool):
            nuevo = k in form
        elif isinstance(p["default"], str):
            if k not in form:
                continue
            nuevo = ", ".join(c.strip().lower() for c in str(form[k]).replace(";", ",").split(",") if c.strip())
            if k == "proyectos_pm_correos" and nuevo:
                validos = {x.email.lower() for x in db.scalars(select(Usuario).where(Usuario.activo.is_(True)))}
                malos = [c for c in nuevo.split(", ") if c not in validos]
                if malos:
                    flash(request, f"Estos correos no son de usuarios activos: {', '.join(malos)}.", "error")
                    return ir("/admin/parametros")
        elif k in form:
            try:
                nuevo = int(str(form[k]))
            except ValueError:
                continue
        else:
            continue
        if nuevo != p["valor"]:
            parametros.set_(db, k, nuevo, u.id, motivo)
            n += 1
    if n:
        auditar(db, "parametros", "sistema", None, u.id, cambios=n, motivo=motivo)
    db.commit()
    flash(request, f"{n} parámetro(s) actualizados." if n else "Sin cambios.")
    return ir("/admin/parametros")


# ---------------------------------------------------------------- catálogo estratégico

@router.get("/catalogo")
def ver_catalogo(request: Request, borradas: bool = False, db: Session = Depends(get_db),
                 u: Usuario = Depends(requiere_direccion)):
    todas = list(db.scalars(select(Mci).order_by(Mci.area_id, Mci.nombre)))
    # las MCI borradas (y las medidas retiradas) solo se ven con «Ver borradas»
    mcis = todas if borradas else [m for m in todas if m.activo]
    n_borradas = sum(1 for m in todas if not m.activo) + sum(1 for m in mcis for p in m.predictivas if not p.activo)
    datos = ventas_auto.Datos(db)
    resumenes = {m.id: ventas_auto.resumen(db, m, datos) for m in mcis}
    return render(request, "admin_catalogo.html", u, "admin", mcis=mcis, areas=_areas(db), resumenes=resumenes,
                  borradas=borradas, n_borradas=n_borradas,
                  fuentes=ventas_auto.FUENTES,
                  usuarios=list(db.scalars(select(Usuario).where(Usuario.activo.is_(True)).order_by(Usuario.nombre))),
                  vigente=catalogo.version_vigente)


@router.post("/areas")
def crear_area(request: Request, nombre: str = Form(...), clave: str = Form(...), db: Session = Depends(get_db),
               u: Usuario = Depends(requiere_direccion)):
    a = Area(nombre=nombre.strip(), clave=clave.strip().lower())
    db.add(a)
    db.flush()
    auditar(db, "crear", "area", a.id, u.id)
    db.commit()
    return ir("/admin/catalogo")


@router.post("/mci")
def crear_mci(request: Request, area_id: int = Form(...), clave: str = Form(...), nombre: str = Form(...),
              descripcion: str = Form(...), meta: OptFloat = Form(None), unidad: str = Form(""),
              sentido: str = Form("mayor"), periodicidad: str = Form("mensual"), vigente_desde: date = Form(...),
              tipo_meta: str = Form("nivel"), linea_base: OptFloat = Form(None), fecha_meta: OptDate = Form(None),
              fuente: str = Form("captura"), base_desde: str = Form(""), base_hasta: str = Form(""),
              dueno_id: OptInt = Form(None), db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    m = Mci(area_id=area_id, clave=clave.strip(), nombre=nombre.strip(), dueno_id=dueno_id or None)
    db.add(m)
    db.flush()
    catalogo.nueva_version_mci(db, m, descripcion=descripcion, meta=meta, unidad=unidad, sentido=sentido,
                               periodicidad=periodicidad, vigente_desde=vigente_desde, motivo="Alta", usuario_id=u.id,
                               tipo_meta=tipo_meta, linea_base=linea_base, fecha_meta=fecha_meta,
                               fuente=fuente, base_desde=base_desde.strip() or None, base_hasta=base_hasta.strip() or None)
    db.commit()
    ventas_auto.medir(db)
    flash(request, "MCI creada.")
    return ir("/admin/catalogo")


@router.post("/mci/{mid}/version")
def version_mci(mid: int, request: Request, descripcion: str = Form(...), meta: OptFloat = Form(None),
                unidad: str = Form(""), sentido: str = Form("mayor"), periodicidad: str = Form("mensual"),
                vigente_desde: date = Form(...), motivo: str = Form(...), tipo_meta: str = Form("nivel"),
                linea_base: OptFloat = Form(None), fecha_meta: OptDate = Form(None),
                fuente: str = Form("captura"), base_desde: str = Form(""), base_hasta: str = Form(""),
                db: Session = Depends(get_db),
                u: Usuario = Depends(requiere_direccion)):
    m = db.get(Mci, mid)
    if not m or not motivo.strip():
        raise HTTPException(400, "El cambio de meta requiere motivo.")
    if m.versiones and vigente_desde <= m.versiones[-1].vigente_desde:
        raise HTTPException(400, "La nueva versión debe iniciar después de la vigente.")
    catalogo.nueva_version_mci(db, m, descripcion=descripcion, meta=meta, unidad=unidad, sentido=sentido,
                               periodicidad=periodicidad, vigente_desde=vigente_desde, motivo=motivo, usuario_id=u.id,
                               tipo_meta=tipo_meta, linea_base=linea_base, fecha_meta=fecha_meta,
                               fuente=fuente, base_desde=base_desde.strip() or None, base_hasta=base_hasta.strip() or None)
    db.commit()
    ventas_auto.medir(db)
    flash(request, "Nueva versión de la MCI registrada; el histórico conserva la meta anterior.")
    return ir("/admin/catalogo")


@router.post("/mci/{mid}/nombre")
def renombrar_mci(mid: int, request: Request, nombre: str = Form(...), motivo: str = Form(""),
                  db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    """El nombre no es la meta: se puede corregir sin versión nueva. Queda en la auditoría con el nombre anterior."""
    m = db.get(Mci, mid)
    if not m:
        raise HTTPException(404)
    nuevo = " ".join(nombre.split())[:200]
    if len(nuevo) < 3:
        flash(request, "El nombre debe tener al menos 3 letras.", "error")
        return ir("/admin/catalogo")
    if nuevo != m.nombre:
        auditar(db, "renombrar", "mci", m.id, u.id, antes=m.nombre, despues=nuevo, motivo=motivo.strip()[:300])
        m.nombre = nuevo
        db.commit()
        flash(request, f"La MCI ahora se llama «{nuevo}». Sus metas, versiones y compromisos no cambian.")
    return ir("/admin/catalogo")


@router.post("/predictivas/{pid}/nombre")
def renombrar_predictiva(pid: int, request: Request, nombre: str = Form(...), motivo: str = Form(""),
                         db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    p = db.get(Predictiva, pid)
    if not p:
        raise HTTPException(404)
    nuevo = " ".join(nombre.split())[:200]
    if len(nuevo) < 3:
        flash(request, "El nombre debe tener al menos 3 letras.", "error")
        return ir("/admin/catalogo")
    if nuevo != p.nombre:
        auditar(db, "renombrar", "predictiva", p.id, u.id, antes=p.nombre, despues=nuevo, motivo=motivo.strip()[:300])
        p.nombre = nuevo
        db.commit()
        flash(request, f"La medida ahora se llama «{nuevo}». Sus metas, capturas y compromisos no cambian.")
    return ir("/admin/catalogo")


@router.post("/mci/{mid}/retirar")
def retirar_mci(mid: int, request: Request, motivo: str = Form(""), confirmo: str = Form(""), volver: str = Form(""),
                db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    """Borrar una MCI (solo administrador). No se borra de la base: queda inactiva con motivo, junto con su historial de
    mediciones, compromisos y evidencias, y se puede reactivar desde el catálogo."""
    if u.rol != "admin":
        raise HTTPException(403, "Solo el administrador puede borrar una MCI.")
    m = db.get(Mci, mid)
    if not m:
        raise HTTPException(404)
    destino = volver if volver.startswith("/") and not volver.startswith("//") else "/admin/catalogo"
    motivo = motivo.strip()
    if len(motivo) < 5 or not confirmo:
        flash(request, "Para borrar la MCI escribe el motivo y marca la confirmación.", "error")
        return ir(destino)
    m.activo = False
    ids = archivar_compromisos_mci(db, m, u.id, motivo)
    auditar(db, "retirar", "mci", m.id, u.id, motivo=motivo[:300], nombre=m.nombre, compromisos=ids)
    db.commit()
    flash(request, f"Se borró la MCI «{m.nombre}»" + (f" y sus {len(ids)} compromiso(s) se enviaron al archivo" if ids else "")
          + ". Su historial se conserva y se puede reactivar en Configurar › Catálogo.")
    return ir(destino)


def archivar_compromisos_mci(db: Session, m: Mci, uid: int | None, motivo: str) -> list[int]:
    """Los compromisos de las medidas predictivas de una MCI borrada se van al archivo (como una eliminación aprobada):
    dejan de verse en tableros, indicadores y reportes, y se pueden consultar en Compromisos › Archivo."""
    from ..models import AccionAgente
    pids = [p.id for p in m.predictivas]
    if not pids:
        return []
    ids = []
    for c in db.scalars(select(Compromiso).where(Compromiso.predictiva_id.in_(pids))):  # los ya archivados no salen
        c.archivado, c.archivado_en = True, utcnow()
        ids.append(c.id)
        for a in db.scalars(select(AccionAgente).where(AccionAgente.entidad_tipo == "compromiso", AccionAgente.entidad_id == c.id,
                                                       AccionAgente.estado.in_(("propuesta", "aprobada", "fallida")))):
            a.estado = "rechazada"
    if ids:
        auditar(db, "archivar_por_mci", "mci", m.id, uid, motivo=motivo[:300], compromisos=ids)
    return ids


@router.post("/mci/{mid}/reactivar")
def reactivar_mci(mid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(usuario_actual)):
    if u.rol != "admin":
        raise HTTPException(403, "Solo el administrador puede reactivar una MCI.")
    m = db.get(Mci, mid)
    if not m:
        raise HTTPException(404)
    m.activo = True
    # regresan los compromisos que se archivaron al borrarla (no los que se eliminaron por otra vía)
    from ..models import Auditoria
    ult = db.scalar(select(Auditoria).where(Auditoria.accion == "archivar_por_mci", Auditoria.entidad == "mci",
                                            Auditoria.entidad_id == m.id).order_by(Auditoria.id.desc()).limit(1))
    n = 0
    for cid in (ult.detalle or {}).get("compromisos", []) if ult else []:
        c = db.get(Compromiso, cid, execution_options={"include_archivados": True})
        if c and c.archivado:
            c.archivado, c.archivado_en = False, None
            n += 1
    auditar(db, "activar", "mci", m.id, u.id, compromisos_restaurados=n)
    db.commit()
    flash(request, f"La MCI «{m.nombre}» volvió al tablero" + (f" con sus {n} compromiso(s)." if n else "."))
    return ir("/admin/catalogo?borradas=1")


@router.post("/predictivas")
def crear_predictiva(request: Request, mci_id: int = Form(...), clave: str = Form(...), nombre: str = Form(...),
                     descripcion: str = Form(...), meta_semanal: OptFloat = Form(None), unidad: str = Form(""),
                     sentido: str = Form("mayor"), fuente: str = Form("captura"), vigente_desde: date = Form(...),
                     db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    p = Predictiva(mci_id=mci_id, clave=clave.strip(), nombre=nombre.strip())
    db.add(p)
    db.flush()
    catalogo.nueva_version_predictiva(db, p, descripcion=descripcion, meta_semanal=meta_semanal, unidad=unidad,
                                      sentido=sentido, fuente=fuente, vigente_desde=vigente_desde, motivo="Alta",
                                      usuario_id=u.id)
    db.commit()
    flash(request, "Medida predictiva creada.")
    return ir("/admin/catalogo")


@router.post("/predictivas/{pid}/version")
def version_predictiva(pid: int, request: Request, descripcion: str = Form(...), meta_semanal: OptFloat = Form(None),
                       unidad: str = Form(""), sentido: str = Form("mayor"), fuente: str = Form("captura"),
                       vigente_desde: date = Form(...), motivo: str = Form(...), db: Session = Depends(get_db),
                       u: Usuario = Depends(requiere_direccion)):
    p = db.get(Predictiva, pid)
    if not p or not motivo.strip():
        raise HTTPException(400, "El cambio requiere motivo.")
    if p.versiones and vigente_desde <= p.versiones[-1].vigente_desde:
        raise HTTPException(400, "La nueva versión debe iniciar después de la vigente.")
    catalogo.nueva_version_predictiva(db, p, descripcion=descripcion, meta_semanal=meta_semanal, unidad=unidad,
                                      sentido=sentido, fuente=fuente, vigente_desde=vigente_desde, motivo=motivo,
                                      usuario_id=u.id)
    db.commit()
    flash(request, "Nueva versión de la medida registrada.")
    return ir("/admin/catalogo")


@router.post("/predictivas/{pid}/activo")
def activo_predictiva(pid: int, request: Request, motivo: str = Form(...), db: Session = Depends(get_db),
                      u: Usuario = Depends(requiere_direccion)):
    p = db.get(Predictiva, pid)
    if not p:
        raise HTTPException(404)
    p.activo = not p.activo
    auditar(db, "activar" if p.activo else "retirar", "predictiva", p.id, u.id, motivo=motivo)
    db.commit()
    if p.activo:
        return ir("/admin/catalogo?borradas=1")
    flash(request, f"Se retiró «{p.nombre}». Para verla o reactivarla marca «Ver borradas».")
    return ir("/admin/catalogo")


@router.post("/predictivas/{pid}/evidencia")
def evidencia_predictiva(pid: int, request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    p = db.get(Predictiva, pid)
    if not p:
        raise HTTPException(404)
    p.requiere_evidencia = not p.requiere_evidencia
    auditar(db, "evidencia", "predictiva", p.id, u.id, requiere=p.requiere_evidencia)
    db.commit()
    return ir("/admin/catalogo")


@router.post("/cfdi/sincronizar")
def sync_cfdi(request: Request, db: Session = Depends(get_db), u: Usuario = Depends(requiere_direccion)):
    try:
        n = cfdi.sincronizar(db)
        flash(request, f"Ventas sincronizadas desde CFDI: {n} comprobantes leídos.")
    except Exception as e:  # noqa: BLE001
        flash(request, f"No se pudo leer la base de CFDI: {str(e)[:200]}", "error")
    return ir("/indicadores")
