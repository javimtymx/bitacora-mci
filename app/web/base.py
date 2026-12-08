"""Utilidades comunes de la capa web: sesión, permisos, plantillas y mensajes."""
from __future__ import annotations
from datetime import date

from pydantic_core import core_schema

import html
import re
from pathlib import Path

import bcrypt
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Compromiso, Usuario, utcnow
from ..services import util

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


def md(texto: str | None) -> Markup:
    """Markdown mínimo y seguro: títulos, listas, negritas y párrafos."""
    if not texto:
        return Markup("")
    out, lista = [], False
    for linea in texto.splitlines():
        s = html.escape(linea.strip())
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        if s.startswith(("- ", "* ")):
            if not lista:
                out.append("<ul>")
                lista = True
            out.append(f"<li>{s[2:]}</li>")
            continue
        if lista:
            out.append("</ul>")
            lista = False
        if not s:
            continue
        m = re.match(r"^(#{1,3})\s+(.*)", s)
        if m:
            n = len(m.group(1)) + 1
            out.append(f"<h{n}>{m.group(2)}</h{n}>")
        else:
            out.append(f"<p>{s}</p>")
    if lista:
        out.append("</ul>")
    return Markup("".join(out))


def valor(v, unidad: str = "", dec: int = 1, signo: bool = False) -> str:
    """Número con su unidad: 21% · 9 mejoras · 99.968% · meta sin ceros de más."""
    if v is None:
        return "—"
    v = float(v)
    txt = f"{v:+,.{dec}f}" if signo else f"{v:,.{dec}f}"
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    if signo and txt in ("+0", "-0"):
        txt = "0"
    if not unidad:
        return txt
    return f"{txt}{unidad}" if unidad.startswith("%") else f"{txt} {unidad}"


from ..services import accesos  # noqa: E402

def _meta_partes(v, unidad: str = "", dec: int = 1) -> tuple[str, str]:
    """Separa la cifra de la descripción de la unidad para mostrarlas en dos renglones."""
    if v is None:
        return "—", ""
    u = (unidad or "").strip()
    num = valor(v, "", dec)
    if u.startswith("%"):
        return num + "%", u[1:].strip()
    return num, u


def _hora_local(dt) -> str:
    """Las fechas se guardan en UTC; se muestran en hora de Ciudad de México (UTC-6, sin horario de verano)."""
    from datetime import timedelta as _td
    return (dt - _td(hours=6)).strftime("%d/%m/%Y %H:%M") if dt else "—"


def _legible(texto: str) -> dict:
    """Un compromiso largo en algo que se lee: un título corto y el detalle en párrafos, con las enumeraciones
    «(1) … (2) …» como lista y las etiquetas («Subtareas:», «Dependencia:») resaltadas. No quita nada del texto."""
    t = " ".join((texto or "").split())
    if len(t) <= 180:
        return {"titulo": t, "bloques": []}
    corte = None
    i = t.find(": ")
    if 20 <= i <= 200:
        corte = i
    else:
        m = re.search(r"[.;] (?=[A-ZÁÉÍÓÚÑ(])", t)
        if m and 20 <= m.start() <= 200:
            corte = m.start()
    titulo = t[:corte] if corte else t[:160].rsplit(" ", 1)[0] + "…"
    bloques = []

    def parrafos(txt: str):
        for o in re.split(r"(?<=[.])\s+(?=[A-ZÁÉÍÓÚÑ¿])", txt.strip()):
            o = o.strip()
            if not o:
                continue
            m2 = re.match(r"^([A-ZÁÉÍÓÚÑ][\wáéíóúñ ]{2,28}):\s*(.*)$", o)
            bloques.append({"tipo": "p", "etq": m2.group(1) if m2 else "", "txt": m2.group(2) if m2 else o})

    partes = re.split(r"\((\d{1,2})\)\s+", t)
    if len(partes) >= 5:  # al menos dos elementos numerados
        parrafos(partes[0])
        items, resto = [], ""
        for n in range(1, len(partes), 2):
            it = partes[n + 1].strip()
            if n + 2 >= len(partes):  # el último: lo que sigue después del primer punto es otro párrafo
                m3 = re.search(r"(?<=[.])\s+(?=[A-ZÁÉÍÓÚÑ])", it)
                if m3:
                    it, resto = it[:m3.start()], it[m3.end():]
            items.append(it.rstrip(";").strip())
        bloques.append({"tipo": "ol", "items": items})
        parrafos(resto)
    else:
        parrafos(t)
    return {"titulo": titulo, "bloques": bloques}


