"""Proyectos de software y GuardIA Projects: etapas con checklist validado en el servidor, entregas con QA, VoBo
firmado e implementación, tickets ↔ proyectos, semana del equipo y daily."""
from datetime import date, timedelta

from sqlalchemy import select

from app.models import (ChecklistPunto, Daily, Entrega, PlanDiario, Proyecto, Sprint, Tarea, Ticket, Usuario)
from app.services import proyectos as pj
from app.services.util import hoy

JSON = {"Accept": "application/json"}


def _u(db, email):
    return db.scalar(select(Usuario).where(Usuario.email == email))


def _acceso(db, *emails):
    for e in emails:
        x = _u(db, e)
        x.menus_extra = list(x.menus_extra or []) + ["proyectos"]
        x.es_ingeniero = True
    db.commit()


def _completar(c, db, p, transicion, archivo=False):
    puntos = pj.plantilla(db, transicion)
    db.commit()
    for pt in puntos:
        datos = {"nota": "listo", "vinculo": "https://drive.example/plan" if pt.evidencia and not archivo else ""}
        files = {"archivo": ("evidencia.pdf", b"%PDF-1.4 evidencia", "application/pdf")} if pt.evidencia and archivo else None
        r = c.post(f"/proyectos/{p.id}/checklist/{pt.id}", data=datos, files=files)
        assert r.status_code in (200, 303)


def _ticket(db, titulo="Descarga masiva de reportes SAFE", **kw):
    autor = _u(db, "mcoronado@onecore.mx")
    t = Ticket(titulo=titulo, descripcion="Los clientes necesitan descargar todos los reportes de un periodo.",
               esperado="Un ZIP con todos los PDF", creado_por=autor.id, estado=kw.pop("estado", "pendiente"), **kw)
    db.add(t)
    db.commit()
    return t


