"""Círculo de Innovación: la IA consolida ideas, voz del cliente y objeciones en iniciativas; el círculo vota
con puntos (dot voting) y decide. Cada decisión crea la estrategia ligada a su MCI."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    Area,
    CirculoInnovacion,
    Estrategia,
    EstrategiaEvento,
    Hallazgo,
    Idea,
    InsightBenchmark,
    PendienteCliente,
    SesionCompetidor,
    Iniciativa,
    Mci,
    Objecion,
    SesionCliente,
    Usuario,
    Voto,
)
from . import acciones, catalogo, diagnostico, ia
from .util import auditar, hoy

VENTANA_DIAS = 120


def fuentes(db: Session) -> dict:
    desde = hoy() - timedelta(days=VENTANA_DIAS)
    usadas = set()
    for ini in db.scalars(select(Iniciativa).where(Iniciativa.decision.in_(("estrategia", "proyecto")))):
        usadas |= set(ini.fuentes.get("ideas", []))
    ideas = [i for i in db.scalars(select(Idea).where(Idea.estado.in_(("validada", "propuesta", "en_curso"))))
             if i.id not in usadas and i.fortaleza != "debil"]
    # voz del cliente: todo lo que señala algo por resolver o una oportunidad (también ganancias esperadas con
    # oportunidad); los elogios puros no. Primero lo de clientes en riesgo alto y lo más reciente, por si se corta.
    hall = [h for h in db.scalars(select(Hallazgo).join(SesionCliente).where(SesionCliente.fecha >= desde,
                                                                            SesionCliente.estado != "borrada"))
            if h.sentimiento != "positivo" or (h.oportunidad and h.tipo != "elogio")]
    hall.sort(key=lambda h: (h.sesion.riesgo_baja != "alto", h.severidad != "alta", -h.sesion.fecha.toordinal(), -h.id))
    objs = sorted(db.scalars(select(Objecion).join(SesionCliente).where(SesionCliente.fecha >= desde,
                                                                         SesionCliente.estado != "borrada")),
                  key=lambda o: (-o.sesion.fecha.toordinal(), -o.id))
    # quejas y tareas de clientes (agenda mensual) que un líder confirmó; y conclusiones del benchmark de competidores
    # las quejas y tareas de clientes son SEGUIMIENTO (kanban de Operaciones), no innovación: no entran al Círculo.
    # De las sesiones de la agenda solo llega la propuesta de valor, como hallazgos de Voz del Cliente.
    quejas: list[PendienteCliente] = []
    bench = list(db.scalars(select(InsightBenchmark).join(SesionCompetidor).where(
        SesionCompetidor.fecha >= desde, InsightBenchmark.tipo.in_(("oportunidad", "suyo", "crear", "incrementar")),
        InsightBenchmark.onecore != "si")))  # lo que OneCore ya hace (confirmado en el kardex) no es oportunidad
    bench.sort(key=lambda b: (-b.sesion.fecha.toordinal(), -b.id))
    ideas.sort(key=lambda i: (i.estado not in ("validada", "en_curso"), -i.id))
    return {"ideas": ideas, "hallazgos": hall, "objeciones": objs, "quejas": quejas, "benchmark": bench,
            "aprobadas": sum(1 for i in ideas if i.estado in ("validada", "en_curso"))}


TOPES = {"ideas": 200, "hallazgos": 450, "objeciones": 200, "benchmark": 200}  # lo que se manda a GuardIA por corrida


def popularidad(ini: Iniciativa, h: dict, o: dict, b: dict, ideas: dict) -> dict:
    """Qué tan respaldado está un cluster: cuántas fuentes, de cuántos TIPOS distintos (ideas, voz del cliente,
    objeciones, benchmark) y de cuántos clientes, competidores y personas del equipo. Sirve para ver los más populares."""
    fu = ini.fuentes or {}
    n = {k: len(fu.get(k) or []) for k in ("ideas", "hallazgos", "objeciones", "benchmark")}
    clientes = {(x.sesion.cliente_rfc or x.sesion.cliente_nombre or f"s{x.sesion_id}") for x in
                [h[i] for i in fu.get("hallazgos") or [] if i in h] + [o[i] for i in fu.get("objeciones") or [] if i in o]}
    comps = {b[i].sesion.competidor_id for i in fu.get("benchmark") or [] if i in b}
    autores = {ideas[i].autor_id for i in fu.get("ideas") or [] if i in ideas}
    tipos = sum(1 for v in n.values() if v)
    total = sum(n.values())
    return {**n, "total": total, "tipos": tipos, "clientes": len(clientes), "competidores": len(comps),
            "autores": len(autores), "score": tipos * 10 + len(clientes) * 4 + len(comps) * 3 + len(autores) * 2 + total}


def ranking(db: Session, c: CirculoInnovacion) -> list[dict]:
    """Clusters ordenados por evidencia; con sus votos para ver también los más votados."""
    ids = {k: set() for k in ("ideas", "hallazgos", "objeciones", "benchmark")}
    for ini in c.iniciativas:
        for k in ids:
            ids[k] |= set((ini.fuentes or {}).get(k) or [])
    def cargar(modelo, s_):
        return {x.id: x for x in db.scalars(select(modelo).where(modelo.id.in_(s_)))} if s_ else {}
    h, o = cargar(Hallazgo, ids["hallazgos"]), cargar(Objecion, ids["objeciones"])
    b, i = cargar(InsightBenchmark, ids["benchmark"]), cargar(Idea, ids["ideas"])
    out = [{"ini": ini, "votos": sum(v.puntos for v in ini.votos), **popularidad(ini, h, o, b, i)} for ini in c.iniciativas]
    out.sort(key=lambda x: (-x["score"], x["ini"].orden))
    mx = max((x["score"] for x in out), default=0) or 1
    for k, x in enumerate(out, 1):
        x["pos"], x["pct"] = k, round(x["score"] / mx * 100)
    return out


# ------------------------------------------------------------------ consolidación progresiva (sin tiempo agotado)
# En lugar de una sola llamada enorme a la IA (que con muchas fuentes pasaba del tiempo límite), se hace por pasos
# cortos y cada paso se guarda en la base: 1) LOTES de ~60 fuentes → clusters parciales; 2) FUSIÓN de los clusters que
# hablan de lo mismo entre lotes (solo títulos: cabe aunque sean cientos; las fuentes las une el código, no la IA, así
# que no se pierde ninguna); 3) LECTURA estratégica; 4) se guardan las iniciativas. Si algo se cae (la IA, el servidor
# o un despliegue), el proceso sigue desde el último paso guardado: lo reanuda la propia página o el botón.

LOTE = 40                 # fuentes por llamada a la IA (si aun así la respuesta sale incompleta, el lote se parte en dos)
LATIDO_MAX = 6 * 60       # segundos sin avance para dar por caído un proceso y reanudarlo
REINTENTOS = 3            # por paso, con espera creciente
CONSOLIDANDO_MAX = LATIDO_MAX  # compatibilidad


def _proceso(c: CirculoInnovacion) -> dict:
    return dict((c.analisis or {}).get("proceso") or {})


def _guardar_proceso(db: Session, c: CirculoInnovacion, pr: dict) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    from ..models import utcnow
    pr["latido"] = utcnow().isoformat(timespec="seconds")
    c.analisis = {**(c.analisis or {}), "proceso": pr}
    flag_modified(c, "analisis")
    db.commit()


def _latido_reciente(pr: dict) -> bool:
    from datetime import datetime
    from ..models import utcnow
    try:
        t = datetime.fromisoformat(pr.get("latido") or pr.get("inicio") or "")
    except ValueError:
        return False
    return (utcnow() - t).total_seconds() < LATIDO_MAX


def consolidando(c: CirculoInnovacion) -> bool:
    pr = _proceso(c)
    return pr.get("estado") == "corriendo" and _latido_reciente(pr)


def detenido(c: CirculoInnovacion) -> bool:
    """Quedó a medias (se cayó el servidor o el proceso): hay que reanudarlo desde su último paso."""
    pr = _proceso(c)
    return pr.get("estado") == "corriendo" and not _latido_reciente(pr)


def marcar_consolidando(c: CirculoInnovacion, reanudar: bool = False) -> None:
    from ..models import utcnow
    ahora = utcnow().isoformat(timespec="seconds")
    pr = _proceso(c) if reanudar else {}
    if not reanudar or pr.get("fase") in (None, "", "listo"):
        pr = {"fase": "preparar", "inicio": ahora}
    pr.update(estado="corriendo", latido=ahora, error="")
    c.analisis = {**(c.analisis or {}), "proceso": pr}


def avance(c: CirculoInnovacion) -> dict:
    """Para mostrar en la página: en qué paso va."""
    pr = _proceso(c)
    fase = pr.get("fase") or ""
    tot, hechos = len(pr.get("lotes") or []), len(pr.get("parciales_por_lote") or {})
    txt = {"preparar": "Reuniendo las fuentes",
           "lotes": f"Agrupando fuentes en clusters: lote {min(hechos + 1, tot)} de {tot}",
           "fusion": f"Uniendo clusters repetidos entre lotes ({sum(len(v) for v in (pr.get('parciales_por_lote') or {}).values())} parciales)",
           "lectura": "Escribiendo la lectura estratégica", "guardar": "Guardando las iniciativas"}.get(fase, "Preparando")
    pct = {"preparar": 3, "fusion": 85, "lectura": 92, "guardar": 97}.get(fase, 5 + round(80 * hechos / tot) if tot else 5)
    return {"texto": txt, "pct": pct, "fase": fase, "error": pr.get("error") or "", "estado": pr.get("estado") or ""}


def consolidar_en_fondo(cid: int, uid: int) -> None:
    """Corre los pasos que falten. Cada paso se guarda; un error deja el avance para continuar después."""
    import logging
    from ..db import SessionLocal
    log = logging.getLogger("bitacora.circulo")
    with SessionLocal() as db:
        c, u = db.get(CirculoInnovacion, cid), db.get(Usuario, uid)
        if not c or not u:
            return
        try:
            consolidar(db, c, u)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            c = db.get(CirculoInnovacion, cid)
            log.warning("Consolidación del círculo %s detenida en «%s»: %s: %s", cid, _proceso(c).get("fase"), type(e).__name__, e)
            pr = _proceso(c)
            msg = str(e)[:200] if isinstance(e, (ia.IANoDisponible, ValueError)) else "La IA no respondió a tiempo."
            pr.update(estado="error", error=msg + " El avance quedó guardado: al reintentar sigue desde ese paso.")
            _guardar_proceso(db, c, pr)


def _pedir(prompt: str, max_tokens: int, system: str | None) -> dict:
    """Una llamada corta a la IA con reintentos y espera creciente (5 s, 20 s)."""
    import time as _t
    ultimo = None
    for k in range(REINTENTOS):
        try:
            res, _meta = ia.cliente().pedir_json(prompt, max_tokens=max_tokens, system=system)
            return res if isinstance(res, dict) else {}
        except ia.IANoDisponible:
            raise
        except Exception as e:  # noqa: BLE001
            ultimo = e
            if k < REINTENTOS - 1:
                _t.sleep(5 * (4 ** k) if not _en_pruebas() else 0)
    raise ultimo  # type: ignore[misc]


def _en_pruebas() -> bool:
    import sys
    return "pytest" in sys.modules


def _texto_fuente(cod: str, x) -> str:
    t = cod[0]
    if t == "I":
        return f"- {cod} | idea ({x.estado}) | {x.titulo} | problema: {x.problema[:200]} | beneficio: {(x.beneficio or '')[:120]}"
    if t == "H":
        return (f"- {cod} | voz del cliente · {x.sesion.cliente_nombre or 'cliente'} | {x.cuadrante} | {x.tema}"
                + (f" | trabajo: {x.trabajo[:140]}" if x.trabajo else "") + (f" | oportunidad: {x.oportunidad[:140]}" if x.oportunidad else "")
                + f" | «{x.cita[:140]}»")
    if t == "O":
        return f"- {cod} | objeción · {x.sesion.cliente_nombre or 'cliente'} | {x.tipo} | «{x.cita[:150]}»"
    return f"- {cod} | benchmark · {x.sesion.competidor.nombre} | {x.tipo} | {x.titulo} | {x.detalle[:160]}"


def _cargar_fuentes(db: Session, codigos: list[str]) -> dict[str, object]:
    por = {"I": Idea, "H": Hallazgo, "O": Objecion, "B": InsightBenchmark}
    out = {}
    for t, modelo in por.items():
        ids = [int(c_[1:]) for c_ in codigos if c_[0] == t]
        for x in db.scalars(select(modelo).where(modelo.id.in_(ids))) if ids else []:
            out[f"{t}{x.id}"] = x
    return out


def _cluster(it: dict, validos: set[str], mcis: dict) -> dict | None:
    if not isinstance(it, dict) or not it.get("titulo"):
        return None
    fu = it.get("fuentes")
    if isinstance(fu, dict):  # formato anterior: {"ideas":["I1"], "hallazgos":["H3"], ...}
        fu = [x for v in fu.values() for x in (v or [])]
    cods = []
    for x in fu or []:
        k = str(x).strip().upper()
        if k in validos and k not in cods:
            cods.append(k)
    if not cods:
        return None
    def n(v, d=3):
        try:
            return max(1, min(5, int(v)))
        except (TypeError, ValueError):
            return d
    cita = str(it.get("cita") or "").strip().upper()
    return {"titulo": str(it["titulo"])[:200], "descripcion": str(it.get("descripcion") or "")[:1500],
            "impacto": n(it.get("impacto")), "esfuerzo": n(it.get("esfuerzo")),
            "mci": str(it.get("mci") or "") if str(it.get("mci") or "") in mcis else "",
            "fuentes": cods, "cita": cita if cita in cods else ""}


INSTRUCCIONES = """Agrupa en CLUSTERS (iniciativas) las fuentes de abajo: ideas del equipo (I), voz del cliente (H),
objeciones de ventas (O) y conclusiones del benchmark de competidores (B). Un cluster junta todo lo que habla del
MISMO problema u oportunidad.
- NO hay límite de clusters: uno por cada problema u oportunidad distinta con evidencia, aunque lo sostenga una sola
  fuente. No fuerces uniones de temas distintos y no dejes fuera fuentes que señalan algo distinto a lo demás.
