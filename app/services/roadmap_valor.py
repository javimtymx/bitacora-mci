"""Roadmap de valor (Innovación): del lienzo de propuesta de valor de TODOS los clusters a sprints de valor.

1. Lienzo maestro — toma cada componente de todas las propuestas de valor (trabajos, frustraciones, alegrías,
   productos y servicios, aliviadores, creadores) y lo consolida en su propio bloque: lo que es lo mismo dicho con
   otras palabras se fusiona (GuardIA, por lotes y reanudable) y conserva su evidencia (clientes, fuentes, citas,
   clusters). Los clusters sin propuesta entran con una extracción ligera del perfil (marcada como hipótesis).
2. Encaje y oportunidad — cada elemento del cliente se califica: cubierto / a medias / hueco (según si hoy está
   resuelto), paridad (el competidor aparece en la evidencia) o diferenciador, y un puntaje de oportunidad al estilo
   Outcome-Driven Innovation: lo importante y mal resuelto sube; la amplitud (clientes, tipos de fuente, clusters), si
   frena ventas y si está ligado a una MCI lo empujan.
3. Backlog de épicas — las épicas de todas las propuestas se consolidan (las repetidas entre clusters se fusionan) y
   se ligan a los elementos maestros que atienden. Su valor es lo que alivian (cada elemento cuenta una vez).
4. Sprints de valor — combinaciones de épicas afines (comparten elementos, clusters o módulo) dentro de la capacidad
   de un sprint; las fundaciones (épicas que atienden varios clusters) siembran los sprints. Se ubican en
   Ahora / Siguiente / Después y GuardIA les pone nombre de resultado, indicador y carril.
5. Recalcular — un lienzo nuevo genera una propuesta (versión borrador) con lo que cambió contra lo vigente y por
   qué; la persona acepta todo o parte. Lo aprobado o convertido en proyecto queda fijo: nunca se recalcula.

GuardIA propone, la persona decide."""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..models import (
    CirculoInnovacion,
    Iniciativa,
    LienzoMaestro,
    Proyecto,
    RoadmapTarjeta,
    RoadmapVersion,
    Tarea,
    Usuario,
    Voto,
    utcnow,
)
from . import ia
from . import propuesta_valor as pvs
from .util import auditar

log = logging.getLogger("bitacora.roadmap")

BLOQUES = [  # (clave, nombre, lado, prefijo)
    ("trabajos", "Trabajos del cliente", "cliente", "T"),
    ("frustraciones", "Frustraciones", "cliente", "F"),
    ("alegrias", "Alegrías", "cliente", "A"),
    ("productos", "Productos y servicios", "onecore", "P"),
    ("aliviadores", "Aliviadores de frustraciones", "onecore", "AL"),
    ("creadores", "Creadores de alegrías", "onecore", "CR"),
]
NOMBRE_BLOQUE = {k: n for k, n, _l, _p in BLOQUES}
CLIENTE = ("trabajos", "frustraciones", "alegrias")
CARRILES = ["Smart Files", "SAFE", "Manifestación de Valor", "CIVA", "Activos Fijos", "Reconstrucción",
            "Plataforma y transversal"]
ETAPAS = (["insumos", "sin_propuesta"] + [k for k, *_ in BLOQUES] + ["epicas", "calcular", "roadmap"])
NOMBRE_ETAPA = {"insumos": "Reunir propuestas de valor", "sin_propuesta": "Clusters sin propuesta (extracción ligera)",
                "trabajos": "Consolidar trabajos", "frustraciones": "Consolidar frustraciones",
                "alegrias": "Consolidar alegrías", "productos": "Consolidar productos y servicios",
                "aliviadores": "Consolidar aliviadores", "creadores": "Consolidar creadores de alegrías",
                "epicas": "Consolidar épicas", "calcular": "Encaje y oportunidad", "roadmap": "Proponer sprints de valor"}
LOTE = 40                 # elementos por llamada al consolidar (modelo rápido)
LOTE_LIGERO = 8           # clusters sin propuesta por llamada (modelo rápido)
PARALELO = 4              # llamadas a GuardIA a la vez dentro de una etapa
MAX_SIN_PROPUESTA = 40
CAPACIDAD = 13            # puntos de esfuerzo por sprint (S=1, M=2, L=3, XL=5 por historia)
MAX_SPRINTS = 12
INTENTOS = 3
ESPERAS = (5, 20, 45)
LATIDO_VENCIDO = 90       # el latido se escribe cada 20 s: 90 s sin señal = el proceso murió
EST = {"S": 1, "M": 2, "L": 3, "XL": 5}
HORAS = {"S": 4, "M": 10, "L": 20, "XL": 40}
MOSCOW = {"must": 3.0, "should": 1.5, "could": 0.5, "wont": 0.0}
COB = {"si": 1.0, "parcial": 0.5, "no": 0.0}
FREC = {"alta": 1.0, "media": 0.8, "baja": 0.6}
ALEGRIA = {"requerida": 4, "esperada": 3, "deseada": 2.5, "inesperada": 2}
CLIENTE_EV = ("hallazgo", "objecion", "pendiente")


# ---------------------------------------------------------------- avance en vivo

_hilo = threading.local()  # el lienzo que se está calculando en este hilo (lo fija correr)


def reportar(texto: str, llamada: bool = False) -> None:
    """Deja dicho qué está haciendo GuardIA en este momento (lote, elementos) y da señal de vida. Se escribe en otra
    conexión para que se vea aunque la etapa siga en curso; si falla, el cálculo sigue igual."""
    lid = getattr(_hilo, "lid", None)
    if not lid:
        return
    try:
        from ..db import SessionLocal
        with SessionLocal() as s:
            valores = {"detalle": texto[:300], "latido": utcnow()}
            if llamada:
                valores["llamadas"] = LienzoMaestro.llamadas + 1
            s.execute(update(LienzoMaestro).where(LienzoMaestro.id == lid).values(**valores))
            s.commit()
    except Exception:  # noqa: BLE001
        log.debug("No se pudo reportar el avance del lienzo %s", lid, exc_info=True)


def en_paralelo(fn, tareas: list, aviso=None) -> list:
    """Corre fn(tarea) para cada tarea, PARALELO a la vez, y devuelve los resultados en el orden de las tareas.
    Los hilos heredan el lienzo para reportar avance; aviso(terminadas, total) se llama al terminar cada una."""
    if len(tareas) <= 1:
        return [fn(t) for t in tareas]
    lid = getattr(_hilo, "lid", None)

    def con_lienzo(t):
        _hilo.lid = lid
        try:
            return fn(t)
        finally:
            _hilo.lid = None

    out: list = [None] * len(tareas)
    with ThreadPoolExecutor(max_workers=min(PARALELO, len(tareas))) as ex:
        futuros = {ex.submit(con_lienzo, t): i for i, t in enumerate(tareas)}
        for hechas, f in enumerate(as_completed(futuros), 1):
            out[futuros[f]] = f.result()  # si una falla, la etapa entera se reintenta
            if aviso:
                aviso(hechas, len(tareas))
    return out


# ---------------------------------------------------------------- utilidades

