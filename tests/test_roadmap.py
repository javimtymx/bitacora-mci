"""Roadmap de valor: lienzo maestro consolidado por bloque, oportunidad, sprints de valor, versiones y proyecto."""
import re

from sqlalchemy import select

from app.models import (CirculoInnovacion, Iniciativa, LienzoMaestro, Proyecto, PropuestaValor, RoadmapTarjeta,
                        RoadmapVersion, Usuario)
from app.services import ia
from app.services import roadmap_valor as rv
from app.services.util import hoy


class IAInteligente:
    """Responde según la tarea: agrupa por la primera palabra (lo que se dice igual se fusiona), nombra sprints y
    extrae perfiles ligeros."""
    disponible = True

    def __init__(self):
        self.llamadas = []

    def pedir_json(self, prompt, rapido=False, max_tokens=1500, system=None):
        self.llamadas.append(prompt[:60])
        if "Agrupa estos elementos" in prompt:
            items = re.findall(r"^(\d+)\. (.+)$", prompt, re.M)
            grupos: dict[str, list[int]] = {}
            for n, t in items:
                grupos.setdefault(t.split()[0].lower(), []).append(int(n))
            return {"grupos": [{"texto": f"Maestro {k}", "miembros": ms} for k, ms in grupos.items()]}, {"modelo": "fake"}
        if "Aún no tienen propuesta" in prompt:
            return {"clusters": [{"n": 1, "trabajos": [{"texto": "Consultar reportes sin pedirlos", "importancia": 3}],
                                  "frustraciones": [{"texto": "Reportes tardan días", "severidad": 3, "frecuencia": "media"}],
                                  "alegrias": [{"texto": "Tableros propios"}]}]}, {"modelo": "fake"}
        if "sprints de valor del roadmap" in prompt:
            n = len(re.findall(r"^\d+\. Épicas:", prompt, re.M))
            return {"sprints": [{"n": i + 1, "titulo": f"Resultado {i + 1}", "resultado": "El cliente logra algo medible",
                                 "indicador": "Reducción de días", "carril": "Smart Files"} for i in range(n)]}, {"modelo": "fake"}
        return {}, {"modelo": "fake"}


def _hist(n, est="M"):
    return [{"id": f"E1-H{k}", "como": "Analista", "quiero": f"acción {k}", "para": "beneficio", "criterios": ["Dado…, cuando…, entonces…"],
             "prioridad": "must", "estimacion": est, "pantalla": "Expediente", "datos": []} for k in range(1, n + 1)]


def _pv(db, c, orden, titulo, frus, epicas, resuelto="no"):
    ini = Iniciativa(circulo_id=c.id, orden=orden, titulo=titulo, descripcion=titulo, impacto=4, esfuerzo=3, fuentes={})
    db.add(ini)
    db.flush()
    pv = PropuestaValor(iniciativa_id=ini.id, version=1, estado="listo", etapas={},
                        evidencia=[{"c": f"H{orden}", "tipo": "hallazgo", "texto": "x", "cita": "no cuadra", "origen": f"Retención · Cliente {orden}", "url": ""},
                                   {"c": f"O{orden}", "tipo": "objecion", "texto": "x", "cita": "caro", "origen": f"Venta · Prospecto {orden}", "url": ""},
                                   {"c": "B1", "tipo": "benchmark", "texto": "x", "cita": "", "origen": "Competidor X", "url": ""}],
                        perfil={"trabajos": [{"id": "J1", "texto": "Cerrar el mes sin observaciones", "tipo": "funcional", "importancia": 5,
                                              "resuelto": "parcial", "evidencia": [f"H{orden}"]}],
                                "frustraciones": [{"id": f"F{k}", "texto": t, "severidad": 5, "frecuencia": "alta", "resuelto": resuelto,
                                                   "evidencia": [f"H{orden}", f"O{orden}", "B1"]} for k, t in enumerate(frus, 1)],
                                "alegrias": [{"id": "A1", "texto": "Aviso automático de faltantes", "tipo": "deseada", "resuelto": "no", "evidencia": [f"H{orden}"]}]},
                        mapa={"diferenciador": f"Diferenciador {orden}", "productos": [{"id": "P1", "nombre": "Motor de reglas", "descripcion": "",
                                                                                     "tipo": "funcion", "modulo": "Smart Files"}],
                              "aliviadores": [{"id": "AL1", "texto": "Validación al cargar", "alivia": ["F1"], "producto": "P1", "como": ""}],
                              "creadores": [{"id": "CR1", "texto": "Alertas automáticas", "crea": ["A1"], "producto": "P1"}], "hipotesis": []},
                        epicas={"funciones": [{"id": "FN1", "nombre": "Reglas", "descripcion": "", "producto": "P1"}],
                                "epicas": [{"id": f"E{k}", "nombre": n, "objetivo": f"Objetivo {n}", "funciones": ["FN1"], "atiende": ["F1", "J1"],
                                            "prioridad": "must", "usuarios": [], "metrica": "días", "historias": _hist(2)} for k, n in enumerate(epicas, 1)]})
    db.add(pv)
    db.commit()
    return ini, pv