def test_flujo_completo_de_etapas_con_checklist_entregas_vobo_e_implementacion(admin, manuel, mario, db):
    _acceso(db, "mcoronado@onecore.mx", "mpineda@onecore.mx")
    manuel.post("/proyectos", data={"nombre": "Integración de reportes SAFE con Files"})
    p = db.scalar(select(Proyecto))
    assert p.etapa == "backlog"  # borrador: solo pide el nombre
    # Backlog → Planeación: el servidor dice exactamente qué falta
    r = manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON)
    assert r.status_code == 400
    faltan = r.json()["faltan"]
    assert "Registrar el objetivo del proyecto." in faltan and any("Evidencia de la decisión" in x for x in faltan)
    manuel.post(f"/proyectos/{p.id}/datos", data={"nombre": p.nombre, "objetivo": "Que el cliente baje sus reportes en un ZIP",
                                                    "area": "Operaciones"})
    _completar(manuel, db, p, "backlog>planeacion")
    assert manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["etapa"] == "planeacion"
    # Planeación → Desarrollo: alcance, responsable, fechas, criterios, sprint y plan aprobado (con archivo)
    db.expire_all()
    assert "Crear el plan inicial: al menos un sprint con fechas." in pj.faltantes(db, db.get(Proyecto, p.id))
    hoy_ = hoy()
    manuel.post(f"/proyectos/{p.id}/datos", data={
        "nombre": p.nombre, "objetivo": "ZIP de reportes", "area": "Operaciones", "alcance": "Descarga por periodo y RFC",
        "criterios": "Descarga 500 reportes en menos de 2 minutos", "responsable_id": _u(db, "mpineda@onecore.mx").id,
        "fecha_inicio": hoy_.isoformat(), "fecha_objetivo": (hoy_ + timedelta(days=30)).isoformat(),
        "firmantes": "Erick Garza - Operaciones\nGisela Treviño - Usuario"})
    manuel.post(f"/proyectos/{p.id}/sprints", data={"nombre": "Sprint 1", "inicio": hoy_.isoformat(),
                                                     "fin": (hoy_ + timedelta(days=13)).isoformat()})
    _completar(manuel, db, p, "planeacion>desarrollo", archivo=True)
    assert manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["etapa"] == "desarrollo"
    db.expire_all()
    p = db.get(Proyecto, p.id)
    e = p.entregas[0]  # al pasar a Desarrollo se crea la primera entrega con el sprint
    assert e.nombre == "Entrega 1" and e.sprints == [p.sprints[0].id]
    # Desarrollo → QA: versión, alcance, tarea terminada vinculada y evidencia de la versión
    manuel.post(f"/proyectos/{p.id}/tareas", data={"titulo": "Endpoint de descarga en ZIP", "sprint_id": p.sprints[0].id,
                                                    "asignado_id": _u(db, "mpineda@onecore.mx").id})
    ta = db.scalar(select(Tarea))
    falta = manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["faltan"]
    assert any("versión a probar" in x for x in falta) and any("tarea terminada" in x for x in falta)
    manuel.post(f"/proyectos-tarea/{ta.id}/mover", data={"estado": "hecho"})
    manuel.post(f"/proyectos/{p.id}/entregas/{e.id}", data={"nombre": e.nombre, "version": "2.4.0", "alcance": "Descarga ZIP",
                                                            "comprometida": "1", "sprints": [p.sprints[0].id]})
    _completar(manuel, db, p, "desarrollo>qa")
    assert manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["etapa"] == "qa"
    # QA rechaza: regresa a Desarrollo con motivo y se vuelve a pedir el checklist de salida de Desarrollo
    manuel.post(f"/proyectos/{p.id}/regresar", data={"a": "desarrollo", "motivo": "QA rechazó: el ZIP sale vacío con 0 reportes"})
    db.expire_all()
    p = db.get(Proyecto, p.id)
    assert p.etapa == "desarrollo" and p.entregas[0].etapa == "desarrollo"
    assert any("Checklist:" in x for x in pj.faltantes(db, p))
    _completar(manuel, db, p, "desarrollo>qa")
    manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON)
    manuel.post(f"/proyectos/{p.id}/entregas/{e.id}/qa", data={"casos": "1. Periodo con 500 reportes", "resultados": "OK",
                                                               "defectos": "ninguno"})
    _completar(manuel, db, p, "qa>vobo")
    assert manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["etapa"] == "vobo"
    # VoBo: solo una persona autorizada de Operaciones; exige todas las firmas requeridas
    doc = {"documento": ("vobo.pdf", b"%PDF-1.4 firmado", "application/pdf")}
    manuel.post(f"/proyectos/{p.id}/entregas/{e.id}/vobo", data={"firmas": ["Erick Garza"]}, files=doc)
    db.expire_all()
    assert not db.get(Entrega, e.id).vobo
    _u(db, "mpineda@onecore.mx").autoriza_vobo = True
    db.commit()
    mario.post(f"/proyectos/{p.id}/entregas/{e.id}/vobo", data={"firmas": ["Erick Garza"]}, files=doc)
    db.expire_all()
    _completar(manuel, db, p, "vobo>implementacion")
    falta = manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["faltan"]
    assert any("faltan las firmas de Gisela Treviño" in x for x in falta)
    mario.post(f"/proyectos/{p.id}/entregas/{e.id}/vobo", data={"firmas": ["Erick Garza", "Gisela Treviño"]}, files=doc)
    assert manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["etapa"] == "implementacion"
    # si cambia la versión aprobada, el VoBo pasa al historial y regresa a VoBo
    manuel.post(f"/proyectos/{p.id}/entregas/{e.id}", data={"nombre": e.nombre, "version": "2.4.1", "alcance": "Descarga ZIP",
                                                            "comprometida": "1", "sprints": [p.sprints[0].id]})
    db.expire_all()
    e = db.get(Entrega, e.id)
    assert e.vobo == {} and len(e.vobo_historial) == 2 and e.etapa == "vobo" and db.get(Proyecto, p.id).etapa == "vobo"
    mario.post(f"/proyectos/{p.id}/entregas/{e.id}/vobo", data={"firmas": ["Erick Garza", "Gisela Treviño"]}, files=doc)
    _completar(manuel, db, p, "vobo>implementacion")
    manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON)
    # Implementación → Cerrado: datos de implementación y checklist de cierre
    manuel.post(f"/proyectos/{p.id}/entregas/{e.id}/implementacion", data={"fecha_real": hoy_.isoformat(), "version": "2.4.1",
                                                                          "validacion": "Operaciones validó con 3 clientes"})
    _completar(manuel, db, p, "implementacion>cerrado", archivo=True)
    assert manuel.post(f"/proyectos/{p.id}/avanzar", headers=JSON).json()["etapa"] == "cerrado"
    db.expire_all()
    p = db.get(Proyecto, p.id)
    assert p.cerrado_en and p.entregas[0].etapa == "implementada"
    html = manuel.get(f"/proyectos/{p.id}").text
    assert "Proyecto cerrado" in html and "QA rechazó: el ZIP sale vacío" in html  # historial
    assert "PR-%d" % p.id in manuel.get("/proyectos").text