def _carril(*textos: str) -> str:
    t = " ".join(x or "" for x in textos).lower()
    reglas = [("Smart Files", ("smart", "expediente", "documental", "files")),
              ("SAFE", ("safe", "pedimento", "prevalid", "validación de pedimento")),
              ("Manifestación de Valor", ("manifestaci", "mve", "valor en aduana")),
              ("CIVA", ("civa", "oea", "certificaci")),
              ("Activos Fijos", ("activo fijo", "activos fijos")),
              ("Reconstrucción", ("reconstruc", "anexo 24", "anexo 31", "descargo"))]
    for nombre, claves in reglas:
        if any(c in t for c in claves):
            return nombre
    return "Plataforma y transversal"


def ordenados(db: Session, modelo, *condiciones, orden=(), limite: int | None = None) -> list:
    """Filas ordenadas sin que MySQL ordene las columnas JSON grandes (eso agota su memoria de ordenamiento,
    error 1038): primero se ordenan solo los ids y luego se cargan las filas."""
    q = select(modelo.id).where(*condiciones).order_by(*orden)
    if limite:
        q = q.limit(limite)
    ids = list(db.scalars(q))
    if not ids:
        return []
    filas = {f.id: f for f in db.scalars(select(modelo).where(modelo.id.in_(ids)))}
    return [filas[i] for i in ids if i in filas]


def ultimo_lienzo(db: Session, listo: bool = False) -> LienzoMaestro | None:
    cond = [LienzoMaestro.estado == "listo"] if listo else []
    r = ordenados(db, LienzoMaestro, *cond, orden=(LienzoMaestro.version.desc(),), limite=1)
    return r[0] if r else None


def _votos(db: Session) -> dict[int, int]:
    return {i: int(p or 0) for i, p in db.execute(select(Voto.iniciativa_id, func.sum(Voto.puntos)).group_by(Voto.iniciativa_id))}


def _guardar(lz: LienzoMaestro, **campos) -> None:
    for k, v in campos.items():
        setattr(lz, k, v)
        if k in ("progreso", "insumos", "bloques", "epicas"):
            flag_modified(lz, k)


def _prog(lz: LienzoMaestro) -> dict:
    return dict(lz.progreso or {})


# ---------------------------------------------------------------- 1. insumos (sin IA)

def etapa_insumos(db: Session, lz: LienzoMaestro) -> None:
    votos = _votos(db)
    raw: dict[str, list] = {k: [] for k, *_ in BLOQUES}
    raw_ep: list[dict] = []
    difs: list[dict] = []
    hips: list[dict] = []
    usadas, sin_pv = [], []
    inis = list(db.scalars(select(Iniciativa).where(Iniciativa.decision != "descartar")))
    cid = db.scalar(select(CirculoInnovacion.id).order_by(CirculoInnovacion.id.desc()).limit(1))
    ultimo_c = db.get(CirculoInnovacion, cid) if cid else None
    for ini in inis:
        pv = pvs.ultima(db, ini)
        p = (pv.perfil or {}) if pv else {}
        if not pv or not (p.get("trabajos") or p.get("frustraciones") or p.get("alegrias")):
            if ultimo_c and ini.circulo_id == ultimo_c.id:
                sin_pv.append(ini.id)
            continue
        usadas.append({"pv": pv.id, "ini": ini.id, "version": pv.version})
        evm = {e["c"]: e for e in (pv.evidencia or [])}
        base = {"ini": ini.id, "cluster": ini.titulo[:120], "mci": ini.mci_id, "votos": votos.get(ini.id, 0)}
        pref = f"pv{pv.id}:"

        def ev(codigos, cita=""):
            out = []
            for c in codigos or []:
                e = evm.get(c)
                if e:
                    out.append({"c": c, "tipo": e.get("tipo", ""), "origen": e.get("origen", "")[:100],
                                "cita": (e.get("cita") or cita or "")[:200], "url": e.get("url", "")})
            return out

        for x in p.get("trabajos", []):
            raw["trabajos"].append({**base, "k": pref + x["id"], "texto": x["texto"], "importancia": x.get("importancia", 3),
                                    "tipo": x.get("tipo", "funcional"), "resuelto": x.get("resuelto", "no"),
                                    "ev": ev(x.get("evidencia"), x.get("cita")), "hipotesis": bool(x.get("hipotesis"))})
        for x in p.get("frustraciones", []):
            raw["frustraciones"].append({**base, "k": pref + x["id"], "texto": x["texto"], "severidad": x.get("severidad", 3),
                                         "frecuencia": x.get("frecuencia", "media"), "resuelto": x.get("resuelto", "no"),
                                         "ev": ev(x.get("evidencia"), x.get("cita")), "hipotesis": bool(x.get("hipotesis"))})
        for x in p.get("alegrias", []):
            raw["alegrias"].append({**base, "k": pref + x["id"], "texto": x["texto"], "tipo": x.get("tipo", "esperada"),
                                    "resuelto": x.get("resuelto", "no"), "ev": ev(x.get("evidencia"), x.get("cita")),
                                    "hipotesis": bool(x.get("hipotesis"))})
        m = pv.mapa or {}
        mods = {x["id"]: x.get("modulo", "") for x in m.get("productos", [])}
        for x in m.get("productos", []):
            raw["productos"].append({**base, "k": pref + x["id"], "texto": f"{x['nombre']} — {x.get('descripcion', '')}"[:300],
                                     "modulo": x.get("modulo", ""), "tipo": x.get("tipo", "funcion")})
        for x in m.get("aliviadores", []):
            raw["aliviadores"].append({**base, "k": pref + x["id"], "texto": x["texto"], "refs": [pref + r for r in x.get("alivia", [])],
                                       "modulo": mods.get(x.get("producto"), "")})
        for x in m.get("creadores", []):
            raw["creadores"].append({**base, "k": pref + x["id"], "texto": x["texto"], "refs": [pref + r for r in x.get("crea", [])],
                                     "modulo": mods.get(x.get("producto"), "")})
        if m.get("diferenciador"):
            difs.append({**base, "texto": m["diferenciador"][:500]})
        for h in m.get("hipotesis", []):
            hips.append({**base, **h})
        funcs = {f["id"]: f for f in (pv.epicas or {}).get("funciones", [])}
        for e in (pv.epicas or {}).get("epicas", []):
            hs = e.get("historias") or []
            esf = sum(EST.get(h.get("estimacion", "M"), 2) for h in hs) or {"must": 5, "should": 4, "could": 3}.get(e.get("prioridad"), 4)
            modulo = next((mods.get(funcs[f].get("producto"), "") for f in e.get("funciones", []) if f in funcs and funcs[f].get("producto")), "")
            raw_ep.append({**base, "k": pref + e["id"], "texto": f"{e['nombre']} — {e.get('objetivo', '')}"[:300],
                           "nombre": e["nombre"], "objetivo": e.get("objetivo", ""), "atiende": [pref + r for r in e.get("atiende", [])],
                           "prioridad": e.get("prioridad", "should"), "esfuerzo": esf, "historias": hs[:10],
                           "modulo": modulo, "metrica": e.get("metrica", ""), "usuarios": e.get("usuarios", [])})
    prog = _prog(lz)
    prog["raw"], prog["raw_epicas"], prog["sin_pv"] = raw, raw_ep, sin_pv[:MAX_SIN_PROPUESTA]
    _guardar(lz, progreso=prog, insumos={"propuestas": usadas, "sin_propuesta": len(sin_pv), "diferenciadores": difs,
                                         "hipotesis": hips[:40], "iniciativas": len(inis)})


