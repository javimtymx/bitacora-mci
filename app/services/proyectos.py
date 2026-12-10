"""Proyectos de software (GuardIA Projects): etapas con checklist de salida, sprints, entregas con QA, VoBo firmado e
implementación, tareas y su relación con los tickets de soporte.

Reglas del sistema (no de la IA): los estados, fechas, conteos y validaciones salen de aquí. La validación de cada
avance se hace en el servidor; el tablero y el detalle solo muestran lo que falta.

Etapas del proyecto: Backlog → Planeación → Desarrollo → QA → VoBo de Operaciones → Implementación → Cerrado.
De Desarrollo a Implementación el proyecto sigue a su ENTREGA EN SEGUIMIENTO (la primera comprometida que no se ha
implementado): cada entrega tiene su propio QA, VoBo e implementación, y las anteriores quedan en el historial.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (ChecklistPunto, ChecklistRegistro, Entrega, PlanDiario, Proyecto, ProyectoAnexo, ProyectoEvento,
                      PROYECTO_ETAPAS, Sprint, Tarea, TAREA_ESTADOS, Ticket, TicketComentario, Usuario, utcnow)
from .util import auditar, hoy

ORDEN = list(PROYECTO_ETAPAS)  # backlog … cerrado
ETAPAS_ENTREGA = ("desarrollo", "qa", "vobo", "implementacion")
TRANSICIONES = {
    "backlog>planeacion": "Backlog → Planeación",
    "planeacion>desarrollo": "Planeación → Desarrollo",
    "desarrollo>qa": "Desarrollo → QA",
    "qa>vobo": "QA → VoBo de Operaciones",
    "vobo>implementacion": "VoBo de Operaciones → Implementación",
    "implementacion>cerrado": "Implementación → Cerrado (por entrega)",
}
POR_ENTREGA = ("desarrollo>qa", "qa>vobo", "vobo>implementacion", "implementacion>cerrado")

# plantilla inicial del checklist (ajustable en Configurar › Checklist de proyectos)
PLANTILLA = [
    ("backlog>planeacion", "Evidencia de la decisión de tomar el proyecto (minuta, correo o acta)", True, True),
    ("planeacion>desarrollo", "Alcance confirmado con el área solicitante", True, False),
    ("planeacion>desarrollo", "Plan aprobado adjunto o vinculado", True, True),
    ("desarrollo>qa", "Evidencia de que la versión está disponible para pruebas (ambiente y liga)", True, True),
    ("qa>vobo", "Checklist de QA completo", True, False),
    ("qa>vobo", "Evidencias de las pruebas (capturas, reporte o video)", True, True),
    ("vobo>implementacion", "Plan de implementación y de regreso (rollback) definido", True, False),
    ("implementacion>cerrado", "Evidencia del despliegue en producción", True, True),
    ("implementacion>cerrado", "Validación posterior con el área usuaria", True, False),
]

TICKET_ACTIVOS = ("pendiente", "planeado", "en_curso", "revision", "vobo", "info")
TAREA_ACTIVAS = ("backlog", "por_hacer", "en_curso", "revision")
# carga del ingeniero: un ticket en revisión o en V°B° espera al solicitante, no al ingeniero; los cerrados ya no son trabajo
TICKET_EN_CARGA = ("pendiente", "planeado", "en_curso", "info")
# vista: estados de ticket → columnas del Kanban de tareas
COLUMNA_TICKET = {"nuevo": "backlog", "pendiente": "backlog", "planeado": "por_hacer", "en_curso": "en_curso",
                  "revision": "revision", "vobo": "revision", "info": "revision", "cerrado": "hecho"}


class ProyectoInvalido(ValueError):
    pass


# ---------------------------------------------------------------- permisos

def puede_editar(u: Usuario, p: Proyecto | None = None) -> bool:
    return bool(u.rol == "admin" or u.es_lider or u.es_ingeniero or (p and p.responsable_id == u.id))


def ingenieros(db: Session) -> list[Usuario]:
    return list(db.scalars(select(Usuario).where(Usuario.activo.is_(True), Usuario.es_ingeniero.is_(True))
                           .order_by(Usuario.nombre)))


# ---------------------------------------------------------------- checklist

def plantilla(db: Session, transicion: str | None = None, todos: bool = False) -> list[ChecklistPunto]:
    if db.scalar(select(ChecklistPunto.id).limit(1)) is None:
        for k, (t, texto, ob, ev) in enumerate(PLANTILLA):
            db.add(ChecklistPunto(transicion=t, texto=texto, obligatorio=ob, evidencia=ev, orden=k))
        db.flush()
    q = select(ChecklistPunto).order_by(ChecklistPunto.transicion, ChecklistPunto.orden, ChecklistPunto.id)
    if transicion:
        q = q.where(ChecklistPunto.transicion == transicion)
    if not todos:
        q = q.where(ChecklistPunto.activo.is_(True))
    return list(db.scalars(q))


def registros(db: Session, p: Proyecto, entrega: Entrega | None = None, vigentes: bool = True) -> list[ChecklistRegistro]:
    q = select(ChecklistRegistro).where(ChecklistRegistro.proyecto_id == p.id).order_by(ChecklistRegistro.id)
    if vigentes:
        q = q.where(ChecklistRegistro.vigente.is_(True))
    out = list(db.scalars(q))
    return out if entrega is None else [r for r in out if r.entrega_id in (None, entrega.id)]


def _reg_de(db, p, punto, entrega):
    for r in registros(db, p):
        if r.punto_id == punto.id and r.entrega_id == (entrega.id if (entrega and punto.transicion in POR_ENTREGA) else None):
            return r
    return None


def marcar_punto(db: Session, u: Usuario, p: Proyecto, punto: ChecklistPunto, nota: str = "", vinculo: str = "",
                 anexos: list[int] | None = None, entrega: Entrega | None = None) -> ChecklistRegistro:
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso para completar el checklist de este proyecto.")
    ent = entrega if punto.transicion in POR_ENTREGA else None
    if punto.transicion in POR_ENTREGA and ent is None:
        raise ProyectoInvalido("Este punto es de una entrega: primero registra la entrega.")
    anexos = [int(a) for a in (anexos or [])]
    if punto.evidencia and not anexos and not vinculo.strip():
        raise ProyectoInvalido(f"«{punto.texto}» pide evidencia: anexa un archivo o pega el vínculo.")
    previo = _reg_de(db, p, punto, ent)
    if previo:
        previo.vigente = False  # el anterior queda en el historial
    r = ChecklistRegistro(proyecto_id=p.id, entrega_id=ent.id if ent else None, punto_id=punto.id, nota=nota.strip()[:2000],
                          vinculo=vinculo.strip()[:500], anexos=anexos, por=u.id)
    db.add(r)
    db.flush()
    _evento(db, p, "check", u, entrega=ent, a=punto.transicion, motivo=punto.texto, detalle={"registro": r.id})
    return r


def desmarcar_punto(db: Session, u: Usuario, p: Proyecto, r: ChecklistRegistro, motivo: str) -> None:
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso.")
    r.vigente = False
    _evento(db, p, "check", u, a=r.punto.transicion, motivo=f"Se reabrió «{r.punto.texto}»: {motivo}".strip(": "))


# ---------------------------------------------------------------- etapas

def entrega_actual(p: Proyecto) -> Entrega | None:
    """La entrega en seguimiento: la primera comprometida que no se ha implementado (si no hay, la última abierta)."""
    abiertas = [e for e in p.entregas if e.etapa != "implementada"]
    return next((e for e in abiertas if e.comprometida), abiertas[0] if abiertas else None)


def transicion_siguiente(p: Proyecto) -> str | None:
    if p.etapa == "cerrado":
        return None
    sig = {"backlog": "planeacion", "planeacion": "desarrollo", "desarrollo": "qa", "qa": "vobo", "vobo": "implementacion",
           "implementacion": "cerrado"}[p.etapa]
    return f"{p.etapa}>{sig}"


def tareas_de_entrega(p: Proyecto, e: Entrega) -> list[Tarea]:
    sp = set(e.sprints or [])
    return [t for t in p.tareas if t.entrega_id == e.id or (t.sprint_id and t.sprint_id in sp)]


def faltantes(db: Session, p: Proyecto, transicion: str | None = None) -> list[str]:
    """Exactamente qué falta para pasar a la siguiente etapa: datos, puntos del checklist y evidencias."""
    tr = transicion or transicion_siguiente(p)
    if not tr:
        return ["El proyecto ya está cerrado."]
    falta: list[str] = []
    e = entrega_actual(p) if tr in POR_ENTREGA else None
    if tr == "backlog>planeacion":
        if not (p.objetivo or "").strip():
            falta.append("Registrar el objetivo del proyecto.")
        if not (p.area_solicitante or "").strip():
            falta.append("Registrar el área solicitante.")
    elif tr == "planeacion>desarrollo":
        for campo, txt in (("alcance", "el alcance"), ("criterios", "los criterios de aceptación")):
            if not (getattr(p, campo) or "").strip():
                falta.append(f"Confirmar {txt}.")
        if not p.responsable_id:
            falta.append("Asignar el responsable del proyecto.")
        if not p.fecha_inicio or not p.fecha_objetivo:
            falta.append("Registrar la fecha de inicio y la fecha objetivo de cierre.")
        if not p.sprints:
            falta.append("Crear el plan inicial: al menos un sprint con fechas.")
    elif e is None:
        falta.append("Registrar la entrega (versión y alcance) que se va a avanzar.")
    elif tr == "desarrollo>qa":
        if not (e.version or "").strip():
            falta.append(f"Identificar la versión a probar de «{e.nombre}».")
        if not (e.alcance or "").strip():
            falta.append(f"Describir el alcance a probar de «{e.nombre}».")
        if not any(t.estado == "hecho" for t in tareas_de_entrega(p, e)):
            falta.append(f"Vincular a «{e.nombre}» al menos una tarea terminada (por sprint o directamente).")
    elif tr == "qa>vobo":
        qa = e.qa or {}
        if not (qa.get("casos") or "").strip():
            falta.append("Registrar los casos de prueba de QA.")
        if not (qa.get("resultados") or "").strip():
            falta.append("Registrar los resultados de QA.")
        if "defectos" not in qa:
            falta.append("Indicar los defectos pendientes (o «ninguno»).")
    elif tr == "vobo>implementacion":
        v = e.vobo or {}
        if not v.get("anexo_id"):
            falta.append("VoBo de Operaciones: anexar el documento firmado.")
        else:
            if (v.get("version") or "") != (e.version or "") or (v.get("alcance") or "") != (e.alcance or ""):
                falta.append("El VoBo firmado es de otra versión o alcance: se requiere un VoBo nuevo para esta entrega.")
            req = [f["nombre"] for f in (p.firmantes or [])]
            faltan_firmas = [n for n in req if n not in (v.get("firmas") or [])]
            if faltan_firmas:
                falta.append("VoBo: faltan las firmas de " + ", ".join(faltan_firmas) + ".")
    elif tr == "implementacion>cerrado":
        im = e.implementacion or {}
        if not im.get("fecha_real"):
            falta.append("Registrar la fecha real de implementación.")
        if not (im.get("version") or "").strip():
            falta.append("Registrar la versión implementada.")
        if not (im.get("validacion") or "").strip():
            falta.append("Registrar el resultado de la validación posterior.")
    # checklist configurable
    regs = {(r.punto_id, r.entrega_id) for r in registros(db, p)}
    for pt in plantilla(db, tr):
        if pt.obligatorio and (pt.id, e.id if (e and tr in POR_ENTREGA) else None) not in regs:
            falta.append(f"Checklist: {pt.texto}" + (" (con evidencia)" if pt.evidencia else ""))
    return falta


def _evento(db, p, tipo, u, entrega=None, de="", a="", motivo="", detalle=None):
    db.add(ProyectoEvento(proyecto_id=p.id, entrega_id=entrega.id if entrega else None, tipo=tipo, de=de, a=a,
                          motivo=(motivo or "")[:2000], detalle=detalle or {}, por=u.id if u else None))
    p.actualizado = utcnow()


def vivos():
    """Subconsulta de ids de proyectos no eliminados."""
    return select(Proyecto.id).where(Proyecto.eliminado_en.is_(None))


def puede_borrar(u: Usuario) -> bool:
    return bool(u and u.activo and u.puede_borrar_proyectos)


def _motivo_borrar(u: Usuario, motivo: str) -> str:
    if not puede_borrar(u):
        raise ProyectoInvalido("No tienes permiso para eliminar proyectos ni tareas (se activa en Configurar → Usuarios).")
    m = " ".join((motivo or "").split())
    if len(m) < 5:
        raise ProyectoInvalido("Escribe el motivo para eliminar (queda en el historial).")
    return m[:500]


def eliminar_tarea(db: Session, u: Usuario, t: Tarea, motivo: str) -> None:
    """La tarea deja de verse y de contar; el registro se conserva con quién, cuándo y por qué."""
    m = _motivo_borrar(u, motivo)
    if t.eliminado_en:
        return
    t.eliminado_en, t.eliminado_por, t.eliminado_motivo = utcnow(), u.id, m
    _evento(db, t.proyecto, "tarea_eliminada", u, de=f"TA-{t.id} {t.titulo[:150]}", motivo=m)
    auditar(db, "eliminar", "tarea", t.id, u.id, proyecto=t.proyecto_id, motivo=m)


def eliminar_proyecto(db: Session, u: Usuario, p: Proyecto, motivo: str, confirmacion: str) -> None:
    """El proyecto y sus tareas dejan de verse. Los tickets ligados se desligan (conservan su historia) y el ticket de origen
    puede volver a convertirse. El registro completo se conserva para auditoría."""
    m = _motivo_borrar(u, motivo)
    if (confirmacion or "").strip().upper() != f"PR-{p.id}":
        raise ProyectoInvalido(f"Para confirmar escribe exactamente PR-{p.id}.")
    if p.eliminado_en:
        return
    ahora = utcnow()
    for t in list(p.tareas):
        t.eliminado_en, t.eliminado_por, t.eliminado_motivo = ahora, u.id, f"Se eliminó el proyecto PR-{p.id}: {m}"[:500]
    for tk in db.scalars(select(Ticket).where(Ticket.proyecto_id == p.id)):
        db.add(TicketComentario(ticket_id=tk.id, autor_id=u.id, tipo="sistema",
                                texto=f"Se eliminó el proyecto PR-{p.id} «{p.nombre}» al que estaba ligado. Motivo: {m}"))
        tk.proyecto_id, tk.proyecto_rel = None, None
    from ..models import RoadmapTarjeta
    for rt in db.scalars(select(RoadmapTarjeta).where(RoadmapTarjeta.proyecto_id == p.id)):
        rt.proyecto_id = None
        if rt.estado == "proyecto":
            rt.estado = "aprobada"  # el sprint de valor vuelve a estar disponible para pasar a proyecto
    origen = p.ticket_origen_id
    p.ticket_origen_id = None  # el ticket podría volver a originar un proyecto
    p.eliminado_en, p.eliminado_por, p.eliminado_motivo = ahora, u.id, m
    _evento(db, p, "eliminado", u, de=p.nombre[:200], motivo=m)
    auditar(db, "eliminar", "proyecto", p.id, u.id, nombre=p.nombre[:200], motivo=m, ticket_origen=origen)


def renombrar(db: Session, u: Usuario, p: Proyecto, nombre: str, motivo: str = "") -> bool:
    """Cambia el título del proyecto; el nombre anterior queda en el historial. Devuelve False si no cambió."""
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso para editar este proyecto.")
    nuevo = " ".join((nombre or "").split())[:200]
    if len(nuevo) < 3:
        raise ProyectoInvalido("El título debe tener al menos 3 caracteres.")
    if nuevo == p.nombre:
        return False
    _evento(db, p, "nombre", u, de=p.nombre[:200], a=nuevo, motivo=motivo.strip())
    p.nombre = nuevo
    return True


def avanzar(db: Session, u: Usuario, p: Proyecto) -> str:
    """Pasa a la siguiente etapa si no falta nada. Devuelve la etapa nueva; si falta algo, ProyectoInvalido con la lista."""
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso para avanzar este proyecto.")
    tr = transicion_siguiente(p)
    if not tr:
        raise ProyectoInvalido("El proyecto ya está cerrado.")
    falta = faltantes(db, p, tr)
    if tr == "vobo>implementacion" and not falta and not (entrega_actual(p).vobo or {}).get("por"):
        falta.append("El VoBo lo registra una persona autorizada de Operaciones.")
    if falta:
        raise ProyectoInvalido("Falta para avanzar: " + " · ".join(falta))
    de, a = tr.split(">")
    e = entrega_actual(p) if tr in POR_ENTREGA else None
    if tr == "planeacion>desarrollo":
        p.fecha_objetivo_original = p.fecha_objetivo_original or p.fecha_objetivo
        if not p.entregas:
            db.add(Entrega(proyecto_id=p.id, nombre="Entrega 1", sprints=[s.id for s in p.sprints],
                           fecha_prevista=p.fecha_objetivo))
            db.flush()
            db.refresh(p)
        p.etapa = "desarrollo"
    elif e is not None:
        if tr == "implementacion>cerrado":
            e.etapa, e.implementada_en = "implementada", utcnow()
            sig = entrega_actual(p)
            if sig is not None and any(x.comprometida and x.etapa != "implementada" for x in p.entregas):
                p.etapa = sig.etapa  # sigue la próxima entrega comprometida
                a = p.etapa
            else:
                p.etapa, p.cerrado_en = "cerrado", utcnow()
        else:
            e.etapa = a
            p.etapa = a
    else:
        p.etapa = a
    _evento(db, p, "avance", u, entrega=e, de=de, a=a, detalle={"transicion": tr})
    auditar(db, "avance", "proyecto", p.id, u.id, de=de, a=a)
    return p.etapa


def regresar(db: Session, u: Usuario, p: Proyecto, a: str, motivo: str) -> str:
    """Regresa a una etapa anterior con motivo (p. ej. QA rechaza la versión). Los puntos del checklist desde esa etapa
    dejan de estar vigentes para volver a completarse; quedan en el historial."""
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso.")
    motivo = (motivo or "").strip()
    if len(motivo) < 5:
        raise ProyectoInvalido("Escribe el motivo del regreso.")
    if a not in ORDEN or p.etapa == "cerrado" or ORDEN.index(a) >= ORDEN.index(p.etapa):
        raise ProyectoInvalido("Solo se puede regresar a una etapa anterior.")
    e = entrega_actual(p)
    if p.etapa in ETAPAS_ENTREGA[1:] and a not in ETAPAS_ENTREGA and e is not None:
        raise ProyectoInvalido("Con una entrega en curso solo se puede regresar hasta Desarrollo.")
    de = p.etapa
    invalidar = [t for t in TRANSICIONES if ORDEN.index(t.split(">")[0]) >= ORDEN.index(a)]
    for r in registros(db, p):
        if r.punto.transicion in invalidar and (r.entrega_id is None or (e and r.entrega_id == e.id)):
            r.vigente = False
    if e is not None and a in ETAPAS_ENTREGA:
        e.etapa = a
    p.etapa = a
    _evento(db, p, "regreso", u, entrega=e, de=de, a=a, motivo=motivo)
    auditar(db, "regreso", "proyecto", p.id, u.id, de=de, a=a, motivo=motivo)
    return a


# ---------------------------------------------------------------- VoBo, QA, implementación

def registrar_qa(db: Session, u: Usuario, p: Proyecto, e: Entrega, casos: str, resultados: str, defectos: str) -> None:
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso.")
    e.qa = {"casos": casos.strip()[:6000], "resultados": resultados.strip()[:6000], "defectos": defectos.strip()[:4000],
            "por": u.id, "por_nombre": u.nombre, "en": utcnow().isoformat(timespec="seconds")}
    _evento(db, p, "qa", u, entrega=e, motivo="Registro de QA")


def registrar_vobo(db: Session, u: Usuario, p: Proyecto, e: Entrega, anexo_id: int, firmas: list[str], nota: str = "") -> None:
    """Solo una persona autorizada de Operaciones. Verifica las firmas requeridas y fija versión y alcance aprobados."""
    if not (u.autoriza_vobo or u.rol == "admin"):
        raise ProyectoInvalido("Solo una persona autorizada de Operaciones puede registrar el VoBo.")
    a = db.get(ProyectoAnexo, anexo_id)
    if not a or a.proyecto_id != p.id:
        raise ProyectoInvalido("Anexa el documento firmado del VoBo.")
    req = [f["nombre"] for f in (p.firmantes or [])]
    firmas = [f for f in firmas if f]
    if not req and not firmas:
        raise ProyectoInvalido("Indica quién firmó el documento.")
    if not (e.version or "").strip() or not (e.alcance or "").strip():
        raise ProyectoInvalido("La entrega necesita versión y alcance antes del VoBo.")
    if e.vobo:
        e.vobo_historial = list(e.vobo_historial or []) + [{**e.vobo, "reemplazado_en": utcnow().isoformat(timespec="seconds")}]
    e.vobo = {"anexo_id": a.id, "documento": a.nombre, "firmas": firmas, "version": e.version, "alcance": e.alcance,
              "nota": nota.strip()[:1000], "por": u.id, "por_nombre": u.nombre, "en": utcnow().isoformat(timespec="seconds")}
    _evento(db, p, "vobo", u, entrega=e, motivo=f"VoBo firmado de {e.version}", detalle={"firmas": firmas, "anexo": a.id})
    auditar(db, "vobo", "proyecto", p.id, u.id, entrega=e.id, version=e.version, firmas=firmas)


def editar_entrega(db: Session, u: Usuario, p: Proyecto, e: Entrega, datos: dict) -> None:
    """Si cambia la versión o el alcance ya aprobados, el VoBo vigente pasa al historial y se exige uno nuevo."""
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso.")
    antes = (e.version, e.alcance)
    e.nombre = (datos.get("nombre") or e.nombre).strip()[:120]
    e.version = (datos.get("version") or "").strip()[:60]
    e.alcance = (datos.get("alcance") or "").strip()
    e.comprometida = bool(datos.get("comprometida", e.comprometida))
    if "sprints" in datos:
        e.sprints = [int(x) for x in datos["sprints"] if str(x).isdigit()]
    if "fecha_prevista" in datos:
        e.fecha_prevista = datos["fecha_prevista"]
    if e.vobo and (e.version, e.alcance) != antes:
        e.vobo_historial = list(e.vobo_historial or []) + [{**e.vobo, "invalidado": "cambió la versión o el alcance",
                                                            "reemplazado_en": utcnow().isoformat(timespec="seconds")}]
        e.vobo = {}
        _evento(db, p, "vobo", u, entrega=e, motivo="Cambió la versión o el alcance: se requiere un VoBo firmado nuevo")
        if e.etapa == "implementacion":
            e.etapa = "vobo"
            if entrega_actual(p) is e:
                p.etapa = "vobo"
            _evento(db, p, "regreso", u, entrega=e, de="implementacion", a="vobo", motivo="Cambió la versión o el alcance aprobados")


def registrar_implementacion(db: Session, u: Usuario, p: Proyecto, e: Entrega, fecha_real: date | None, version: str,
                             validacion: str) -> None:
    if not puede_editar(u, p):
        raise ProyectoInvalido("No tienes permiso.")
    e.implementacion = {"fecha_real": fecha_real.isoformat() if fecha_real else "", "version": version.strip()[:60],
                        "validacion": validacion.strip()[:4000], "por": u.id, "por_nombre": u.nombre,
                        "en": utcnow().isoformat(timespec="seconds")}
    _evento(db, p, "implementacion", u, entrega=e, motivo=f"Implementación {version}")


# ---------------------------------------------------------------- alta, fechas, tickets

def crear(db: Session, u: Usuario, nombre: str, **datos) -> Proyecto:
    nombre = (nombre or "").strip()
    if len(nombre) < 3:
        raise ProyectoInvalido("Escribe el nombre del proyecto.")
    p = Proyecto(nombre=nombre[:200], objetivo=(datos.get("objetivo") or "").strip(), area_solicitante=(datos.get("area") or "").strip()[:80],
                 alcance="", criterios="", firmantes=[], creado_por=u.id, responsable_id=datos.get("responsable_id"),
                 ticket_origen_id=datos.get("ticket_origen_id"))
    db.add(p)
    db.flush()
    _evento(db, p, "alta", u, a="backlog", motivo="Proyecto creado" + (f" desde el ticket ONE-{p.ticket_origen_id}" if p.ticket_origen_id else ""))
    auditar(db, "crear", "proyecto", p.id, u.id)
    return p


def cambiar_fechas(db: Session, u: Usuario, p: Proyecto, inicio: date | None, objetivo: date | None, motivo: str = "") -> None:
    if (p.fecha_inicio, p.fecha_objetivo) == (inicio, objetivo):
        return
    if p.fecha_objetivo and objetivo != p.fecha_objetivo and p.etapa not in ("backlog", "planeacion") and len(motivo.strip()) < 5:
        raise ProyectoInvalido("Cambiar la fecha objetivo de un proyecto en curso pide un motivo.")
    _evento(db, p, "fecha", u, de=f"{p.fecha_inicio or ''}|{p.fecha_objetivo or ''}", a=f"{inicio or ''}|{objetivo or ''}", motivo=motivo)
    p.fecha_inicio, p.fecha_objetivo = inicio, objetivo


def convertir_ticket(db: Session, u: Usuario, t: Ticket, trabajo_migrado: bool = False) -> tuple[Proyecto, bool]:
    """Convierte un ticket en proyecto. Si ya se convirtió antes, regresa el mismo (no duplica)."""
    ya = db.scalar(select(Proyecto).where(Proyecto.ticket_origen_id == t.id, Proyecto.eliminado_en.is_(None)))
    if ya:
        return ya, False
    objetivo = "\n".join(x for x in [t.descripcion or "", f"Resultado esperado: {t.esperado}" if t.esperado else ""] if x).strip()
    p = crear(db, u, t.titulo, objetivo=objetivo[:4000], area=t.area or "", ticket_origen_id=t.id, responsable_id=t.asignado_id)
    t.proyecto_id, t.proyecto_rel, t.trabajo_migrado = p.id, "origen", bool(trabajo_migrado)
    from ..models import TicketComentario
    db.add(TicketComentario(ticket_id=t.id, autor_id=u.id, tipo="sistema",
                            texto=f"Se convirtió en el proyecto «{p.nombre}» (PR-{p.id})."
                                  + (" Su trabajo pasó a las tareas del proyecto." if trabajo_migrado else "")))
    return p, True


def vincular_ticket(db: Session, u: Usuario, t: Ticket, p: Proyecto | None) -> None:
    if t.proyecto_rel == "origen" and p is None:
        raise ProyectoInvalido("Es el ticket que dio origen al proyecto; no se desvincula.")
    antes = t.proyecto_id
    t.proyecto_id, t.proyecto_rel = (p.id, "vinculado") if p else (None, None)
    if not p:
        t.trabajo_migrado = False
    proj = p or (db.get(Proyecto, antes) if antes else None)
    if p:
        from ..models import TicketComentario
        db.add(TicketComentario(ticket_id=t.id, autor_id=u.id, tipo="sistema", texto=f"Se vinculó al proyecto «{p.nombre}» (PR-{p.id})."))
    if proj:
        _evento(db, proj, "ticket", u, a="vinculado" if p else "desvinculado", motivo=f"ONE-{t.id} · {t.titulo}"[:300])


def en_wip(t: Ticket) -> bool:
    return t.estado in TICKET_ACTIVOS and not t.trabajo_migrado


# ---------------------------------------------------------------- tarjeta y salud

def avance(p: Proyecto) -> dict:
    ts = list(p.tareas)
    hechas = sum(1 for t in ts if t.estado == "hecho")
    return {"total": len(ts), "hechas": hechas, "pct": round(hechas / len(ts) * 100) if ts else 0,
            "bloqueadas": sum(1 for t in ts if t.bloqueo and t.estado != "hecho")}


def salud(p: Proyecto, hoy_: date | None = None) -> dict:
    """Salud de la FECHA OBJETIVO (distinta del avance de tareas): compara el avance con el tiempo transcurrido."""
    d = hoy_ or hoy()
    if p.etapa == "cerrado":
        tarde = p.fecha_objetivo and p.cerrado_en and p.cerrado_en.date() > p.fecha_objetivo
        return {"clave": "cerrado", "texto": "Cerrado" + (" tarde" if tarde else " a tiempo" if p.fecha_objetivo else "")}
    if not p.fecha_objetivo:
        return {"clave": "sin_fecha", "texto": "Sin fecha objetivo"}
    if d > p.fecha_objetivo:
        return {"clave": "vencido", "texto": f"Vencido hace {(d - p.fecha_objetivo).days} d"}
    av = avance(p)["pct"]
    if p.fecha_inicio and p.fecha_objetivo > p.fecha_inicio:
        tiempo = max(0, min(100, round((d - p.fecha_inicio).days / (p.fecha_objetivo - p.fecha_inicio).days * 100)))
        if av + 15 < tiempo:
            return {"clave": "riesgo", "texto": f"En riesgo: {av}% de avance con {tiempo}% del tiempo", "tiempo": tiempo}
        return {"clave": "en_tiempo", "texto": f"En tiempo: {av}% de avance con {tiempo}% del tiempo", "tiempo": tiempo}
    return {"clave": "en_tiempo", "texto": f"Faltan {(p.fecha_objetivo - d).days} d"}


def sprint_activo(p: Proyecto) -> Sprint | None:
    d = hoy()
    return next((s for s in p.sprints if s.estado == "activo"), None) or \
        next((s for s in p.sprints if s.estado != "cerrado" and s.inicio <= d <= s.fin), None)


def tarjeta(db: Session, p: Proyecto) -> dict:
    e = entrega_actual(p)
    tickets_bloq = db.scalars(select(Ticket).where(Ticket.proyecto_id == p.id, Ticket.estado == "info")).all()
    av = avance(p)
    return {"p": p, "avance": av, "salud": salud(p), "sprint": sprint_activo(p), "entrega": e,
            "bloqueos": av["bloqueadas"] + len(tickets_bloq), "faltan": len(faltantes(db, p)) if p.etapa != "cerrado" else 0}


def cerrar_sprint(db: Session, u: Usuario, p: Proyecto, s: Sprint) -> None:
    ts = [t for t in p.tareas if t.sprint_id == s.id]
    s.cierre = {"hechas": [{"id": t.id, "titulo": t.titulo} for t in ts if t.estado == "hecho"],
                "pendientes": [{"id": t.id, "titulo": t.titulo, "estado": t.estado} for t in ts if t.estado != "hecho"],
                "por": u.nombre, "en": utcnow().isoformat(timespec="seconds")}
    s.estado, s.cerrado_en = "cerrado", utcnow()
    _evento(db, p, "sprint", u, a="cerrado", motivo=f"{s.nombre}: {len(s.cierre['hechas'])} hechas, {len(s.cierre['pendientes'])} pendientes")


def mover_tarea(db: Session, u: Usuario, t: Tarea, estado: str) -> None:
    if estado not in TAREA_ESTADOS:
        raise ProyectoInvalido("Estado no válido.")
    if not puede_editar(u, t.proyecto) and t.asignado_id != u.id:
        raise ProyectoInvalido("No tienes permiso para mover esta tarea.")
    t.estado, t.actualizado = estado, utcnow()
    t.hecho_en = utcnow() if estado == "hecho" else None


# ---------------------------------------------------------------- vista semanal, plan diario y demorados

def lunes(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _hecho(tipo: str, x) -> bool:
    return (x.estado == "cerrado") if tipo == "ticket" else (x.estado == "hecho")


def _hecho_en(tipo: str, x) -> date | None:
    v = x.cerrado_en if tipo == "ticket" else x.hecho_en
    return v.date() if v else None


def evaluar_planes(db: Session, hasta: date | None = None) -> int:
    """Cierra los acuerdos de días pasados: cumplido si el trabajo terminó a más tardar ese día; incumplido si no.
    Los que tienen «avance esperado» (trabajo de varios días) los evalúa una persona en la daily."""
    d = hasta or hoy()
    n = 0
    for pl in db.scalars(select(PlanDiario).where(PlanDiario.fecha < d, PlanDiario.estado == "pendiente")):
        x = db.get(Ticket if pl.tipo == "ticket" else Tarea, pl.item_id)
        if x is None:
            continue
        hecho = _hecho(pl.tipo, x) and (_hecho_en(pl.tipo, x) or d) <= pl.fecha
        if hecho:
            pl.estado = "cumplido"
        elif pl.avance_esperado.strip():
            continue  # por evaluar en la daily
        else:
            pl.estado = "incumplido"
        pl.evaluado_en = utcnow()
        n += 1
    return n


def planear(db: Session, u: Usuario, tipo: str, item_id: int, fecha: date, ingeniero_id: int | None = None,
            avance_esperado: str = "", daily_id: int | None = None) -> PlanDiario:
    """«Planear para hoy» (o para otro día). Conserva por separado la fecha de entrega y el historial de días acordados:
    si había un acuerdo anterior sin cumplir, queda como incumplido."""
    if tipo not in ("ticket", "tarea"):
        raise ProyectoInvalido("Tipo no válido.")
    x = db.get(Ticket if tipo == "ticket" else Tarea, item_id)
    if x is None:
        raise ProyectoInvalido("No existe.")
    ing = ingeniero_id or x.asignado_id
    for pl in db.scalars(select(PlanDiario).where(PlanDiario.tipo == tipo, PlanDiario.item_id == item_id,
                                                  PlanDiario.estado == "pendiente")):
        if pl.fecha == fecha:
            pl.avance_esperado = avance_esperado.strip()[:500] or pl.avance_esperado
            pl.ingeniero_id = ing
            return pl
        if pl.fecha < fecha:
            pl.estado = "cumplido" if _hecho(tipo, x) else "incumplido"
        else:
            pl.estado = "replaneado"
        pl.evaluado_en, pl.evaluado_por = utcnow(), u.id
    pl = PlanDiario(fecha=fecha, tipo=tipo, item_id=item_id, ingeniero_id=ing, avance_esperado=avance_esperado.strip()[:500],
                    daily_id=daily_id, acordado_por=u.id, nota="")
    db.add(pl)
    db.flush()
    return pl


def _items_activos(db: Session) -> list[tuple[str, object]]:
    ts = [("ticket", t) for t in db.scalars(select(Ticket).where(Ticket.estado.in_(TICKET_EN_CARGA))) if en_wip(t)]
    ta = [("tarea", t) for t in db.scalars(select(Tarea).where(Tarea.estado.in_(TAREA_ACTIVAS), Tarea.eliminado_en.is_(None),
                                                                Tarea.proyecto_id.in_(vivos())))]
    return ts + ta


def ref(tipo: str, x) -> str:
    return f"ONE-{x.id}" if tipo == "ticket" else f"TA-{x.id}"


def url(tipo: str, x) -> str:
    return f"/tickets/{x.id}" if tipo == "ticket" else f"/proyectos/{x.proyecto_id}?tarea={x.id}"


def semana(db: Session, d: date | None = None) -> dict:
    """Columnas por ingeniero con filas Demorados / Hoy / Esta semana; cada tarjeta una sola vez."""
    d = d or hoy()
    evaluar_planes(db, d)
    lu = lunes(d)
    vi = lu + timedelta(days=4)
    gente = ingenieros(db)
    ids = {g.id for g in gente}
    planes: dict[tuple[str, int], list[PlanDiario]] = {}
    for pl in db.scalars(select(PlanDiario).order_by(PlanDiario.fecha)):
        planes.setdefault((pl.tipo, pl.item_id), []).append(pl)
    cols = {g.id: {"u": g, "demorados": [], "hoy": [], "semana": [], "otros": [], "wip_tickets": 0, "wip_tareas": 0,
                   "vence_sin_plan": 0, "horas_hoy": 0.0, "horas_semana": 0.0} for g in gente}
    sin_asignar = []
    for tipo, x in _items_activos(db):
        ps = planes.get((tipo, x.id), [])
        plan_hoy = next((p for p in ps if p.fecha == d and p.estado == "pendiente"), None)
        plan_sem = next((p for p in ps if d < p.fecha <= vi and p.estado == "pendiente"), None)
        incumplidos = [p for p in ps if p.estado == "incumplido"]
        vencida = bool(x.fecha_entrega and x.fecha_entrega < d)
        etiquetas = (["Entrega vencida"] if vencida else []) + (["Pendiente de la daily"] if incumplidos else [])
        h = float((x.horas_estimadas if tipo == "ticket" else x.horas) or 0)
        tarjeta_ = {"tipo": tipo, "x": x, "ref": ref(tipo, x), "url": url(tipo, x), "etiquetas": etiquetas,
                    "plan_hoy": plan_hoy, "plan_sem": plan_sem, "incumplidos": incumplidos, "horas": h,
                    "proyecto": (x.proyecto if tipo == "tarea" else x.proyecto),
                    "bloqueo": (x.bloqueo if tipo == "tarea" else ("Esperando información" if x.estado == "info" else "")),
                    "vence_hoy_sin_plan": bool(x.fecha_entrega == d and not plan_hoy),
                    "entrega_hoy": x.fecha_entrega == d}
        col = cols.get(x.asignado_id)
        if col is None:
            if not x.asignado_id or x.asignado_id not in ids:
                sin_asignar.append(tarjeta_)
            continue
        col["wip_tickets" if tipo == "ticket" else "wip_tareas"] += 1
        if etiquetas:
            if plan_hoy:
                tarjeta_["etiquetas"] = etiquetas + ["Se atiende hoy"]
                col["horas_hoy"] += h
            col["demorados"].append(tarjeta_)
        elif plan_hoy or tarjeta_["entrega_hoy"]:  # con entrega hoy ya es trabajo de hoy: no hace falta planearlo
            if tarjeta_["vence_hoy_sin_plan"]:
                col["vence_sin_plan"] += 1  # GuardIA lo menciona en la daily
            col["hoy"].append(tarjeta_)
            col["horas_hoy"] += h
        elif plan_sem or (x.fecha_entrega and d <= x.fecha_entrega <= vi):
            col["semana"].append(tarjeta_)
            col["horas_semana"] += h
        else:
            col["otros"].append(tarjeta_)
    for c in cols.values():
        c["semana"].sort(key=lambda t: (not t["vence_hoy_sin_plan"], (t["plan_sem"].fecha if t["plan_sem"] else t["x"].fecha_entrega) or vi))
        cap = float(c["u"].horas_dia or 4)
        c["capacidad_hoy"] = cap
        c["plan_hoy_n"] = len(c["hoy"]) + sum(1 for t in c["demorados"] if t["plan_hoy"])
        c["wip"] = c["wip_tickets"] + c["wip_tareas"]
    return {"dia": d, "lunes": lu, "viernes": vi, "columnas": list(cols.values()), "sin_asignar": sin_asignar}


# ---------------------------------------------------------------- informe de progreso

def informe(db: Session, desde: date, hasta: date) -> dict:
    ini, fin = datetime.combine(desde, datetime.min.time()), datetime.combine(hasta, datetime.max.time())
    proys = list(db.scalars(select(Proyecto).where(Proyecto.eliminado_en.is_(None)).order_by(Proyecto.etapa, Proyecto.nombre)))
    filas = []
    for p in proys:
        if p.etapa == "cerrado" and p.cerrado_en and p.cerrado_en < ini:
            continue
        ev = [e for e in db.scalars(select(ProyectoEvento).where(ProyectoEvento.proyecto_id == p.id,
                                                                  ProyectoEvento.en >= ini, ProyectoEvento.en <= fin)
                                     .order_by(ProyectoEvento.en))]
        sprints = []
        for s in p.sprints:
            ts = [t for t in p.tareas if t.sprint_id == s.id]
            h = sum(1 for t in ts if t.estado == "hecho")
            sprints.append({"s": s, "total": len(ts), "hechas": h, "pct": round(h / len(ts) * 100) if ts else 0})
        entregas = [{"e": e, "prevista_en_periodo": bool(e.fecha_prevista and desde <= e.fecha_prevista <= hasta),
                     "implementada_en_periodo": bool(e.implementada_en and ini <= e.implementada_en <= fin)} for e in p.entregas]
        espera = None
        if p.etapa in ("qa", "vobo", "implementacion") or (p.etapa != "cerrado" and faltantes(db, p)):
            espera = {"qa": "Espera QA", "vobo": "Espera VoBo firmado", "implementacion": "Espera evidencia de implementación"}.get(
                p.etapa, "Espera evidencia para cambiar de fase")
        filas.append({"p": p, "avance": avance(p), "salud": salud(p, hasta if hasta < hoy() else None),
                      "sprints": sprints, "entregas": entregas, "eventos": ev, "faltan": faltantes(db, p) if p.etapa != "cerrado" else [],
                      "fechas": [e for e in ev if e.tipo == "fecha"], "regresos": [e for e in ev if e.tipo == "regreso"],
                      "bloqueos": [t for t in p.tareas if t.bloqueo and t.estado != "hecho"], "espera": espera})
    demorados = []
    for pl in db.scalars(select(PlanDiario).where(PlanDiario.estado == "incumplido", PlanDiario.fecha >= desde,
                                                  PlanDiario.fecha <= hasta).order_by(PlanDiario.fecha)):
        x = db.get(Ticket if pl.tipo == "ticket" else Tarea, pl.item_id)
        if x:
            demorados.append({"pl": pl, "x": x, "ref": ref(pl.tipo, x), "url": url(pl.tipo, x), "hecho": _hecho(pl.tipo, x)})
    return {"desde": desde, "hasta": hasta, "filas": filas, "demorados": demorados, "carga": semana(db)["columnas"]}
