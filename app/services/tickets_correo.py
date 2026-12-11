"""Correos de GuardIA Ticket: quién se entera de qué y con un texto claro de lo que se necesita.

Cada evento produce uno o varios avisos (destinatarios, asunto, cuerpo, botón). No se avisa a quien hizo la acción,
salvo la confirmación de ticket recibido a quien lo levantó.
Los usuarios entran con su correo, así que el destinatario es siempre Usuario.email.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import TICKET_CIERRES, TICKET_IMPACTOS, TICKET_TIPOS, Ticket, Usuario, utcnow
from . import accesos, correo

log = logging.getLogger("bitacora.tickets.correo")
PIE = ("Para responder o adjuntar archivos usa el botón: las respuestas a este correo no llegan al ticket. "
       "GuardIA OneCore · Soporte")


def _tipos(db):
    from .tickets import tipos
    return tipos(db, True) or TICKET_TIPOS


def _impactos(db):
    from .tickets import impactos
    return impactos(db, True) or TICKET_IMPACTOS


def _cierres(db):
    from .tickets import cierres
    return cierres(db, True)


def _hora(dt) -> str:
    return (dt - timedelta(hours=6)).strftime("%d/%m/%Y %H:%M") if dt else "—"


def _ok(u: Usuario | None, actor: Usuario | None) -> bool:
    return bool(u and u.activo and u.recibe_correos and u.email and (actor is None or u.id != actor.id))


def personas_triage(db: Session) -> list[Usuario]:
    """Quien clasifica tickets y no apagó el aviso de «nuevo ticket por clasificar» (Configurar › Usuarios)."""
    us = db.scalars(select(Usuario).where(Usuario.activo.is_(True), Usuario.avisos_triage.is_not(False))).all()
    return [u for u in us if accesos.puede(u, "tickets-triage")]


def _fecha(d) -> str:
    return d.strftime("%d/%m/%Y") if d else "—"


ETAPAS_TEXTO = {
    "pendiente": "Está en la fila de atención; el equipo lo planeará pronto.",
    "planeado": "Ya está planeado.",
    "en_curso": "El ingeniero ya está trabajando en él.",
    "revision": "Ya está resuelto y te toca revisarlo: acéptalo o regrésalo con el motivo.",
    "info": "Está en pausa: se necesita información (revisa el ticket).",
    "cerrado": "Quedó resuelto.",
}


def avisos(db: Session, evento: str, t: Ticket, actor: Usuario | None, **x) -> list[tuple[list[str], str, str, str]]:
    """Regresa [(correos, asunto, cuerpo, texto del botón)].

    Todo lo que se le avisa a quien levantó el ticket se copia a su jefe directo y a los correos extra del ticket."""
    from ..models import TICKET_ESTADOS
    out = []
    donde = " › ".join(p for p in (t.producto, t.menu, t.pantalla) if p)
    ficha = (f"Ticket: {t.folio} · {t.titulo}\nDónde: {donde or '—'}\n"
             f"Tipo: {_tipos(db).get(t.tipo, t.tipo)} · {_impactos(db).get(t.impacto, t.impacto)}"
             + (f"\nCliente: {t.cliente}" if t.cliente else ""))
    plan = ""
    if t.fecha_entrega or t.asignado:
        plan = (f"\nIngeniero: {t.asignado.nombre if t.asignado else 'por asignar'}"
                + (f"\nFecha de entrega: {_fecha(t.fecha_entrega)}" if t.fecha_entrega else ""))

    def a(usuarios, asunto, cuerpo, boton="Abrir el ticket", al_actor=False, interesados=False):
        correos = [u.email.lower() for u in usuarios if _ok(u, None if al_actor else actor)]
        if interesados:  # copia al jefe directo de quien levantó y a los correos extra del ticket
            jefe = t.autor.jefe if t.autor else None
            if _ok(jefe, actor):
                correos.append(jefe.email.lower())
            correos += [c for c in (t.cc or []) if not actor or c.lower() != (actor.email or "").lower()]
        correos = list(dict.fromkeys(correos))
        if correos:
            out.append((correos, asunto, cuerpo, boton))

    if evento == "nuevo":
        falt = ""
        if t.faltantes:
            from .tickets import CAMPOS_REQ
            falt = ("\nSe levantó sin: " + ", ".join(CAMPOS_REQ.get(f, f).lower() for f in t.faltantes)
                    + ". Si lo consigues, agrégalo en el ticket: acelera la atención.")
        a([t.autor], f"{t.folio} recibido: {t.titulo}",
          f"{t.autor.nombre} levantó un ticket y ya lo recibimos.\n{ficha}{falt}\n"
          "Qué sigue: soporte le asigna prioridad, lo planea con fecha de entrega e ingeniero, y avisamos en cada etapa.",
          "Ver el ticket", al_actor=True, interesados=True)
        a([u for u in personas_triage(db) if u.id != t.creado_por], f"Nuevo ticket por clasificar: {t.folio}",
          f"{t.autor.nombre} levantó un ticket.\n{ficha}\n"
          + ("GuardIA no pudo revisarlo al levantarlo." if t.validacion == "sin_ia" else
             ("Se levantó con datos faltantes." if t.validacion == "incompleto" else "GuardIA lo revisó y está completo.")),
          "Clasificar")
    elif evento == "triage":
        if t.asignado:
            a([t.asignado], f"{t.folio} ({t.prioridad}) te fue asignado",
              f"Te asignaron un ticket {t.prioridad}. Atender antes de: {_hora(t.sla_vence)}.\n{ficha}", "Atender el ticket")
        a([t.autor], f"{t.folio}: etapa Pendiente · prioridad {t.prioridad}",
          f"El ticket ya fue clasificado.\n{ficha}\nPrioridad: {t.prioridad}"
          + (f"\nResponsable: {t.asignado.nombre}" if t.asignado else "")
          + f"\nTiempo objetivo de atención: antes de {_hora(t.sla_vence)}.", "Ver el ticket", interesados=True)
    elif evento == "etapa":
        etapa = TICKET_ESTADOS.get(t.estado, t.estado)
        cuerpo = f"El ticket pasó a la etapa «{etapa}». {ETAPAS_TEXTO.get(t.estado, '')}\n{ficha}{plan}"
        if t.estado == "planeado" and t.asignado and t.asignado.id != (actor.id if actor else None):
            a([t.asignado], f"{t.folio}: planeado para ti · entrega {_fecha(t.fecha_entrega)}",
              f"{actor.nombre if actor else 'Soporte'} te planeó este ticket: {float(t.horas_estimadas or 0):g} h estimadas, "
              f"entrega {_fecha(t.fecha_entrega)}.\n{ficha}", "Ver el ticket")
        a([t.autor], f"{t.folio}: etapa {etapa}", cuerpo, "Ver el ticket", interesados=True)
    elif evento == "pedir_info":
        a([t.autor], f"Acción requerida · {t.folio}: necesitamos información",
          f"Para seguir con el ticket «{t.titulo}», {actor.nombre} necesita:\n- {x.get('pregunta', '').strip()}\n"
          "Responde en el ticket (puedes adjuntar archivos). Mientras no haya respuesta, el ticket queda en pausa "
          "(etapa «Esperando información»).", "Responder en el ticket", interesados=True)
    elif evento == "respuesta":
        a([t.asignado], f"{t.folio}: el usuario respondió",
          f"{actor.nombre} respondió en «{t.titulo}»:\n{x.get('texto', '')[:1500]}\nEl ticket regresó a atención.", "Ver respuesta")
    elif evento == "comentario":
        pass  # los comentarios no mandan correo: solo los cambios de estatus (se ven en la conversación del ticket)
    elif evento == "cerrado":
        r = t.resolucion or {}
        a([t.autor], f"{t.folio}: etapa Cerrado · resuelto",
          f"El ticket quedó resuelto.\n{ficha}{plan}\nCómo: {_cierres(db).get(r.get('tipo'), r.get('tipo', ''))}\n"
          f"Solución: {r.get('solucion', '')}\nSi vuelve a pasar, entra al ticket y usa «Reabrir».", "Ver la solución",
          interesados=True)
    elif evento == "revision":
        r = t.resolucion or {}
        a([t.autor], f"Acción requerida · {t.folio} resuelto: revísalo",
          f"{r.get('por_nombre', 'El ingeniero')} resolvió el ticket y ahora te toca revisarlo.\n{ficha}\n"
          f"Cómo: {_cierres(db).get(r.get('tipo'), r.get('tipo', ''))}\nSolución: {r.get('solucion', '')}\n"
          "Entra al ticket y elige «Aceptar y cerrar» si quedó resuelto, o «No está resuelto» con el motivo para que "
          "regrese al ingeniero.", "Revisar el ticket", interesados=True)
    elif evento == "vobo":
        a([t.asignado], f"{t.folio}: etapa V°B° cliente",
          f"{actor.nombre} indicó que «{t.titulo}» espera la aprobación del cliente:\n{x.get('nota', '')}\n"
          "Si el cliente lo rechaza, regresará a En curso.", "Ver el ticket")
    elif evento == "rechazado":
        a([t.asignado], f"{t.folio}: regresó a En curso",
          f"{actor.nombre} revisó «{t.titulo}» y no lo dio por resuelto:\n{x.get('motivo', '')}\nEl ticket regresó a En curso.",
          "Ver el ticket")
        if actor and actor.id != t.creado_por:
            a([t.autor], f"{t.folio}: etapa En curso",
              f"{actor.nombre} regresó el ticket a «En curso» desde revisión:\n{x.get('motivo', '')}\n{ficha}",
              "Ver el ticket", interesados=True)
    elif evento == "aceptado":
        a([t.asignado], f"{t.folio}: solución aceptada · cerrado",
          f"{actor.nombre} aceptó la solución de «{t.titulo}». El ticket quedó cerrado.", "Ver el ticket")
        if actor and actor.id != t.creado_por:
            r = t.resolucion or {}
            a([t.autor], f"{t.folio}: etapa Cerrado · resuelto",
              f"{actor.nombre} cerró el ticket en tu lugar. Motivo: {x.get('comentario', '')}\n{ficha}\n"
              f"Solución: {r.get('solucion', '')}\nSi no quedó resuelto, entra al ticket y usa «Reabrir».",
              "Ver la solución", interesados=True)
    elif evento == "proyecto":
        from . import parametros
        from ..models import Proyecto
        p = db.get(Proyecto, x.get("proyecto_id")) if x.get("proyecto_id") else None
        if p:
            base = get_settings().base_url.rstrip("/")
            ligap = f"{base}/proyectos/{p.id}"
            a([t.autor], f"{t.folio}: pasó a proyecto · etapa Cerrado",
              f"Tu ticket se convirtió en trabajo de proyecto y se cerró en soporte; el seguimiento continúa en el proyecto "
              f"PR-{p.id} «{p.nombre}».\n{ficha}\nLo pasó: {actor.nombre if actor else 'Soporte'}.\n"
              "El responsable del proyecto te dará seguimiento; si necesitas algo, escríbelo en el ticket.",
              "Ver el ticket", al_actor=True, interesados=True)
            pms = parametros.pm_proyectos(db)
            if p.responsable and p.responsable not in pms:
                pms.append(p.responsable)
            correos = list(dict.fromkeys(u.email.lower() for u in pms
                                         if u.activo and u.email and (not actor or u.id != actor.id)))
            if correos:
                out.append((correos, f"{t.folio} pasó a proyecto: PR-{p.id} {p.nombre}",
                            f"{actor.nombre if actor else 'Soporte'} pasó el ticket {t.folio} a "
                            f"{'un proyecto nuevo' if x.get('nuevo') else 'el proyecto'} PR-{p.id} «{p.nombre}». "
                            f"El ticket quedó cerrado en soporte y su seguimiento es en el proyecto.\n{ficha}{plan}\n"
                            f"Levantó: {t.autor.nombre if t.autor else '—'}\n"
                            + ("Siguiente paso: completar objetivo, alcance, responsable y fechas del proyecto."
                               if x.get("nuevo") else "Siguiente paso: planear el trabajo como tareas del proyecto."),
                            "Abrir el proyecto", ligap))
    elif evento == "reabierto":
        a([t.asignado], f"{t.folio} reabierto", f"{actor.nombre} reabrió «{t.titulo}»: {x.get('motivo', '')}", "Ver el ticket")
        a([t.autor], f"{t.folio}: reabierto", f"{actor.nombre} reabrió el ticket: {x.get('motivo', '')}\n{ficha}",
          "Ver el ticket", interesados=True)
    return out


def enviar(db: Session, evento: str, t: Ticket, actor: Usuario | None, **x) -> int:
    """Envía los avisos del evento; un correo fallido no afecta al ticket. Regresa cuántos se enviaron."""
    enlace = f"{get_settings().base_url.rstrip('/')}/tickets/{t.id}"
    n = 0
    for item in avisos(db, evento, t, actor, **x):
        correos, asunto, cuerpo, boton = item[:4]
        try:
            correo.enviar(correos, asunto, cuerpo, item[4] if len(item) > 4 else enlace, boton=boton, pie=PIE, titulo="Soporte")
            n += 1
        except Exception as e:  # noqa: BLE001
            log.warning("No se pudo avisar (%s) de %s a %s: %s", evento, t.folio, correos, e)
    return n


def en_fondo(evento: str, tid: int, actor_id: int | None, **x) -> None:
    from ..db import SessionLocal
    with SessionLocal() as db:
        t = db.get(Ticket, tid)
        if t:
            enviar(db, evento, t, db.get(Usuario, actor_id) if actor_id else None, **x)


def recordar_revision(db: Session, actor: Usuario | None) -> int:
    """«Recordar revisión»: a cada persona que levantó tickets resueltos sin revisar, y a su jefe directo, una tabla con
    ticket, descripción, días desde que se resolvió, ingeniero y liga. Regresa cuántos correos salieron."""
    from .tickets import dias_en_revision
    base = get_settings().base_url.rstrip("/")
    tickets = list(db.scalars(select(Ticket).where(Ticket.estado.in_(("revision", "vobo"))).order_by(Ticket.id)))
    por_persona: dict[int, list[Ticket]] = {}
    for t in tickets:
        por_persona.setdefault(t.creado_por, []).append(t)
    por_jefe: dict[int, list[Ticket]] = {}
    for uid, ts in por_persona.items():
        u = db.get(Usuario, uid)
        if u and u.jefe_id:
            por_jefe.setdefault(u.jefe_id, []).extend(ts)

    def fila(t):
        return [t.folio + (" · V°B° cliente" if t.estado == "vobo" else ""),
                (t.titulo or t.descripcion or "")[:140] + (f" · {t.autor.nombre}" if t.autor else ""),
                dias_en_revision(t), (t.resolucion or {}).get("por_nombre") or (t.asignado.nombre if t.asignado else "—"),
                f"{base}/tickets/{t.id}"]

    columnas = ["Ticket", "Descripción", "Días desde que se resolvió", "Ingeniero que lo resolvió", "Liga"]
    n = 0
    for uid, ts in list(por_persona.items()) + [(j, ts) for j, ts in por_jefe.items()]:
        u = db.get(Usuario, uid)
        if not (u and u.activo and u.email):
            continue
        propio = uid in por_persona and ts is por_persona[uid]
        ts = sorted(ts, key=lambda t: -dias_en_revision(t))
        cuerpo = ((f"Tienes {len(ts)} ticket(s) ya resueltos esperando tu revisión. Entra a cada uno y elige «Aceptar y "
                   "cerrar» o «No está resuelto» con el motivo.") if propio else
                  (f"Tu equipo tiene {len(ts)} ticket(s) ya resueltos que esperan la revisión de quien los levantó. "
                   "Ayúdanos a que los revisen."))
        try:
            correo.enviar([u.email], f"Recordatorio: {len(ts)} ticket(s) resueltos por revisar", cuerpo, f"{base}/tickets?tab=revision",
                          boton="Ver mis tickets", pie=PIE, titulo="Soporte",
                          tabla={"columnas": columnas, "filas": [fila(t) for t in ts], "enlace": 4})
            n += 1
        except Exception as e:  # noqa: BLE001
            log.warning("No se pudo enviar el recordatorio de revisión a %s: %s", u.email, e)
    return n


def recordar_info(db: Session, actor: Usuario | None) -> int:
    """«Recordar información»: a cada persona que levantó tickets en «Esperando información», y a su jefe directo, una tabla
    con el ticket, lo que se le pidió, los días que lleva esperando, el ingeniero y la liga. Regresa cuántos correos salieron."""
    from ..models import TicketComentario
    base = get_settings().base_url.rstrip("/")
    tickets = list(db.scalars(select(Ticket).where(Ticket.estado == "info").order_by(Ticket.id)))

    def pedido(t):
        return db.scalar(select(TicketComentario).where(TicketComentario.ticket_id == t.id, TicketComentario.tipo == "pedir_info")
                         .order_by(TicketComentario.id.desc()).limit(1))

    info = {}
    for t in tickets:
        c = pedido(t)
        desde = c.creado if c else t.actualizado
        info[t.id] = ((c.texto if c else "")[:220], max(0, (utcnow() - desde).days) if desde else 0,
                      c.autor.nombre if c and c.autor else (t.asignado.nombre if t.asignado else "—"))
    por_persona: dict[int, list[Ticket]] = {}
    for t in tickets:
        por_persona.setdefault(t.creado_por, []).append(t)
    por_jefe: dict[int, list[Ticket]] = {}
    for uid, ts in por_persona.items():
        u = db.get(Usuario, uid)
        if u and u.jefe_id:
            por_jefe.setdefault(u.jefe_id, []).extend(ts)

    def fila(t):
        q, dias, quien = info[t.id]
        return [t.folio, (t.titulo or "")[:120] + (f" · {t.autor.nombre}" if t.autor else ""), q or "—", dias, quien,
                f"{base}/tickets/{t.id}"]

    columnas = ["Ticket", "Descripción", "Qué se necesita", "Días esperando", "Lo pidió", "Liga"]
    n = 0
    for uid, ts in list(por_persona.items()) + [(j, ts) for j, ts in por_jefe.items()]:
        u = db.get(Usuario, uid)
        if not (u and u.activo and u.email):
            continue
        propio = uid in por_persona and ts is por_persona[uid]
        ts = sorted(ts, key=lambda t: -info[t.id][1])
        cuerpo = ((f"Tienes {len(ts)} ticket(s) detenidos porque soporte necesita información tuya. Entra a cada uno y "
                   "responde en la conversación: al contestar, el ticket regresa a su flujo.") if propio else
                  (f"Tu equipo tiene {len(ts)} ticket(s) detenidos esperando información de quien los levantó. "
                   "Ayúdanos a que respondan para poder avanzar."))
        try:
            correo.enviar([u.email], f"Recordatorio: {len(ts)} ticket(s) esperan tu información", cuerpo, f"{base}/tickets",
                          boton="Ver mis tickets", pie=PIE, titulo="Soporte",
                          tabla={"columnas": columnas, "filas": [fila(t) for t in ts], "enlace": 5})
            n += 1
        except Exception as e:  # noqa: BLE001
            log.warning("No se pudo enviar el recordatorio de información a %s: %s", u.email, e)
    return n