# ---------------------------------------------------------------- 2. clusters sin propuesta (extracción ligera)

def _perfil_ligero(txt: str) -> dict:
    prompt = f"""Estos son clusters (iniciativas) del Círculo de Innovación de OneCore, software de comercio exterior y
aduanas en México. Aún no tienen propuesta de valor. Para cada uno, extrae su perfil del cliente mínimo, solo con lo
que el texto sostiene: hasta 3 trabajos (con importancia 1-5), 3 frustraciones (con severidad 1-5 y frecuencia
alta|media|baja) y 2 alegrías. Lenguaje de negocio neutro y breve.

{txt}

JSON: {{"clusters":[{{"n":1,"trabajos":[{{"texto":"...","importancia":4}}],"frustraciones":[{{"texto":"...","severidad":4,
"frecuencia":"media"}}],"alegrias":[{{"texto":"..."}}]}}]}}"""
    res, _m = ia.cliente().pedir_json(prompt, rapido=True, max_tokens=3500)
    return res


def etapa_sin_propuesta(db: Session, lz: LienzoMaestro) -> None:
    prog = _prog(lz)
    total = len(prog.get("sin_pv", []))
    pend = [i for i in prog.get("sin_pv", []) if str(i) not in (prog.get("ligeros") or {})]
    votos = _votos(db)
    while pend:
        # una ronda: hasta PARALELO lotes a la vez; al terminar la ronda se guarda
        lotes = []
        for k in range(0, min(len(pend), LOTE_LIGERO * PARALELO), LOTE_LIGERO):
            lote = [x for x in (db.get(Iniciativa, i) for i in pend[k:k + LOTE_LIGERO]) if x]
            if lote:
                lotes.append(lote)
        if not lotes:
            break
        hechos = total - len(pend)
        n_ronda = sum(len(l) for l in lotes)
        reportar(f"Perfil ligero de clusters sin propuesta: {hechos + 1}–{hechos + n_ronda} de {total} "
                 f"({len(lotes)} lote(s) a la vez)")
        textos = ["\n".join(f"{n}. {x.titulo} — {x.descripcion[:400]}" + (f" · cita: «{x.cita[:200]}»" if x.cita else "")
                            for n, x in enumerate(lote, 1)) for lote in lotes]

        def pedir(txt):
            reportar(f"Perfil ligero de clusters sin propuesta: {hechos + 1}–{hechos + n_ronda} de {total}", llamada=True)
            return _perfil_ligero(txt)

        resultados = en_paralelo(pedir, textos, lambda h, t: reportar(
            f"Perfil ligero de clusters sin propuesta: {h} de {t} lote(s) listos ({hechos + 1}–{hechos + n_ronda} de {total})"))
        lig = dict(prog.get("ligeros") or {})
        raw = prog["raw"]
        for lote, res in zip(lotes, resultados):
            por_n = {int(c.get("n", 0)): c for c in (res.get("clusters") or []) if isinstance(c, dict) and str(c.get("n", "")).isdigit()}
            for n, ini in enumerate(lote, 1):
                c = por_n.get(n) or {}
                base = {"ini": ini.id, "cluster": ini.titulo[:120], "mci": ini.mci_id, "votos": votos.get(ini.id, 0), "hipotesis": True,
                        "ligero": True, "resuelto": "no", "ev": [{"c": f"C{ini.id}", "tipo": "cluster", "origen": ini.titulo[:100],
                                                                  "cita": (ini.cita or "")[:200], "url": ""}]}
                for k, x in enumerate((c.get("trabajos") or [])[:3], 1):
                    if isinstance(x, dict) and x.get("texto"):
                        raw["trabajos"].append({**base, "k": f"ini{ini.id}:T{k}", "texto": str(x["texto"])[:300],
                                                "importancia": pvs._num(x.get("importancia"), 3), "tipo": "funcional"})
                for k, x in enumerate((c.get("frustraciones") or [])[:3], 1):
                    if isinstance(x, dict) and x.get("texto"):
                        raw["frustraciones"].append({**base, "k": f"ini{ini.id}:F{k}", "texto": str(x["texto"])[:300],
                                                     "severidad": pvs._num(x.get("severidad"), 3),
                                                     "frecuencia": pvs._uno(x.get("frecuencia"), ("alta", "media", "baja"), "media")})
                for k, x in enumerate((c.get("alegrias") or [])[:2], 1):
                    if isinstance(x, dict) and x.get("texto"):
                        raw["alegrias"].append({**base, "k": f"ini{ini.id}:A{k}", "texto": str(x["texto"])[:300], "tipo": "esperada"})
                lig[str(ini.id)] = True
        prog["ligeros"], prog["raw"] = lig, raw
        _guardar(lz, progreso=prog, latido=utcnow())
        db.commit()  # cada ronda queda guardada
        pend = [i for i in prog.get("sin_pv", []) if str(i) not in lig]


# ---------------------------------------------------------------- 3. consolidar por bloque (GuardIA, por lotes)

def _pedir_grupos(textos: list[str], que: str, aviso: str = "") -> list[tuple[str, list[int]]]:
    reportar(aviso or f"Consolidando {que}: {len(textos)} elementos", llamada=True)
    lista = "\n".join(f"{n}. {t[:260]}" for n, t in enumerate(textos, 1))
    prompt = f"""Agrupa estos elementos de tipo «{que}» de los clientes de OneCore (software de comercio exterior y
aduanas en México). Junta en un mismo grupo los que expresan LO MISMO aunque estén dichos con otras palabras; si
son distintos, van en grupos distintos. Cada número va en exactamente un grupo. Para cada grupo escribe un texto
maestro claro, de negocio, neutro y de máximo 140 caracteres.

{lista}

JSON: {{"grupos":[{{"texto":"...","miembros":[1,4]}}]}}"""
    # agrupar es trabajo de clasificación: modelo rápido y salida corta
    res, _m = ia.cliente().pedir_json(prompt, rapido=True, max_tokens=min(6000, 300 + 45 * len(textos)))
    vistos: set[int] = set()
    out: list[tuple[str, list[int]]] = []
    for g in res.get("grupos") or []:
        if not isinstance(g, dict):
            continue
        ms = []
        for m in g.get("miembros") or []:
            try:
                i = int(m) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= i < len(textos) and i not in vistos:
                vistos.add(i)
                ms.append(i)
        if ms:
            out.append((str(g.get("texto") or textos[ms[0]])[:200], ms))
    if not out:
        raise ValueError("GuardIA no devolvió los grupos. Se reintentará.")
    out += [(textos[i][:200], [i]) for i in range(len(textos)) if i not in vistos]  # lo no agrupado queda solo
    return out