def test_varias_entregas_el_proyecto_sigue_a_la_siguiente(admin, db):
    u = _u(db, "jmartinez@onecore.mx")
    p = pj.crear(db, u, "Portal de autoservicio")
    p.etapa = "implementacion"
    e1 = Entrega(proyecto_id=p.id, nombre="Fase 1", version="1.0", alcance="Login", etapa="implementacion", sprints=[],
                 qa={}, vobo={}, vobo_historial=[], implementacion={"fecha_real": hoy().isoformat(), "version": "1.0", "validacion": "ok"})
    e2 = Entrega(proyecto_id=p.id, nombre="Fase 2", version="", alcance="", etapa="desarrollo", sprints=[], qa={}, vobo={},
                 vobo_historial=[], implementacion={})
    db.add_all([e1, e2])
    db.commit()
    db.refresh(p)
    for pt in pj.plantilla(db, "implementacion>cerrado"):
        pj.marcar_punto(db, u, p, pt, vinculo="https://x", entrega=e1)
    assert pj.avanzar(db, u, p) == "desarrollo"  # la Fase 2 comprometida sigue: el proyecto no se cierra
    assert e1.etapa == "implementada" and pj.entrega_actual(p).id == e2.id and p.cerrado_en is None


def test_convertir_ticket_sin_duplicar_vincular_y_wip(admin, db):
    _acceso(db, "jmartinez@onecore.mx")
    t = _ticket(db, asignado_id=_u(db, "jmartinez@onecore.mx").id)
    r = admin.post(f"/tickets/{t.id}/convertir-proyecto", data={"trabajo_migrado": "true"}, follow_redirects=False)
    assert r.headers["location"].endswith("#datos")  # al crear lleva a completar los datos del proyecto
    admin.post(f"/tickets/{t.id}/convertir-proyecto", data={"trabajo_migrado": "true"})  # repetir no duplica
    db.expire_all()
    ps = db.scalars(select(Proyecto)).all()
    assert len(ps) == 1 and ps[0].nombre == t.titulo and "ZIP" in ps[0].objetivo
    t = db.get(Ticket, t.id)
    assert t.proyecto_rel == "origen" and t.trabajo_migrado and not pj.en_wip(t)  # su trabajo pasó a tareas
    t2 = _ticket(db, "Error al generar el ZIP", asignado_id=_u(db, "jmartinez@onecore.mx").id)
    h0 = admin.get(f"/tickets/{t2.id}").text  # convertir y vincular viven en la tarjeta de estado, en modales
    assert 'data-open="pj-asig"' in h0 and 'data-modo="actual"' in h0 and 'data-modo="nuevo"' in h0
    assert f"PR-{ps[0].id}" in h0.split('id="pj-asig"')[1]  # ofrece los proyectos actuales
    assert 'data-open="pj-asig"' not in admin.get(f"/tickets/{t.id}").text  # el de origen ya no se convierte
    admin.post(f"/tickets/{t2.id}/vincular-proyecto", data={"proyecto_id": ps[0].id})
    db.expire_all()
    t2 = db.get(Ticket, t2.id)
    assert t2.proyecto_rel == "vinculado" and pj.en_wip(t2)  # vinculado y activo: sí cuenta en el WIP
    html = admin.get(f"/tickets/{t2.id}").text
    assert f"PR-{ps[0].id}" in html and "Vinculado al proyecto" in html
    assert "Dio origen al proyecto" in admin.get(f"/tickets/{t.id}").text
    assert f"PR-{ps[0].id}" in admin.get("/tickets-tablero").text  # chip en la tarjeta del tablero
    sem = pj.semana(db)
    col = next(c for c in sem["columnas"] if c["u"].email == "jmartinez@onecore.mx")
    assert col["wip_tickets"] == 1  # el origen migrado no cuenta