- Pon en cada cluster TODAS sus fuentes (códigos). Cada fuente en un solo cluster. No inventes clusters sin fuentes.
- Por cluster: título corto, descripción de 1-2 frases (qué se haría), impacto 1-5 y esfuerzo 1-5 (por la
  evidencia), la MCI que más mueve (clave de la lista) y como cita el código H u O más representativo."""


def consolidar(db: Session, c: CirculoInnovacion, usuario: Usuario) -> CirculoInnovacion:
    """Ejecuta (o continúa) los pasos de la consolidación. Cada paso deja su resultado guardado."""
    pr = _proceso(c)
    if pr.get("estado") != "corriendo":
        marcar_consolidando(c, reanudar=True)
        pr = _proceso(c)
    mcis = {m.clave: m for m in db.scalars(select(Mci).where(Mci.activo.is_(True)))}
    lm = "\n".join(f"- {m.clave} | {m.area.nombre} | {m.nombre}" for m in mcis.values())
    area = db.scalar(select(Area).where(Area.clave == "innovacion"))
    system = diagnostico.system_area(diagnostico.prompt_vigente(db, area) if area else None)

    # 1) preparar: qué fuentes entran (se fija la lista para que un reinicio use exactamente las mismas)
    if pr.get("fase") == "preparar" or not pr.get("lotes"):
        f = fuentes(db)
        disponibles = {k: len(f[k]) for k in TOPES}
        cods = ([f"H{x.id}" for x in f["hallazgos"][:TOPES["hallazgos"]]] + [f"O{x.id}" for x in f["objeciones"][:TOPES["objeciones"]]]
                + [f"I{x.id}" for x in f["ideas"][:TOPES["ideas"]]] + [f"B{x.id}" for x in f["benchmark"][:TOPES["benchmark"]]])
        enviadas = {k: sum(1 for x in cods if x[0] == k[0].upper()) for k in TOPES}
        enviadas["hallazgos"] = sum(1 for x in cods if x[0] == "H")
        # lotes mezclados por tipo para que cada lote pueda juntar voz del cliente con ideas y benchmark
        por_tipo = {t: [x for x in cods if x[0] == t] for t in "HOIB"}
        n_lotes = max(1, -(-len(cods) // LOTE))
        lotes = [[] for _ in range(n_lotes)]
        k = 0
        for t in "HOIB":
            for x in por_tipo[t]:
                lotes[k % n_lotes].append(x)
                k += 1
        pr.update(fase="lotes" if cods else "guardar", lotes=[l_ for l_ in lotes if l_], parciales_por_lote={},
                  disponibles=disponibles, enviadas=enviadas, aprobadas=f["aprobadas"],
                  fuentes_conteo={"ideas": len(f["ideas"]), "aprobadas": f["aprobadas"], "hallazgos": len(f["hallazgos"]),
                                  "objeciones": len(f["objeciones"]), "quejas": 0, "benchmark": len(f["benchmark"])})
        _guardar_proceso(db, c, pr)

    # 2) lotes: cada uno es una llamada corta; se guarda en cuanto termina
    lotes = pr.get("lotes") or []
    if pr.get("fase") == "lotes":
        hechos = pr.setdefault("parciales_por_lote", {})
        i = 0
        while i < len(lotes):
            if str(i) in hechos:
                i += 1
                continue
            lote = lotes[i]
            fx = _cargar_fuentes(db, lote)
            lote = [x for x in lote if x in fx]
            solo_uno = len(lotes) == 1
            prompt = f"""{INSTRUCCIONES}
{'Además da una lectura estratégica (5-7 frases): qué clusters atacan el mismo riesgo, cuáles compiten por la misma capacidad, qué aprobarías ya y qué con condición; y lista las ideas que no consolidaste con el motivo.' if solo_uno else ''}