def consolidar(textos: list[str], que: str, nivel: int = 0) -> list[tuple[str, list[int]]]:
    """Grupos (texto maestro, índices) de cualquier tamaño: por lotes y luego une los grupos de los lotes."""
    if not textos:
        return []
    if len(textos) == 1:
        return [(textos[0][:200], [0])]
    paso = "Consolidando" if nivel == 0 else f"Uniendo grupos (vuelta {nivel + 1}) de"
    if len(textos) <= LOTE:
        return _pedir_grupos(textos, que, f"{paso} {que}: {len(textos)} elementos en un solo lote")
    n = math.ceil(len(textos) / LOTE)
    inicios = list(range(0, len(textos), LOTE))
    reportar(f"{paso} {que}: {n} lotes de hasta {LOTE} elementos ({len(textos)} en total), {min(PARALELO, n)} a la vez")
    grupos = en_paralelo(
        lambda ini: _pedir_grupos(textos[ini:ini + LOTE], que,
                                  f"{paso} {que}: {n} lotes de {len(textos)} elementos, {min(PARALELO, n)} a la vez"),
        inicios,
        lambda h, t: reportar(f"{paso} {que}: {h} de {t} lotes listos ({len(textos)} elementos)"))
    parciales: list[tuple[str, list[int]]] = []
    for ini, gs in zip(inicios, grupos):
        for t, ms in gs:
            parciales.append((t, [ini + m for m in ms]))
    if nivel >= 3 or (nivel >= 1 and len(parciales) > 0.9 * len(textos)):
        return parciales  # ya casi no se fusiona nada más: otra vuelta solo gastaría tiempo
    unidos = consolidar([t for t, _ in parciales], que, nivel + 1)
    return [(t, sorted({i for p in ps for i in parciales[p][1]})) for t, ps in unidos]


def _etapa_bloque(clave: str):
    def fn(db: Session, lz: LienzoMaestro) -> None:
        prog = _prog(lz)
        items = (prog.get("raw") or {}).get(clave, [])
        grupos = consolidar([x["texto"] for x in items], NOMBRE_BLOQUE[clave].lower())
        prog.setdefault("grupos", {})[clave] = [[t, ms] for t, ms in grupos]
        _guardar(lz, progreso=prog)
    return fn


def etapa_epicas(db: Session, lz: LienzoMaestro) -> None:
    prog = _prog(lz)
    items = prog.get("raw_epicas") or []
    grupos = consolidar([x["texto"] for x in items], "épica (entregable de software)")
    prog.setdefault("grupos", {})["epicas"] = [[t, ms] for t, ms in grupos]
    _guardar(lz, progreso=prog)


# ---------------------------------------------------------------- 4. encaje y oportunidad (sin IA)

def _importancia(b: str, ms: list[dict]) -> float:
    """Importancia 0–10 del elemento para el cliente."""
    if b == "trabajos":
        return sum(m.get("importancia", 3) for m in ms) / len(ms) * 2
    if b == "frustraciones":
        sev = max(m.get("severidad", 3) for m in ms)
        fr = max(FREC.get(m.get("frecuencia", "media"), 0.8) for m in ms)
        return sev * 2 * fr
    return max(ALEGRIA.get(m.get("tipo", "esperada"), 3) for m in ms) * 2


def oportunidad(imp: float, cobertura: float, clientes: int, tipos: int, clusters: int, frena: bool, mci: bool) -> float:
    """Outcome-Driven Innovation: importancia + max(importancia − satisfacción, 0), ajustado por la amplitud."""
    base = imp + max(imp - cobertura * 10, 0)
    amp = 1 + 0.08 * min(clientes, 10) + 0.05 * max(tipos - 1, 0) + 0.05 * min(max(clusters - 1, 0), 5)
    return round(base * amp + (1.5 if frena else 0) + (1.0 if mci else 0), 1)


def etapa_calcular(db: Session, lz: LienzoMaestro) -> None:
    prog = _prog(lz)
    raw, grupos = prog.get("raw") or {}, prog.get("grupos") or {}
    bloques: dict[str, list] = {}
    k2m: dict[str, str] = {}
    for b, _n, lado, pref in BLOQUES:
        items = raw.get(b, [])
        gs = grupos.get(b) or [[x["texto"], [i]] for i, x in enumerate(items)]
        out = []
        for texto, idxs in gs:
            ms = [items[i] for i in idxs if i < len(items)]
            if not ms:
                continue
            eid = f"{pref}{len(out) + 1}"
            ev, vistos = [], set()
            for m in ms:
                for e in m.get("ev", []):
                    if e["c"] not in vistos:
                        vistos.add(e["c"])
                        ev.append(e)
            inis = sorted({m["ini"] for m in ms})
            el = {"id": eid, "bloque": b, "texto": texto, "miembros": [m["k"] for m in ms], "iniciativas": inis,
                  "clusters": sorted({m["cluster"] for m in ms})[:8], "mcis": sorted({m["mci"] for m in ms if m.get("mci")}),
                  "votos": sum({m["ini"]: m.get("votos", 0) for m in ms}.values()), "evidencia": ev[:14],
                  "n_evidencia": len(ev), "hipotesis": all(m.get("hipotesis") for m in ms)}
            for m in ms:
                k2m[m["k"]] = eid
            if lado == "cliente":
                clientes = len({e["origen"] for e in ev if e["tipo"] in CLIENTE_EV})
                tipos = len({e["tipo"] for e in ev})
                cob = sum(COB.get(m.get("resuelto", "no"), 0) for m in ms) / len(ms)
                imp = round(_importancia(b, ms), 1)
                frena = any(e["tipo"] == "objecion" for e in ev)
                bench = any(e["tipo"] == "benchmark" for e in ev)
                encaje = "cubierto" if cob >= 0.75 else ("parcial" if cob >= 0.35 else "hueco")
                el.update(importancia=imp, cobertura=round(cob, 2), encaje=encaje, clientes=clientes, tipos=tipos,
                          frena_ventas=frena, competencia=("paridad" if bench else "diferenciador") if encaje != "cubierto" else "",
                          oportunidad=oportunidad(imp, cob, clientes, tipos, len(inis), frena, bool(el["mcis"])))
                if b == "frustraciones":
                    el["severidad"] = max(m.get("severidad", 3) for m in ms)
                    el["frecuencia"] = max((m.get("frecuencia", "media") for m in ms), key=lambda f: FREC.get(f, 0))
            else:
                mods = Counter(m.get("modulo") or "" for m in ms if m.get("modulo"))
                el["modulo"] = mods.most_common(1)[0][0] if mods else ""
                el["carril"] = _carril(el["modulo"], texto)
                if b in ("aliviadores", "creadores"):
                    el["refs_crudas"] = sorted({r for m in ms for r in m.get("refs", [])})
            out.append(el)
        bloques[b] = out
    # aliviadores y creadores → a qué elementos maestros del cliente atienden
    por_id = {e["id"]: e for b in CLIENTE for e in bloques.get(b, [])}
    for b in ("aliviadores", "creadores"):
        for el in bloques.get(b, []):
            el["atiende"] = sorted({k2m[r] for r in el.pop("refs_crudas", []) if r in k2m})
            for a in el["atiende"]:
                if a in por_id:
                    por_id[a].setdefault("atendido_por", []).append(el["id"])
    # backlog de épicas consolidado
    items = prog.get("raw_epicas") or []
    gs = (prog.get("grupos") or {}).get("epicas") or [[x["texto"], [i]] for i, x in enumerate(items)]
    epicas = []
    for texto, idxs in gs:
        ms = [items[i] for i in idxs if i < len(items)]
        if not ms:
            continue
        atiende = sorted({k2m[r] for m in ms for r in m.get("atiende", []) if r in k2m and k2m[r] in por_id})
        inis = sorted({m["ini"] for m in ms} | {i for a in atiende for i in por_id[a]["iniciativas"]})
        mejor = max(ms, key=lambda m: len(m.get("historias") or []))
        prio = min((m.get("prioridad", "should") for m in ms), key=lambda p: list(MOSCOW).index(p) if p in MOSCOW else 1)
        nombre = texto.split(" — ")[0][:140]
        e = {"id": f"E{len(epicas) + 1}", "nombre": nombre, "objetivo": mejor.get("objetivo", "")[:400],
             "miembros": [m["k"] for m in ms], "atiende": atiende, "iniciativas": inis, "prioridad": prio,
             "esfuerzo": max(m.get("esfuerzo", 4) for m in ms), "historias": mejor.get("historias") or [],
             "metrica": mejor.get("metrica", ""), "usuarios": mejor.get("usuarios", []),
             "carril": _carril(mejor.get("modulo", ""), texto), "clusters": sorted({m["cluster"] for m in ms})[:6]}
        e["fundacion"] = len(inis) >= 3 or len({m["ini"] for m in ms}) >= 2
        e["valor"] = valor_epicas([e], por_id)
        epicas.append(e)
    epicas.sort(key=lambda e: -e["valor"])
    _guardar(lz, bloques=bloques, epicas=epicas)