def test_semana_demorados_hoy_y_planear(admin, db):
    _acceso(db, "jmartinez@onecore.mx")
    yo = _u(db, "jmartinez@onecore.mx")
    d = hoy()
    vencido = _ticket(db, "Ticket vencido", asignado_id=yo.id, fecha_entrega=d - timedelta(days=3))
    vence_hoy = _ticket(db, "Vence hoy", asignado_id=yo.id, fecha_entrega=d)
    p = pj.crear(db, yo, "Proyecto X")
    ta = Tarea(proyecto_id=p.id, titulo="Tarea acordada ayer", estado="en_curso", asignado_id=yo.id, creado_por=yo.id,
               descripcion="", bloqueo="")
    db.add(ta)
    db.flush()
    db.add(PlanDiario(fecha=d - timedelta(days=1), tipo="tarea", item_id=ta.id, ingeniero_id=yo.id, acordado_por=yo.id,
                      avance_esperado="", nota=""))
    db.add(PlanDiario(fecha=d - timedelta(days=1), tipo="ticket", item_id=vencido.id, ingeniero_id=yo.id, acordado_por=yo.id,
                      avance_esperado="", nota=""))
    db.commit()
    admin.post("/proyectos-semana/planear", data={"tipo": "ticket", "item_id": vencido.id})  # se atiende hoy
    db.expire_all()
    s = pj.semana(db, d)
    col = next(c for c in s["columnas"] if c["u"].id == yo.id)
    dem = {c["ref"]: c for c in col["demorados"]}
    assert set(dem[f"ONE-{vencido.id}"]["etiquetas"]) == {"Entrega vencida", "Pendiente de la daily", "Se atiende hoy"}
    assert dem[f"TA-{ta.id}"]["etiquetas"] == ["Pendiente de la daily"]  # quedó sin completar después del día acordado
    assert col["plan_hoy_n"] == 2 and col["vence_sin_plan"] == 1  # lo planeado hoy + lo que entrega hoy
    # con entrega hoy ya es trabajo de hoy: va en «Hoy» y no ofrece «Planear para hoy»
    assert any(c["ref"] == f"ONE-{vence_hoy.id}" and c["entrega_hoy"] for c in col["hoy"])
    assert not any(c["ref"] == f"ONE-{vence_hoy.id}" for c in col["semana"])
    # replanear conserva el registro del compromiso incumplido
    pls = db.scalars(select(PlanDiario).where(PlanDiario.item_id == vencido.id, PlanDiario.tipo == "ticket").order_by(PlanDiario.fecha)).all()
    assert [x.estado for x in pls] == ["incumplido", "pendiente"]
    html = admin.get("/proyectos-semana").text
    assert "Entrega hoy" in html and "Se atiende hoy" in html and "Pendiente de la daily" in html
    tarjeta = html.split(f"ONE-{vence_hoy.id} · Ticket")[1].split('class="sm-card')[0]
    assert "Planear para hoy" not in tarjeta
    assert admin.get("/proyectos-tareas").status_code == 200 and admin.get("/proyectos-informe").status_code == 200


def test_daily_guardia_projects_descarta_referencias_inventadas_y_confirma(admin, db, fake):
    _acceso(db, "jmartinez@onecore.mx")
    yo = _u(db, "jmartinez@onecore.mx")
    t = _ticket(db, "Falla al timbrar", asignado_id=yo.id, fecha_entrega=hoy())
    fake.respuestas = [{"resumen": "Hoy vence ONE-%d." % t.id,
                        "vencimientos": [{"ref": f"ONE-{t.id}", "texto": "vence hoy"}, {"ref": "ONE-99999", "texto": "inventado"}],
                        "prioridades": [{"ref": f"ONE-{t.id}", "por_que": "vence hoy y bloquea la operación"}],
                        "plan_hoy": [{"ref": f"ONE-{t.id}", "ingeniero_id": yo.id, "avance_esperado": ""},
                                     {"ref": "TA-777", "ingeniero_id": yo.id}],
                        "redistribuir": [{"ref": f"ONE-{t.id}", "de_id": yo.id, "a_id": 99999, "sustento": "x"}]}]
    admin.post("/proyectos-daily/preparar")
    dl = db.scalar(select(Daily))
    db.refresh(dl)
    assert dl.estado == "borrador" and "GuardIA Projects" in (fake.systems[-1] or "")
    d = dl.diagnostico
    assert [x["ref"] for x in d["vencimientos"]] == [f"ONE-{t.id}"]  # lo inventado se descarta
    assert len(d["plan_hoy"]) == 1 and d["redistribuir"] == []
    html = admin.get(f"/proyectos-daily?did={dl.id}").text
    assert f'href="/tickets/{t.id}"' in html and "Plan de hoy" in html
    admin.post(f"/proyectos-daily/{dl.id}/confirmar", data={"filas": ["1"], "ok_1": "1", "item_1": f"ticket:{t.id}",
                                                            "ing_1": yo.id, "avance_1": "Diagnóstico listo"})
    db.expire_all()
    pl = db.scalar(select(PlanDiario))
    assert pl.fecha == hoy() and pl.daily_id == dl.id and pl.avance_esperado == "Diagnóstico listo"
    assert db.get(Daily, dl.id).estado == "confirmada"