def _tamano(n: int) -> str:
    n = n or 0
    return f"{n} B" if n < 1024 else (f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB")


def _evid_json(e) -> dict:
    """Datos de una evidencia para el visor (sin la ruta del archivo)."""
    return {"id": e.id, "nombre": e.nombre, "tipo": e.tipo or "", "fecha": _hora_local(e.creado),
            "autor": e.autor.nombre if e.autor else "", "tam": _tamano(e.bytes)}


def _nota_json(n) -> dict:
    return {"fecha": _hora_local(n.creado), "autor": n.usuario.nombre if n.usuario else "", "texto": n.texto,
            "avance": n.avance}


def _con_imagenes(texto) -> Markup:
    """Texto de ticket con las imágenes pegadas en línea. Todo se escapa; solo el código ![..](/tickets-img/N) se vuelve <img>."""
    from ..services.tickets import RE_IMG
    seguro = str(escape(texto or ""))
    import re as _re
    linea = _re.compile(r"\n?" + RE_IMG.pattern + r"[ \t]*\n{0,2}")
    return Markup(linea.sub(lambda m: f'<a class="tk-img" href="/{m.group(2)}/{m.group(3)}" target="_blank" rel="noopener">'
                                       f'<img src="/{m.group(2)}/{m.group(3)}" alt="{m.group(1) or "imagen"}" loading="lazy"></a>', seguro))


def _sin_imagenes(texto) -> str:
    from ..services.tickets import RE_IMG
    return RE_IMG.sub("[imagen]", texto or "")


TEMPLATES.env.filters["con_imagenes"] = _con_imagenes
TEMPLATES.env.filters["sin_imagenes"] = _sin_imagenes
TEMPLATES.env.filters["evid_json"] = _evid_json
TEMPLATES.env.filters["nota_json"] = _nota_json
from .graficas import corto as _corto  # noqa: E402
TEMPLATES.env.filters["corto"] = _corto
from ..models import TIPOS_OPORTUNIDAD as _TIPOS_OP  # noqa: E402
TEMPLATES.env.globals.update(tipos_oportunidad=_TIPOS_OP, fmt_fecha=util.fmt_fecha, fmt_dia=util.fmt_dia, dias_desde=util.dias_desde,
                             num_semana=util.num_semana, md=md, valor=valor, menu_lateral=accesos.menu_lateral,
                             puede_menu=accesos.puede,
                             hora_local=_hora_local, tamano=_tamano, legible=_legible,
                             meta_partes=lambda v, unidad="", dec=1: _meta_partes(v, unidad, dec),
                             guardia=Markup('Guard<span class="gia" title="Inteligencia Artificial">IA</span> OneCore'))


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=12)).decode()


def check_password(pw: str, h: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), h.encode())
    except ValueError:
        return False


class NoAutenticado(Exception):
    pass


class Redirigir(Exception):
    def __init__(self, url: str):
        self.url = url


def usuario_actual(request: Request, db: Session = Depends(get_db)) -> Usuario:
    uid = request.session.get("uid")
    u = db.get(Usuario, uid) if uid else None
    if not u or not u.activo:
        request.session.clear()
        raise NoAutenticado()
    clave = accesos.menu_de_ruta(request.url.path)
    if clave and not accesos.puede(u, clave):
        if request.url.path == "/" and request.method == "GET":
            raise Redirigir(accesos.primera_pagina(u))
        raise HTTPException(403, "No tienes acceso a esta sección. Pídelo a Dirección.")
    return u


def requiere_lider(u: Usuario = Depends(usuario_actual)) -> Usuario:
    if not u.es_lider:
        raise HTTPException(403, "Necesitas rol de líder o Dirección.")
    return u


def requiere_direccion(u: Usuario = Depends(usuario_actual)) -> Usuario:
    if not u.es_direccion:
        raise HTTPException(403, "Solo Dirección puede hacer esto.")
    return u


def puede_actuar(u: Usuario, c: Compromiso) -> bool:
    if u.es_direccion or c.responsable_id == u.id or c.autor_id == u.id:
        return True
    return u.rol == "lider" and u.area_id == c.area_id


def flash(request: Request, texto: str, tipo: str = "ok") -> None:
    request.session.setdefault("flash", []).append({"t": texto, "k": tipo})


def render(request: Request, plantilla: str, u: Usuario | None, nav: str = "", **ctx):
    msgs = request.session.pop("flash", []) if "flash" in request.session else []
    if u is not None and u.rol == "admin" and "pend_elim" not in ctx:
        from sqlalchemy.orm import object_session
        from .archivo import pendientes
        ses = object_session(u)
        ctx["pend_elim"] = pendientes(ses) if ses is not None else 0
    return TEMPLATES.TemplateResponse(request, plantilla, {"u": u, "nav": nav, "flashes": msgs,
                                                           "hoy": util.hoy(), **ctx})


def ir(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def tocar_acceso(db: Session, u: Usuario) -> None:
    u.ultimo_acceso = utcnow()


# Los formularios HTML mandan "" cuando un select opcional queda en "Ninguna" o un número se deja vacío;
# estos tipos lo convierten en None en lugar de rechazar el formulario.
class _Opcional:
    tipo: type = int

    @classmethod
    def __get_pydantic_core_schema__(cls, origen, handler):
        return core_schema.no_info_before_validator_function(
            lambda v: None if isinstance(v, str) and not v.strip() else v,
            core_schema.nullable_schema(handler.generate_schema(cls.tipo)))


class OptInt(_Opcional):
    tipo = int


class OptFloat(_Opcional):
    tipo = float


class OptDate(_Opcional):
    tipo = date