def valor_epicas(epicas: list[dict], por_id: dict) -> float:
    """Valor de un conjunto de épicas: cada elemento del cliente cuenta una vez (la sinergia sale sola)."""
    elems = {a for e in epicas for a in e.get("atiende", [])}
    v = sum(por_id[a]["oportunidad"] * (1 - por_id[a]["cobertura"] * 0.7) for a in elems if a in por_id)
    v += sum(MOSCOW.get(e.get("prioridad", "should"), 1) for e in epicas)
    return round(v, 1)


# ---------------------------------------------------------------- 5. proponer sprints de valor (roadmap)

def _fijas(db: Session) -> list[RoadmapTarjeta]:
    return list(db.scalars(select(RoadmapTarjeta).where(RoadmapTarjeta.estado.in_(("aprobada", "proyecto")))))


def _miembros(t_epicas: list[dict]) -> set[str]:
    return {k for e in t_epicas or [] for k in e.get("miembros", [])}


def armar_sprints(lz: LienzoMaestro, ocupadas: set[str], capacidad: int = CAPACIDAD) -> list[dict]:
    """Combinaciones de épicas afines dentro de la capacidad; las fundaciones siembran. Sin IA."""
    por_id = {e["id"]: e for b in CLIENTE for e in (lz.bloques or {}).get(b, [])}
    pool = [e for e in (lz.epicas or []) if e.get("prioridad") != "wont" and not (set(e["miembros"]) & ocupadas)]
    sprints = []
    while pool and len(sprints) < MAX_SPRINTS:
        semilla = max(pool, key=lambda e: (e.get("fundacion", False), e["valor"] / max(e["esfuerzo"], 1)))
        grupo, usado = [semilla], semilla["esfuerzo"]
        elems, inis = set(semilla["atiende"]), set(semilla["iniciativas"])
        resto = [e for e in pool if e is not semilla]

        def afinidad(e):
            return 2 * len(set(e["atiende"]) & elems) + len(set(e["iniciativas"]) & inis) + (1 if e["carril"] == semilla["carril"] else 0)

        for e in sorted(resto, key=lambda e: (-afinidad(e), -e["valor"] / max(e["esfuerzo"], 1))):
            if afinidad(e) <= 0 or usado + e["esfuerzo"] > capacidad:
                continue
            grupo.append(e)
            usado += e["esfuerzo"]
            elems |= set(e["atiende"])
            inis |= set(e["iniciativas"])
        pool = [e for e in pool if e not in grupo]
        sprints.append(_sprint(grupo, por_id))
    sprints.sort(key=lambda s: (-int(s["fundacion"]), -s["valor"] / max(s["esfuerzo"], 1)))
    for n, s in enumerate(sprints):
        s["horizonte"] = "ahora" if n < 3 else ("siguiente" if n < 6 else "despues")
        s["orden"] = n
    return sprints


def _sprint(grupo: list[dict], por_id: dict) -> dict:
    elems = sorted({a for e in grupo for a in e["atiende"] if a in por_id}, key=lambda a: -por_id[a]["oportunidad"])
    inis = sorted({i for e in grupo for i in e["iniciativas"]})
    clientes = {ev["origen"] for a in elems for ev in por_id[a]["evidencia"] if ev["tipo"] in CLIENTE_EV}
    huecos = [a for a in elems if por_id[a]["encaje"] == "hueco"]
    frena = [a for a in elems if por_id[a].get("frena_ventas")]
    mcis = Counter(m for a in elems for m in por_id[a]["mcis"])
    carril = Counter(e["carril"] for e in grupo).most_common(1)[0][0]
    clus = sorted({c for e in grupo for c in e.get("clusters", [])})
    return {"epicas": [_epica_foto(e) for e in grupo], "valor": valor_epicas(grupo, por_id),
            "esfuerzo": sum(e["esfuerzo"] for e in grupo), "fundacion": any(e.get("fundacion") for e in grupo),
            "elementos": [{"id": a, "bloque": por_id[a]["bloque"], "texto": por_id[a]["texto"], "encaje": por_id[a]["encaje"],
                           "oportunidad": por_id[a]["oportunidad"]} for a in elems[:14]],
            "iniciativas": inis, "clusters": clus, "clientes": len(clientes), "carril": carril,
            "mci_id": mcis.most_common(1)[0][0] if mcis else None,
            "titulo": grupo[0]["nombre"], "resultado": grupo[0].get("objetivo", ""), "indicador": grupo[0].get("metrica", ""),
            "por_que": f"Atiende {len(elems)} elemento(s) del lienzo ({len(huecos)} hueco(s)) de {len(inis)} cluster(s); "
                       f"{len(clientes)} cliente(s) en la evidencia" + (f"; {len(frena)} frena(n) ventas" if frena else "") + "."}


def _epica_foto(e: dict) -> dict:
    return {k: e.get(k) for k in ("id", "nombre", "objetivo", "miembros", "atiende", "iniciativas", "prioridad", "esfuerzo",
                                  "historias", "metrica", "carril", "fundacion", "valor", "clusters")}