def test_permisos_y_pantallas(admin, manuel, db):
    assert manuel.get("/proyectos").status_code == 403  # se otorga por persona
    _acceso(db, "mcoronado@onecore.mx")
    for url in ("/proyectos", "/proyectos-tareas", "/proyectos-semana", "/proyectos-daily", "/proyectos-informe"):
        assert manuel.get(url).status_code == 200, url
    assert admin.get("/proyectos-config").status_code == 200
    assert db.scalar(select(ChecklistPunto.id).limit(1))  # plantilla inicial


def test_editar_titulo_del_proyecto_queda_en_historial(admin, db):
    u = _u(db, "jmartinez@onecore.mx")
    p = pj.crear(db, u, "S1.1 Login Federado GRUMA")
    db.commit()
    html = admin.get(f"/proyectos/{p.id}").text
    assert 'data-open="pj-ren"' in html and f'action="/proyectos/{p.id}/nombre"' in html
    r = admin.post(f"/proyectos/{p.id}/nombre", data={"nombre": "  S1.1 Login Federado   GRUMA & MERCEDES ", "motivo": "se sumó Mercedes"},
                   follow_redirects=False)
    assert r.status_code == 303
    db.refresh(p)
    assert p.nombre == "S1.1 Login Federado GRUMA & MERCEDES"
    from sqlalchemy import select
    from app.models import ProyectoEvento
    ev = db.scalars(select(ProyectoEvento).where(ProyectoEvento.proyecto_id == p.id, ProyectoEvento.tipo == "nombre")).all()[-1]
    assert ev.de == "S1.1 Login Federado GRUMA" and ev.a == p.nombre and ev.motivo == "se sumó Mercedes"
    assert "cambió el título" in admin.get(f"/proyectos/{p.id}").text
    admin.post(f"/proyectos/{p.id}/nombre", data={"nombre": "ab"})  # muy corto: no cambia
    db.refresh(p)
    assert p.nombre == "S1.1 Login Federado GRUMA & MERCEDES"


def test_carga_de_tareas_desde_excel_con_plantilla_y_catalogos(admin, db):
    import io
    from openpyxl import load_workbook
    u = _u(db, "jmartinez@onecore.mx")
    ing = _u(db, "fgarcia@onecore.mx") if db.scalar(select(Usuario).where(Usuario.email == "fgarcia@onecore.mx")) else u
    ing.es_ingeniero = True
    p = pj.crear(db, u, "Portal de clientes")
    db.add(Sprint(proyecto_id=p.id, nombre="Sprint 1: Único", inicio=hoy(), fin=hoy() + timedelta(days=14), estado="activo"))
    db.add(Tarea(proyecto_id=p.id, titulo="Pruebas", estado="hecho", creado_por=u.id, descripcion="", bloqueo=""))
    db.commit()
    db.refresh(p)
    r = admin.get(f"/proyectos/{p.id}/tareas/plantilla")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxmlformats")
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Cómo llenar", "Tareas", "Catálogos"]
    ws = wb["Tareas"]
    assert ws["A1"].value == "Título *" and ws.data_validations.dataValidation  # listas desplegables
    assert ing.email in [c.value for c in wb["Catálogos"]["A"]]

    def subir(filas):
        for i, f in enumerate(filas, 2):
            for j, v in enumerate(f, 1):
                ws.cell(row=i, column=j, value=v)
        b = io.BytesIO()
        wb.save(b)
        return admin.post(f"/proyectos/{p.id}/tareas/excel", files={"archivo": ("t.xlsx", b.getvalue())}, follow_redirects=False)

    # con errores: no se crea nada y se explica qué corregir
    r = subir([["Diseñar pantallas", "", ing.email, "Sprint 1: Único", "", "Por hacer", date(2026, 12, 20), 6],
               ["Pruebas", "", "nadie@x.com", "Sprint 9", "", "Terminado", "mañana", "mucho"]])
    assert r.status_code == 200 and "La carga no se aplicó" in r.text
    for txt in ("Ya existe una tarea", "no está en el catálogo", "no es un sprint abierto", "no es un estado válido",
                "no es una fecha", "debe ser un número"):
        assert txt in r.text, txt
    db.refresh(p)
    assert len(p.tareas) == 1
    # corregido: se cargan todas
    r = subir([["Diseñar pantallas", "Login y tablero", ing.email, "Sprint 1: Único", "", "Por hacer", date(2026, 12, 20), 6],
               ["Integrar API", "", ing.nombre, "", "", "", "21/12/2026", "2,5"]])
    assert r.status_code == 303
    db.refresh(p)
    nuevas = {t.titulo: t for t in p.tareas}
    assert set(nuevas) == {"Pruebas", "Diseñar pantallas", "Integrar API"}
    t = nuevas["Diseñar pantallas"]
    assert t.estado == "por_hacer" and t.asignado_id == ing.id and t.sprint.nombre == "Sprint 1: Único" and float(t.horas) == 6
    assert nuevas["Integrar API"].fecha_entrega == date(2026, 12, 21) and float(nuevas["Integrar API"].horas) == 2.5