<datos>
MCI (clave | área | nombre):
{lm}
Fuentes (lote {i + 1} de {len(lotes)}):
{chr(10).join(_texto_fuente(x, fx[x]) for x in lote)}
</datos>

JSON: {{"clusters":[{{"titulo":"...","descripcion":"...","impacto":4,"esfuerzo":2,"mci":"clave","fuentes":["H3","I1","B2"],"cita":"H3"}}]{',"lectura":"...","sueltas":[{"idea":"I7","motivo":"..."}]' if solo_uno else ''}}}
Ordénalos de mayor a menor evidencia."""
            try:
                res = _pedir(prompt, 8000, system)
            except ValueError:
                # respuesta incompleta (demasiados clusters para una respuesta): se parte el lote y se sigue
                if len(lote) < 6:
                    raise
                mitad = len(lote) // 2
                lotes[i:i + 1] = [lote[:mitad], lote[mitad:]]
                pr["lotes"] = lotes
                _guardar_proceso(db, c, pr)
                continue
            validos = set(lote)
            cl = [x for x in (_cluster(it, validos, mcis) for it in (res.get("clusters") or res.get("iniciativas") or [])) if x]
            hechos[str(i)] = cl
            if solo_uno:
                pr["lectura"] = str(res.get("lectura") or "")[:3000]
                pr["sueltas_ia"] = res.get("sueltas") or []
            _guardar_proceso(db, c, pr)
            i += 1
        pr["fase"] = "fusion" if len(lotes) > 1 else ("guardar" if pr.get("lectura") is not None and "lectura" in pr else "lectura")
        _guardar_proceso(db, c, pr)

    # 3) fusión entre lotes: solo títulos (cabe aunque sean cientos); el código une las fuentes
    if pr.get("fase") == "fusion":
        parciales = [x for k in sorted(pr["parciales_por_lote"], key=int) for x in pr["parciales_por_lote"][k]]
        lista = "\n".join(f"- C{n + 1} | {x['titulo']} | {x['descripcion'][:110]}" for n, x in enumerate(parciales))
        try:
            res = _pedir(f"""Estos clusters salieron de analizar las fuentes por lotes; algunos hablan del MISMO problema u
    oportunidad porque venían de lotes distintos. Indica cuáles se unen. Solo une los que de verdad son el mismo tema;
    los que no menciones se quedan como están. Para cada unión da el título y la descripción del cluster unido, impacto y
    esfuerzo 1-5 y la MCI (clave).
    
    MCI: {', '.join(mcis)}
    Clusters:
    {lista}
    
    JSON: {{"uniones":[{{"une":["C1","C7"],"titulo":"...","descripcion":"...","impacto":4,"esfuerzo":2,"mci":"clave"}}]}}""", 6000, system)
        except ValueError:  # si la fusión no se pudo leer, se quedan los clusters de cada lote (no se pierde nada)
            res = {"uniones": []}
        usados, finales = set(), []
        for u_ in res.get("uniones") or []:
            if not isinstance(u_, dict):
                continue
            idx = []
            for x in u_.get("une") or []:
                try:
                    j = int(str(x).upper().lstrip("C")) - 1
                except ValueError:
                    continue
                if 0 <= j < len(parciales) and j not in usados and j not in idx:
                    idx.append(j)
            if len(idx) < 2:
                continue
            usados |= set(idx)
            partes = [parciales[j] for j in idx]
            fus = list(dict.fromkeys(x for p_ in partes for x in p_["fuentes"]))
            base = max(partes, key=lambda p_: len(p_["fuentes"]))
            it = {**base, "titulo": u_.get("titulo") or base["titulo"], "descripcion": u_.get("descripcion") or base["descripcion"],
                  "impacto": u_.get("impacto") or max(p_["impacto"] for p_ in partes),
                  "esfuerzo": u_.get("esfuerzo") or max(p_["esfuerzo"] for p_ in partes),
                  "mci": u_.get("mci") or base["mci"], "fuentes": fus}
            cl = _cluster(it, set(fus), mcis)
            if cl:
                cl["cita"] = cl["cita"] or base.get("cita", "")
                finales.append(cl)
        finales += [x for j, x in enumerate(parciales) if j not in usados]
        pr.update(fase="lectura", fusionados=finales)
        _guardar_proceso(db, c, pr)

    # 4) lectura estratégica (si falla no detiene nada: las iniciativas valen sin ella)
    if pr.get("fase") == "lectura":
        finales = pr.get("fusionados") or [x for v in (pr.get("parciales_por_lote") or {}).values() for x in v]
        top = sorted(finales, key=lambda x: -len(x["fuentes"]))[:30]
        try:
            res = _pedir("Para el Círculo de Innovación de OneCore, da una lectura estratégica (5-7 frases) de estos clusters: "
                         "qué atacan el mismo riesgo, cuáles compiten por la misma capacidad, qué aprobarías ya y qué con condición.\n"
                         + "\n".join(f"- {x['titulo']} ({len(x['fuentes'])} fuentes, impacto {x['impacto']}, esfuerzo {x['esfuerzo']})" for x in top)
                         + '\nJSON: {"lectura":"..."}', 1500, system)
            pr["lectura"] = str(res.get("lectura") or "")[:3000]
        except Exception:  # noqa: BLE001
            pr["lectura"] = ""
        pr["fase"] = "guardar"
        _guardar_proceso(db, c, pr)

    # 5) guardar las iniciativas (rápido, sin IA)
    finales = pr.get("fusionados") or [x for k in sorted((pr.get("parciales_por_lote") or {}), key=int)
                                       for x in pr["parciales_por_lote"][k]]
    for ini in list(c.iniciativas):
        for v in list(ini.votos):
            db.delete(v)
        db.delete(ini)
    db.flush()
    todos = [x for cl in finales for x in cl["fuentes"]]
    fx = _cargar_fuentes(db, list(dict.fromkeys(todos + [x for l_ in lotes for x in l_ if x[0] == "I"])))
    nombre = {"I": "ideas", "H": "hallazgos", "O": "objeciones", "B": "benchmark"}
    for k, cl in enumerate(finales, 1):
        fs = {"ideas": [], "hallazgos": [], "objeciones": [], "quejas": [], "benchmark": []}
        for x in cl["fuentes"]:
            if x in fx:
                fs[nombre[x[0]]].append(int(x[1:]))
        if not any(fs.values()):
            continue
        ct = cl.get("cita") or next((x for x in cl["fuentes"] if x[0] in "HO"), "") or cl["fuentes"][0]
        o_ = fx.get(ct)
        cita = (getattr(o_, "cita", "") or getattr(o_, "titulo", "") or "") if o_ else ""
        m = mcis.get(cl.get("mci") or "")
        db.add(Iniciativa(circulo_id=c.id, orden=k, titulo=cl["titulo"], descripcion=cl["descripcion"],
                          impacto=cl["impacto"], esfuerzo=cl["esfuerzo"], cuadrante=ia.cuadrante(cl["impacto"], cl["esfuerzo"]),
                          mci_id=m.id if m else None, fuentes=fs, cita=cita[:1500]))
    db.flush()
    db.refresh(c)
    for k, x in enumerate(ranking(db, c), 1):
        x["ini"].orden = k
    # ideas que no quedaron en ningún cluster
    en_cluster = {x for x in todos if x[0] == "I"}
    sueltas = []
    for s_ in pr.get("sueltas_ia") or []:
        if isinstance(s_, dict) and str(s_.get("idea") or "").upper() in fx:
            sueltas.append({"idea_id": int(str(s_["idea"]).upper()[1:]), "motivo": str(s_.get("motivo") or "")[:300]})
    vistas = {s_["idea_id"] for s_ in sueltas}
    for x in [x for l_ in lotes for x in l_ if x[0] == "I"]:
        if x not in en_cluster and int(x[1:]) not in vistas:
            sueltas.append({"idea_id": int(x[1:]), "motivo": "No se relacionó con las demás fuentes."})
    usadas = {v: sum(1 for x in set(todos) if x[0] == k) for k, v in nombre.items()}
    n = len(c.iniciativas)
    pr.update(estado="listo", fase="listo", lotes_total=len(lotes), parciales_por_lote={}, fusionados=[], lotes=[])
    from sqlalchemy.orm.attributes import flag_modified
    c.analisis = {"lectura": pr.get("lectura") or "", "sueltas": sueltas[:60], "modelo": "progresivo",
                  "fuentes": pr.get("fuentes_conteo") or {}, "usadas": usadas, "disponibles": pr.get("disponibles") or {},
                  "enviadas": pr.get("enviadas") or {}, "proceso": {k: v for k, v in pr.items() if k in ("estado", "fase", "inicio", "lotes_total")}}
    flag_modified(c, "analisis")
    c.estado = "votacion" if n else "preparacion"
    auditar(db, "consolidar", "circulo", c.id, usuario.id, iniciativas=n, lotes=len(lotes))
    db.commit()
    return c


def mis_puntos(db: Session, c: CirculoInnovacion, uid: int) -> dict[int, int]:
    ids = [i.id for i in c.iniciativas]
    return {v.iniciativa_id: v.puntos for v in db.scalars(select(Voto).where(Voto.usuario_id == uid,
                                                                             Voto.iniciativa_id.in_(ids)))} if ids else {}


def votar(db: Session, c: CirculoInnovacion, ini: Iniciativa, u: Usuario, puntos: int) -> str | None:
    if c.estado != "votacion":
        return "La votación no está abierta."
    puntos = max(0, min(c.max_por_iniciativa, puntos))
    mios = mis_puntos(db, c, u.id)
    usados = sum(v for k, v in mios.items() if k != ini.id)
    if usados + puntos > c.puntos_por_persona:
        return f"Solo te quedan {c.puntos_por_persona - usados} punto(s)."
    v = db.scalar(select(Voto).where(Voto.iniciativa_id == ini.id, Voto.usuario_id == u.id))
    if v:
        v.puntos = puntos
    else:
        db.add(Voto(iniciativa_id=ini.id, usuario_id=u.id, puntos=puntos))
    db.commit()
    return None


def conteo(c: CirculoInnovacion) -> list[tuple[Iniciativa, int]]:
    return sorted(((i, sum(v.puntos for v in i.votos)) for i in c.iniciativas), key=lambda x: (-x[1], x[0].orden))


def votantes(c: CirculoInnovacion) -> set[int]:
    return {v.usuario_id for i in c.iniciativas for v in i.votos if v.puntos > 0}


def decidir(db: Session, c: CirculoInnovacion, u: Usuario, decisiones: dict[int, dict]) -> int:
    creadas = 0
    innov = db.scalar(select(Area).where(Area.clave == "innovacion"))
    for ini in c.iniciativas:
        d = decisiones.get(ini.id)
        if not d:
            continue
        ini.decision = d["decision"]
        ini.responsable_id = d.get("responsable_id")
        ini.primera_revision = d.get("primera_revision")
        if ini.decision in ("estrategia", "proyecto") and not ini.estrategia_id:
            area_id = ini.mci.area_id if ini.mci else (innov.id if innov else None)
            if area_id is None:
                continue
            est = Estrategia(area_id=area_id, mci_id=ini.mci_id, nombre=(("Proyecto: " if ini.decision == "proyecto" else "")
                                                                          + ini.titulo)[:200],
                             descripcion=ini.descripcion, hipotesis=f"Decidida en {c.nombre} con evidencia de "
                             f"{len(ini.fuentes.get('ideas', []))} ideas, {len(ini.fuentes.get('hallazgos', []))} "
                             f"hallazgos de clientes, {len(ini.fuentes.get('objeciones', []))} objeciones, "
                             f"{len(ini.fuentes.get('quejas', []))} quejas o tareas de clientes y "
                             f"{len(ini.fuentes.get('benchmark', []))} conclusiones de benchmark.",
                             responsable_id=ini.responsable_id, seguimiento="semanal", creado_por=u.id)
            db.add(est)
            db.flush()
            db.add(EstrategiaEvento(estrategia_id=est.id, tipo="creada", estado_nuevo="propuesta",
                                    motivo=f"Iniciativa #{ini.orden} del {c.nombre}.", usuario_id=u.id))
            catalogo.cambiar_estado_estrategia(db, est, "activa", f"Aprobada por votación en el {c.nombre}.", u.id)
            ini.estrategia_id = est.id
            creadas += 1
            autores = set()
            for iid in ini.fuentes.get("ideas", []):
                idea = db.get(Idea, iid)
                if idea:
                    idea.estado = "en_curso"
                    autores.add(idea.autor_id)
            if autores:
                resp = db.get(Usuario, ini.responsable_id) if ini.responsable_id else None
                acciones.crear(db, tipo="correo", origen="circulo", titulo=f"Tu idea avanza: {ini.titulo}",
                               destinatarios=list(autores), asunto="Tu idea fue aprobada en el Círculo de Innovación",
                               cuerpo=(f"Tu idea forma parte de la iniciativa «{ini.titulo}», aprobada como {ini.decision} "
                                       f"en el {c.nombre}. La sigue {resp.nombre if resp else 'Dirección'}."),
                               entidad_tipo="estrategia", entidad_id=est.id, auto=True, creado_por=u.id)
    c.estado = "cerrado"
    auditar(db, "decidir", "circulo", c.id, u.id, estrategias=creadas)
    db.commit()
    return creadas