def nombrar(sprints: list[dict]) -> None:
    """GuardIA les pone nombre de resultado, indicador y carril. Si falla, quedan con el nombre de su épica semilla."""
    if not sprints:
        return
    txt = "\n".join(f"{n}. Épicas: " + "; ".join(e["nombre"] for e in s["epicas"]) + " · Atiende: " +
                    "; ".join(x["texto"] for x in s["elementos"][:5]) for n, s in enumerate(sprints, 1))
    prompt = f"""Son sprints de valor del roadmap de OneCore (software de comercio exterior y aduanas en México). Cada uno
combina épicas que atienden lo que piden los clientes. Para cada sprint escribe:
- titulo: el resultado para el cliente, corto (máx 60 caracteres), p. ej. «Expediente confiable».
- resultado: una frase de negocio de lo que el cliente logra al terminar.
- indicador: cómo se mide que funcionó (métrica concreta).
- carril: uno de {", ".join(CARRILES)}.

{txt}

JSON: {{"sprints":[{{"n":1,"titulo":"...","resultado":"...","indicador":"...","carril":"..."}}]}}"""
    reportar(f"Poniendo nombre de resultado a {len(sprints)} sprint(s) de valor", llamada=True)
    try:
        res, _m = ia.cliente().pedir_json(prompt, max_tokens=2500)
    except Exception as e:  # noqa: BLE001 — sin nombres de GuardIA el roadmap sigue sirviendo
        log.warning("No se pudieron nombrar los sprints: %s", e)
        return
    for x in res.get("sprints") or []:
        try:
            s = sprints[int(x.get("n")) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        if x.get("titulo"):
            s["titulo"] = str(x["titulo"])[:120]
        if x.get("resultado"):
            s["resultado"] = str(x["resultado"])[:500]
        if x.get("indicador"):
            s["indicador"] = str(x["indicador"])[:300]
        if x.get("carril") in CARRILES:
            s["carril"] = x["carril"]


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def comparar(actuales: list[RoadmapTarjeta], nuevos: list[dict]) -> list[dict]:
    """Qué cambia la propuesta nueva contra las tarjetas propuestas vigentes, con su porqué."""
    cambios, usadas = [], set()
    hz = {"ahora": 0, "siguiente": 1, "despues": 2}
    for i, s in enumerate(nuevos):
        mn = _miembros(s["epicas"])
        mejor, sim = None, 0.0
        for t in actuales:
            if t.id in usadas:
                continue
            j = _jaccard(mn, _miembros(t.epicas))
            if j > sim:
                mejor, sim = t, j
        if mejor is not None and sim >= 0.4:
            usadas.add(mejor.id)
            razones = []
            if mejor.horizonte != s["horizonte"]:
                razones.append(("subió" if hz[s["horizonte"]] < hz[mejor.horizonte] else "bajó") +
                               f" de {mejor.horizonte} a {s['horizonte']}")
            dv = s["valor"] - float(mejor.valor or 0)
            if abs(dv) >= max(1.0, 0.1 * float(mejor.valor or 0)):
                razones.append(f"valor {float(mejor.valor):g} → {s['valor']:g}")
            cl_antes = len({e["id"] for e in mejor.elementos or []})
            if len(s["elementos"]) != cl_antes:
                razones.append(f"atiende {len(s['elementos'])} elementos (antes {cl_antes})")
            cambios.append({"clave": f"n{i}", "tipo": "cambia" if razones else "igual", "nuevo": i, "tarjeta": mejor.id,
                            "titulo": s["titulo"], "detalle": "; ".join(razones) or "sin cambios relevantes"})
        else:
            cambios.append({"clave": f"n{i}", "tipo": "nueva", "nuevo": i, "tarjeta": None, "titulo": s["titulo"],
                            "detalle": s["por_que"]})
    for t in actuales:
        if t.id not in usadas:
            cambios.append({"clave": f"s{t.id}", "tipo": "sale", "nuevo": None, "tarjeta": t.id, "titulo": t.titulo,
                            "detalle": "Sus épicas ya no forman un sprint de valor con la evidencia actual."})
    return cambios


def etapa_roadmap(db: Session, lz: LienzoMaestro) -> None:
    ocupadas = set()
    for t in _fijas(db):
        ocupadas |= _miembros(t.epicas)
    sprints = armar_sprints(lz, ocupadas)
    nombrar(sprints)
    actuales = list(db.scalars(select(RoadmapTarjeta).where(RoadmapTarjeta.estado == "propuesta")))
    n = (db.scalar(select(func.max(RoadmapVersion.version))) or 0) + 1
    db.add(RoadmapVersion(version=n, estado="borrador", lienzo_id=lz.id, motivo=(lz.progreso or {}).get("motivo", "")[:300],
                          propuesta=sprints, cambios=comparar(actuales, sprints), creado_por=lz.creado_por))


ETAPA_FN = {"insumos": etapa_insumos, "sin_propuesta": etapa_sin_propuesta, "epicas": etapa_epicas,
            "calcular": etapa_calcular, "roadmap": etapa_roadmap, **{k: _etapa_bloque(k) for k, *_ in BLOQUES}}


# ---------------------------------------------------------------- ejecución en segundo plano (reanudable)

def iniciar(db: Session, u: Usuario, motivo: str = "") -> LienzoMaestro:
    previo = ultimo_lienzo(db)
    if previo and previo.estado in ("pendiente", "corriendo") and not vencido(previo):
        return previo
    lz = LienzoMaestro(version=(previo.version + 1) if previo else 1, estado="pendiente",
                       progreso={"motivo": motivo.strip()[:300], "etapas": {}}, insumos={}, bloques={}, epicas=[],
                       creado_por=u.id)
    db.add(lz)
    db.flush()
    auditar(db, "recalcular", "roadmap_valor", lz.id, u.id, version=lz.version, motivo=motivo.strip()[:300])
    return lz


def vencido(lz: LienzoMaestro) -> bool:
    return lz.estado in ("pendiente", "corriendo") and (lz.latido is None or lz.latido < utcnow() - timedelta(seconds=LATIDO_VENCIDO))


def _reclamar(db: Session, lid: int) -> bool:
    ahora = utcnow()
    r = db.execute(update(LienzoMaestro).where(
        LienzoMaestro.id == lid, LienzoMaestro.estado.in_(("pendiente", "corriendo")),
        (LienzoMaestro.latido.is_(None)) | (LienzoMaestro.latido < ahora - timedelta(seconds=LATIDO_VENCIDO)),
    ).values(estado="corriendo", latido=ahora, actualizado=ahora).execution_options(synchronize_session=False))
    db.commit()
    return r.rowcount == 1


class _Latido:
    def __init__(self, lid: int):
        self.lid, self._alto = lid, threading.Event()
        self._hilo = threading.Thread(target=self._latir, daemon=True)

    def _latir(self):
        from ..db import SessionLocal
        while not self._alto.wait(20):
            try:
                with SessionLocal() as s:
                    s.execute(update(LienzoMaestro).where(LienzoMaestro.id == self.lid, LienzoMaestro.estado == "corriendo")
                              .values(latido=utcnow()))
                    s.commit()
            except Exception:  # noqa: BLE001
                log.warning("No se pudo actualizar el latido del lienzo %s", self.lid, exc_info=True)

    def __enter__(self):
        self._hilo.start()
        return self

    def __exit__(self, *a):
        self._alto.set()


def correr(lid: int, dormir=time.sleep) -> str:
    """Avanza el lienzo etapa por etapa. Cada etapa se guarda al terminar; al reanudar sigue donde se quedó."""
    from ..db import SessionLocal
    with SessionLocal() as db:
        if not _reclamar(db, lid):
            return "ocupado"
        lz = db.get(LienzoMaestro, lid)
        _hilo.lid = lid
        with _Latido(lid):
            for clave in ETAPAS:
                prog = _prog(lz)
                et = dict(prog.get("etapas") or {})
                if (et.get(clave) or {}).get("estado") == "listo":
                    continue
                while True:
                    et[clave] = {**(et.get(clave) or {}), "estado": "corriendo"}
                    prog["etapas"] = et
                    _guardar(lz, progreso=prog, etapa=clave, latido=utcnow())
                    db.commit()
                    reportar(_inicio_etapa(clave, prog))
                    try:
                        ETAPA_FN[clave](db, lz)
                        prog = _prog(lz)
                        et = dict(prog.get("etapas") or {})
                        et[clave] = {"estado": "listo", "intentos": (et.get(clave) or {}).get("intentos", 0)}
                        prog["etapas"] = et
                        _guardar(lz, progreso=prog, latido=utcnow(), actualizado=utcnow())
                        db.commit()
                        break
                    except Exception as e:  # noqa: BLE001
                        db.rollback()
                        lz = db.get(LienzoMaestro, lid)
                        prog = _prog(lz)
                        et = dict(prog.get("etapas") or {})
                        n = int((et.get(clave) or {}).get("intentos", 0)) + 1
                        msg = str(e)[:300] if isinstance(e, (ia.IANoDisponible, ValueError)) else "Ocurrió un error inesperado."
                        log.warning("Lienzo %s, etapa %s, intento %s: %s: %s", lid, clave, n, type(e).__name__, e)
                        if n >= INTENTOS:
                            et[clave] = {"estado": "error", "intentos": n, "error": msg}
                            prog["etapas"] = et
                            _guardar(lz, progreso=prog, estado="error", error=f"{NOMBRE_ETAPA[clave]}: {msg}"[:500], latido=None)
                            db.commit()
                            _hilo.lid = None
                            return "error"
                        et[clave] = {"estado": "reintentando", "intentos": n, "error": msg}
                        prog["etapas"] = et
                        _guardar(lz, progreso=prog, latido=utcnow())
                        db.commit()
                        espera = ESPERAS[min(n - 1, len(ESPERAS) - 1)]
                        reportar(f"{NOMBRE_ETAPA[clave]}: falló el intento {n} de {INTENTOS} ({msg[:120]}). Reintenta en {espera} s")
                        dormir(espera)
            prog = _prog(lz)
            for k in ("raw", "raw_epicas"):  # lo crudo ya quedó consolidado: no se guarda dos veces
                prog.pop(k, None)
            _guardar(lz, progreso=prog, estado="listo", etapa="", error="", detalle="", latido=utcnow(), actualizado=utcnow())
            db.commit()
            _hilo.lid = None
            return "listo"


def _inicio_etapa(clave: str, prog: dict) -> str:
    raw = prog.get("raw") or {}
    if clave in raw:
        return f"{NOMBRE_ETAPA[clave]}: {len(raw[clave])} elementos por revisar"
    if clave == "epicas":
        return f"{NOMBRE_ETAPA[clave]}: {len(prog.get('raw_epicas') or [])} épicas por revisar"
    if clave == "sin_propuesta":
        return f"{NOMBRE_ETAPA[clave]}: {len(prog.get('sin_pv') or [])} cluster(s)"
    return NOMBRE_ETAPA[clave]


def reintentar(db: Session, lz: LienzoMaestro) -> None:
    prog = _prog(lz)
    et = {k: ({**v, "estado": "pendiente", "intentos": 0} if v.get("estado") == "error" else v) for k, v in (prog.get("etapas") or {}).items()}
    prog["etapas"] = et
    _guardar(lz, progreso=prog, estado="pendiente", error="", latido=None)


def _hace(seg: float | None) -> str:
    if seg is None:
        return "—"
    seg = int(max(seg, 0))
    return f"{seg} s" if seg < 60 else (f"{seg // 60} min {seg % 60:02d} s" if seg < 3600 else f"{seg // 3600} h {seg % 3600 // 60} min")


def avance(lz: LienzoMaestro) -> dict:
    et = (lz.progreso or {}).get("etapas") or {}
    hechas = sum(1 for k in ETAPAS if (et.get(k) or {}).get("estado") == "listo")
    ahora = utcnow()
    senal = (ahora - lz.latido).total_seconds() if lz.latido else None
    actual = et.get(lz.etapa) or {}
    return {"hechas": hechas, "total": len(ETAPAS), "etapa": NOMBRE_ETAPA.get(lz.etapa, ""), "pct": round(hechas / len(ETAPAS) * 100),
            "detalle": lz.detalle or "", "llamadas": lz.llamadas or 0, "senal_seg": senal, "senal": _hace(senal),
            "lleva": _hace((ahora - lz.creado).total_seconds()) if lz.creado else "—",
            "sin_senal": senal is not None and senal > 60, "reintento": actual.get("estado") == "reintentando",
            "error_etapa": actual.get("error", ""), "intentos": actual.get("intentos", 0),
            "etapas": [{"clave": k, "nombre": NOMBRE_ETAPA[k], **(et.get(k) or {"estado": "pendiente"})} for k in ETAPAS]}


# ---------------------------------------------------------------- aplicar una versión del roadmap

def aplicar(db: Session, v: RoadmapVersion, aceptadas: set[str], u: Usuario) -> dict:
    """Aplica los cambios aceptados; lo no aceptado se queda como estaba. Guarda la foto del roadmap resultante."""
    n = {"nuevas": 0, "cambiadas": 0, "salen": 0}
    props = v.propuesta or []
    for c in v.cambios or []:
        if c["clave"] not in aceptadas:
            continue
        s = props[c["nuevo"]] if c.get("nuevo") is not None and c["nuevo"] < len(props) else None
        t = db.get(RoadmapTarjeta, c["tarjeta"]) if c.get("tarjeta") else None
        if c["tipo"] == "nueva" and s:
            t = RoadmapTarjeta(estado="propuesta", lienzo_id=v.lienzo_id)
            db.add(t)
            _llenar(t, s)
            n["nuevas"] += 1
        elif c["tipo"] in ("cambia", "igual") and s and t and t.estado == "propuesta":
            _llenar(t, s)
            n["cambiadas"] += c["tipo"] == "cambia"
        elif c["tipo"] == "sale" and t and t.estado == "propuesta":
            t.estado, t.por_que = "descartada", f"Salió en el recálculo v{v.version}. " + (t.por_que or "")
            t.actualizado = utcnow()
            n["salen"] += 1
    v.estado, v.aplicada_en = "aplicada", utcnow()
    db.flush()
    v.foto = foto(db)
    flag_modified(v, "foto")
    auditar(db, "aplicar", "roadmap_version", v.id, u.id, aceptadas=len(aceptadas), **n)
    return n


def _llenar(t: RoadmapTarjeta, s: dict) -> None:
    t.titulo, t.resultado, t.indicador, t.por_que = s["titulo"][:200], s["resultado"], s["indicador"][:300], s["por_que"]
    t.carril, t.horizonte, t.orden = s["carril"], s["horizonte"], s.get("orden", 0)
    t.valor, t.esfuerzo = s["valor"], s["esfuerzo"]
    t.epicas, t.elementos, t.iniciativas, t.mci_id = s["epicas"], s["elementos"], s["iniciativas"], s.get("mci_id")
    for k in ("epicas", "elementos", "iniciativas"):
        flag_modified(t, k)
    t.actualizado = utcnow()


def foto(db: Session) -> dict:
    ts = list(db.scalars(select(RoadmapTarjeta).where(RoadmapTarjeta.estado != "descartada")))
    return {"tarjetas": [{"id": t.id, "titulo": t.titulo, "carril": t.carril, "horizonte": t.horizonte, "estado": t.estado,
                          "valor": float(t.valor or 0), "esfuerzo": float(t.esfuerzo or 0)} for t in ts],
            "madurez": madurez(db, ultimo_lienzo(db, listo=True))}


# ---------------------------------------------------------------- madurez de valor por carril

NIVELES = [(90, "Líder"), (75, "Avanzado"), (50, "Definido"), (25, "En desarrollo"), (0, "Inicial")]


def nivel(pct: float) -> str:
    return next(n for lim, n in NIVELES if pct >= lim)


def madurez(db: Session, lz: LienzoMaestro | None) -> list[dict]:
    """Cobertura del valor que piden los clientes, por carril: hoy y si se cumple lo que está en Ahora y Siguiente."""
    if not lz:
        return []
    elems = {e["id"]: e for b in CLIENTE for e in (lz.bloques or {}).get(b, [])}
    car_de: dict[str, Counter] = {}
    for ep in lz.epicas or []:
        for a in ep["atiende"]:
            car_de.setdefault(a, Counter())[ep["carril"]] += 1
    plan = set()
    for t in db.scalars(select(RoadmapTarjeta).where(RoadmapTarjeta.estado != "descartada",
                                                     RoadmapTarjeta.horizonte.in_(("ahora", "siguiente")))):
        plan |= {x["id"] for x in t.elementos or []}
    acum: dict[str, list] = {}
    for eid, e in elems.items():
        c = car_de[eid].most_common(1)[0][0] if eid in car_de else _carril(" ".join(e.get("clusters", [])))
        acum.setdefault(c, []).append(e)
    out = []
    for c in CARRILES:
        es = acum.get(c, [])
        if not es:
            continue
        peso = sum(max(e["importancia"], 1) for e in es)
        hoy = sum(max(e["importancia"], 1) * e["cobertura"] for e in es) / peso * 100
        fut = sum(max(e["importancia"], 1) * (1.0 if e["id"] in plan else e["cobertura"]) for e in es) / peso * 100
        out.append({"carril": c, "elementos": len(es), "hoy": round(hoy), "con_roadmap": round(fut), "nivel": nivel(hoy),
                    "nivel_futuro": nivel(fut), "huecos": sum(1 for e in es if e["encaje"] == "hueco")})
    return out


# ---------------------------------------------------------------- sprints: editar y convertir en proyecto

def por_id_cliente(lz: LienzoMaestro) -> dict:
    return {e["id"]: e for b in CLIENTE for e in (lz.bloques or {}).get(b, [])}


def recomponer(t: RoadmapTarjeta, epicas: list[dict], lz: LienzoMaestro) -> None:
    """Recalcula valor, esfuerzo, elementos y clusters de una tarjeta con sus épicas actuales."""
    s = _sprint(epicas, por_id_cliente(lz)) if epicas else None
    t.epicas = [_epica_foto(e) for e in epicas]
    t.valor = s["valor"] if s else 0
    t.esfuerzo = s["esfuerzo"] if s else 0
    t.elementos = s["elementos"] if s else []
    t.iniciativas = s["iniciativas"] if s else []
    t.por_que = s["por_que"] if s else "Sin épicas."
    for k in ("epicas", "elementos", "iniciativas"):
        flag_modified(t, k)
    t.actualizado = utcnow()


def epicas_libres(db: Session, lz: LienzoMaestro, excepto: int | None = None) -> list[dict]:
    """Épicas del backlog que no están en otra tarjeta viva."""
    ocupadas = set()
    for t in db.scalars(select(RoadmapTarjeta).where(RoadmapTarjeta.estado != "descartada")):
        if t.id != excepto:
            ocupadas |= _miembros(t.epicas)
    return [e for e in (lz.epicas or []) if not (set(e["miembros"]) & ocupadas)]


def a_proyecto(db: Session, t: RoadmapTarjeta, u: Usuario) -> Proyecto:
    """Convierte el sprint de valor en un proyecto de GuardIA Projects con sus historias como tareas."""
    from . import proyectos as pj
    if t.proyecto_id:
        return db.get(Proyecto, t.proyecto_id)
    obj = (t.resultado or "").strip() + (f"\n\nIndicador de éxito: {t.indicador}" if t.indicador else "") + \
        f"\n\nOrigen: roadmap de valor (sprint «{t.titulo}»). {t.por_que or ''}"
    p = pj.crear(db, u, t.titulo, objetivo=obj.strip(), area="Innovación")
    p.alcance = "\n".join(f"- {e['nombre']}: {e.get('objetivo', '')}" for e in t.epicas or [])
    crit = []
    for e in t.epicas or []:
        for h in e.get("historias") or []:
            crit += [f"- [{e['nombre'][:40]}] {c}" for c in h.get("criterios", [])[:3]]
            db.add(Tarea(proyecto_id=p.id, estado="backlog", creado_por=u.id,
                         titulo=f"Como {h.get('como', '')}, quiero {h.get('quiero', '')}"[:250],
                         descripcion=(f"Épica: {e['nombre']}\nPara: {h.get('para', '')}\nPantalla: {h.get('pantalla', '')}\n\n"
                                      "Criterios de aceptación:\n" + "\n".join(f"- {c}" for c in h.get("criterios", []))),
                         horas=HORAS.get(h.get("estimacion", "M"), 10)))
    p.criterios = "\n".join(crit[:40])
    t.proyecto_id, t.estado, t.decidido_por, t.decidido_en, t.actualizado = p.id, "proyecto", u.id, utcnow(), utcnow()
    auditar(db, "a_proyecto", "roadmap_tarjeta", t.id, u.id, proyecto_id=p.id)
    return p


def avance_tarjeta(t: RoadmapTarjeta) -> dict | None:
    if not t.proyecto:
        return None
    from . import proyectos as pj
    from ..models import PROYECTO_ETAPAS
    a = pj.avance(t.proyecto)
    return {"pct": a["pct"], "etapa": PROYECTO_ETAPAS.get(t.proyecto.etapa, t.proyecto.etapa), "hechas": a["hechas"], "total": a["total"]}


def mapa_puntos(lz: LienzoMaestro) -> list[dict]:
    """Puntos del mapa de oportunidades: importancia contra qué tan resuelto está hoy (lado del cliente)."""
    out = []
    for b in CLIENTE:
        for e in (lz.bloques or {}).get(b, []):
            out.append({"id": e["id"], "bloque": b, "texto": e["texto"], "x": e["cobertura"], "y": e["importancia"],
                        "r": e["oportunidad"], "clientes": e["clientes"], "encaje": e["encaje"]})
    return out


def top_oportunidades(lz: LienzoMaestro, n: int = 12) -> list[dict]:
    es = [e for b in CLIENTE for e in (lz.bloques or {}).get(b, []) if e["encaje"] != "cubierto"]
    return sorted(es, key=lambda e: -e["oportunidad"])[:n]


def score_log(x: float) -> float:  # para tamaños de puntos legibles
    return math.log1p(max(x, 0))