def test_pasar_ticket_a_proyecto_lo_cierra_y_avisa_al_que_levanto_y_al_pm(admin, db, monkeypatch):
    from app.services import correo, parametros
    from app.services import tickets as tk
    enviados = []
    monkeypatch.setattr(correo, "enviar", lambda para, asunto, cuerpo, enlace=None, **kw: enviados.append(
        {"para": para, "asunto": asunto, "cuerpo": cuerpo, "enlace": enlace}) or "simulado")
    _acceso(db, "jmartinez@onecore.mx")
    pm = _u(db, "mpineda@onecore.mx")
    r = admin.post("/admin/parametros", data={"proyectos_pm_correos": "nadie@onecore.mx", "motivo": "PM"}, follow_redirects=False)
    assert parametros.get(db, "proyectos_pm_correos") == ""  # un correo que no es usuario activo se rechaza
    admin.post("/admin/parametros", data={"proyectos_pm_correos": pm.email.upper(), "motivo": "PM de proyectos"})
    db.expire_all()
    assert [x.id for x in parametros.pm_proyectos(db)] == [pm.id]
    t = _ticket(db, "Generación de 3 criterios SKU-fracción", asignado_id=_u(db, "jmartinez@onecore.mx").id, estado="planeado",
                horas_reales=9)
    r = admin.post(f"/tickets/{t.id}/convertir-proyecto", data={}, follow_redirects=False)
    assert r.headers["location"].endswith("#datos")
    db.expire_all()
    t = db.get(Ticket, t.id)
    p = db.scalar(select(Proyecto).where(Proyecto.ticket_origen_id == t.id))
    assert t.estado == "cerrado" and t.resolucion["tipo"] == "proyecto" and t.resolucion["proyecto_id"] == p.id
    assert t.trabajo_migrado and not pj.en_wip(t) and "Pasó a proyecto" in tk.cierres(db, True).values()
    assert "proyecto" not in tk.cierres(db)  # no se elige a mano al cerrar
    db.commit()
    autor = [e for e in enviados if "mcoronado@onecore.mx" in e["para"]]
    al_pm = [e for e in enviados if pm.email.lower() in e["para"]]
    assert autor and "pasó a proyecto" in autor[0]["asunto"] and f"PR-{p.id}" in autor[0]["cuerpo"]
    assert al_pm and f"PR-{p.id}" in al_pm[0]["asunto"] and al_pm[0]["enlace"].endswith(f"/proyectos/{p.id}")
    assert "Pasó a proyecto" in admin.get(f"/tickets/{t.id}").text or "pasó al proyecto" in admin.get(f"/tickets/{t.id}").text
    # vincular a un proyecto actual con «cerrar»
    enviados.clear()
    t2 = _ticket(db, "Otro criterio", estado="en_curso")
    admin.post(f"/tickets/{t2.id}/vincular-proyecto", data={"proyecto_id": p.id, "cerrar": "true"})
    db.expire_all()
    t2 = db.get(Ticket, t2.id)
    assert t2.estado == "cerrado" and t2.proyecto_rel == "vinculado" and t2.resolucion["tipo"] == "proyecto"
    assert any(pm.email.lower() in e["para"] for e in enviados)