def _datos(db):
    c = CirculoInnovacion(mes=hoy().strftime("%Y-%m"), nombre="Círculo", estado="decisiones")
    db.add(c)
    db.flush()
    _pv(db, c, 1, "Validador al cargar", ["Faltantes falsos en el reporte", "Retrabajo al cargar"], ["Motor de reglas documentales"])
    _pv(db, c, 2, "Reporte de faltantes confiable", ["Faltantes que sí están marcados"], ["Motor de reglas compartido", "Reporte confiable"])
    _pv(db, c, 3, "Checklist documental", ["Faltantes sin responsable"], ["Checklist configurable"], resuelto="parcial")
    sin = Iniciativa(circulo_id=c.id, orden=4, titulo="Reportes autoservicio", descripcion="El cliente quiere sus propios reportes",
                     impacto=3, esfuerzo=3, fuentes={})
    db.add(sin)
    db.commit()
    return c


def test_lienzo_roadmap_versiones_y_proyecto(admin, manuel, db, monkeypatch):
    f = IAInteligente()
    ia.set_cliente(f)
    try:
        _datos(db)
        assert "Aún no hay roadmap" in admin.get("/roadmap").text
        if not db.scalar(select(Usuario).where(Usuario.email == "mcoronado@onecore.mx")).es_direccion:
            assert manuel.post("/roadmap/recalcular").status_code == 403  # recalcular y decidir: Dirección
        admin.post("/roadmap/recalcular", data={"motivo": "Primer roadmap"})
        db.expire_all()
        lz = db.scalar(select(LienzoMaestro))
        assert lz.estado == "listo", (lz.error, lz.progreso.get("etapas"))
        # 1. lienzo maestro: cada componente en su bloque, lo repetido se fusiona y conserva su evidencia
        frus = lz.bloques["frustraciones"]
        faltantes = next(e for e in frus if e["texto"] == "Maestro faltantes")
        assert len(faltantes["miembros"]) == 3 and len(faltantes["iniciativas"]) == 3
        assert faltantes["encaje"] in ("hueco", "parcial") and faltantes["frena_ventas"] and faltantes["competencia"] == "paridad"
        assert faltantes["clientes"] >= 3 and faltantes["oportunidad"] > 0
        assert any(e.get("hipotesis") for e in frus)  # el cluster sin propuesta entró con extracción ligera
        assert {b for b, *_ in rv.BLOQUES} <= set(lz.bloques)
        al = lz.bloques["aliviadores"][0]
        assert al["atiende"]  # el aliviador quedó ligado a las frustraciones maestras
        # épicas: las que dicen lo mismo entre clusters se fusionan (fundación)
        motor = next(e for e in lz.epicas if e["nombre"] == "Maestro motor")
        assert len(motor["miembros"]) == 2 and motor["fundacion"]
        # 2. propuesta en borrador: no se aplica sola
        v = db.scalar(select(RoadmapVersion))
        assert v.estado == "borrador" and v.cambios and all(c["tipo"] == "nueva" for c in v.cambios)
        assert db.scalar(select(RoadmapTarjeta)) is None
        html = admin.get("/roadmap?tab=versiones").text
        assert "Propuesta v1 de GuardIA" in html and "Resultado 1" in html
        admin.post(f"/roadmap/versiones/{v.id}/aplicar", data={"cambio": [c["clave"] for c in v.cambios]})
        db.expire_all()
        ts = list(db.scalars(select(RoadmapTarjeta)))
        assert ts and all(t.estado == "propuesta" for t in ts)
        assert any(len(t.iniciativas) >= 2 for t in ts)  # un sprint de valor cruza clusters
        html = admin.get("/roadmap").text
        assert "rm-card" in html and "Madurez de valor por módulo" in html
        assert "<svg" in admin.get("/roadmap?tab=mapa").text and "Maestro faltantes" in admin.get("/roadmap?tab=lienzo").text
        assert admin.get("/roadmap/presentar").status_code == 200
        # 3. aprobar: queda fija; el recálculo no la toca ni reutiliza sus épicas
        t = max(ts, key=lambda t: float(t.valor))
        admin.post(f"/roadmap/tarjetas/{t.id}/decidir", data={"accion": "aprobar"})
        miembros = {k for e in t.epicas for k in e["miembros"]}
        admin.post("/roadmap/recalcular", data={"motivo": "Segundo"})
        db.expire_all()
        v2 = db.scalar(select(RoadmapVersion).where(RoadmapVersion.version == 2))
        assert v2.estado == "borrador"
        assert not any(set(k for e in s["epicas"] for k in e["miembros"]) & miembros for s in v2.propuesta)
        assert all(c["tarjeta"] != t.id for c in v2.cambios)  # lo aprobado no aparece como cambio
        # 4. editar épicas recalcula valor y esfuerzo
        if len(t.epicas) > 1:
            antes = float(t.esfuerzo)
            admin.post(f"/roadmap/tarjetas/{t.id}/epicas", data={"quitar": t.epicas[-1]["id"]})
            db.expire_all()
            t = db.get(RoadmapTarjeta, t.id)
            assert float(t.esfuerzo) < antes
        # 5. convertir en proyecto: historias como tareas y el avance regresa al roadmap
        n_hist = sum(len(e.get("historias") or []) for e in t.epicas)
        r = admin.post(f"/roadmap/tarjetas/{t.id}/proyecto", follow_redirects=False)
        db.expire_all()
        t = db.get(RoadmapTarjeta, t.id)
        p = db.get(Proyecto, t.proyecto_id)
        assert t.estado == "proyecto" and p and len(p.tareas) == n_hist and "#datos" in r.headers["location"]
        assert f"PR-{p.id}" in admin.get("/roadmap").text
        assert admin.get(f"/roadmap/tarjetas/{t.id}").status_code == 200
    finally:
        ia.set_cliente(None)


def test_oportunidad_y_consolidar_por_lotes(monkeypatch):
    # lo importante y sin resolver gana a lo importante y resuelto
    assert rv.oportunidad(10, 0, 1, 1, 1, False, False) > rv.oportunidad(10, 1, 1, 1, 1, False, False)
    # más clientes, más fuentes y frenar ventas lo empujan
    assert rv.oportunidad(8, 0, 6, 3, 3, True, True) > rv.oportunidad(8, 0, 1, 1, 1, False, False)
    f = IAInteligente()
    ia.set_cliente(f)
    monkeypatch.setattr(rv, "LOTE", 5)
    try:
        textos = [f"{w} texto {i}" for i, w in enumerate(["alfa", "beta"] * 7)]
        grupos = rv.consolidar(textos, "frustraciones")
        assert sorted(i for _, ms in grupos for i in ms) == list(range(14))  # cada elemento en un solo grupo
        assert len(grupos) <= 4 and len(f.llamadas) > 1  # por lotes y luego une los grupos de los lotes
    finally:
        ia.set_cliente(None)