def test_eliminar_proyecto_y_tarea_solo_con_permiso_y_motivo(admin, db):
    from app.models import Tarea
    _acceso(db, "jmartinez@onecore.mx")
    jm = _u(db, "jmartinez@onecore.mx")
    t = _ticket(db, "Generar ZIP de reportes", asignado_id=jm.id)
    admin.post(f"/tickets/{t.id}/convertir-proyecto", data={})
    db.expire_all()
    p = db.scalar(select(Proyecto).where(Proyecto.ticket_origen_id == t.id))
    for titulo in ("Diseño", "Pruebas"):
        db.add(Tarea(proyecto_id=p.id, titulo=titulo, creado_por=jm.id, descripcion="", bloqueo=""))
    db.commit()
    db.refresh(p)
    ta = p.tareas[0]
    # sin el permiso no aparece ni se puede
    jm.puede_borrar_proyectos = False
    db.commit()
    assert 'data-open="pj-borrar"' not in admin.get(f"/proyectos/{p.id}").text
    admin.post(f"/proyectos-tarea/{ta.id}/eliminar", data={"motivo_eliminar": "duplicada"})
    db.expire_all()
    assert db.get(Tarea, ta.id).eliminado_en is None
    # se activa en el perfil del usuario
    r_u = admin.post(f"/admin/usuarios/{jm.id}", data={"nombre": jm.nombre, "rol": jm.rol, "menus_form": "1", "puede_confidencial": "true",
                                                 "recibe_correos": "true", "puede_borrar_proyectos": "true"})
    db.expire_all()
    jm = db.get(Usuario, jm.id)
    assert jm.puede_borrar_proyectos  # se activa en el perfil del usuario (Configurar → Usuarios)
    html = admin.get(f"/proyectos/{p.id}").text
    assert 'data-open="pj-borrar"' in html and f'/proyectos-tarea/{ta.id}/eliminar' in html
    admin.post(f"/proyectos-tarea/{ta.id}/eliminar", data={"motivo_eliminar": "x"})  # motivo muy corto
    db.expire_all()
    assert db.get(Tarea, ta.id).eliminado_en is None
    admin.post(f"/proyectos-tarea/{ta.id}/eliminar", data={"motivo_eliminar": "Se capturó duplicada"})
    db.expire_all()
    p = db.get(Proyecto, p.id)
    assert db.get(Tarea, ta.id).eliminado_en and [x.titulo for x in p.tareas] == ["Pruebas"]
    assert "eliminó la tarea" in admin.get(f"/proyectos/{p.id}").text
    # proyecto: pide escribir PR-n
    admin.post(f"/proyectos/{p.id}/eliminar", data={"motivo": "Se creó por error", "confirmacion": "PR-999"})
    db.expire_all()
    assert db.get(Proyecto, p.id).eliminado_en is None
    admin.post(f"/proyectos/{p.id}/eliminar", data={"motivo": "Se creó por error", "confirmacion": f"pr-{p.id}"})
    db.expire_all()
    p = db.get(Proyecto, p.id)
    t = db.get(Ticket, t.id)
    assert p.eliminado_en and p.eliminado_motivo == "Se creó por error" and p.ticket_origen_id is None
    assert t.proyecto_id is None and all(x.eliminado_en for x in db.scalars(select(Tarea).where(Tarea.proyecto_id == p.id)))
    assert admin.get(f"/proyectos/{p.id}").status_code == 404
    assert f"/proyectos/{p.id}\"" not in admin.get("/proyectos").text
    assert db.scalar(select(Proyecto).where(Proyecto.id == p.id)) is not None  # el registro se conserva


def test_semana_no_carga_tickets_en_revision_vobo_ni_cerrados(admin, db):
    yo = _u(db, "jmartinez@onecore.mx")
    yo.es_ingeniero = True
    d = hoy()
    ids = {e: _ticket(db, f"Ticket {e}", asignado_id=yo.id, estado=e, fecha_entrega=d - timedelta(days=2)).id
           for e in ("en_curso", "revision", "vobo", "cerrado")}
    s = pj.semana(db, d)
    col = next(c for c in s["columnas"] if c["u"].id == yo.id)
    refs = {c["ref"] for fila in ("demorados", "hoy", "semana", "otros") for c in col[fila]}
    assert f"ONE-{ids['en_curso']}" in refs
    assert not refs & {f"ONE-{ids[e]}" for e in ("revision", "vobo", "cerrado")}
