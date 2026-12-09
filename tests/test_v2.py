"""Tablero, kárdex, diagnóstico IA, voz del cliente y círculo de innovación."""
from datetime import timedelta

from sqlalchemy import select

from app.models import (CirculoInnovacion, Compromiso, DiagnosticoSemanal, Estrategia, Hallazgo, Idea, Iniciativa, Mci,
                        Medicion, Objecion, Predictiva, PromptArea, RecomendacionIA, Remediacion, SesionCliente, Usuario)
from app.services import indicadores, parametros, vozcliente
from app.services.util import hoy, semana_iso

TRANSCRIPCION = ("Gracias por recibirnos. Nos interesa saber cómo les ha ido con la plataforma este trimestre. "
                 "Mira, en general bien, pero cuando VUCEM se cae SAFE no nos deja validar y perdemos el día de despacho completo. "
                 "Eso nos pasó dos veces en octubre y la dirección ya lo notó. También nos serviría que la manifestación de valor "
                 "tome los datos del COVE sin recapturar, porque hoy lo hacemos a mano y tardamos mucho. "
                 "El soporte responde bien, aunque a veces el primer contacto tarda más de un día. "
                 "Antes de renovar en diciembre nos van a pedir justificar el costo frente a otra opción más barata. "
                 "Quedamos en enviarles el plan de contingencia de SAFE el viernes y ustedes nos comparten los pedimentos que fallaron. ") * 2


def _manuel(db):
    return db.scalar(select(Usuario).where(Usuario.email == "mcoronado@onecore.mx"))


def _mci(db, clave="ventas-base"):
    return db.scalar(select(Mci).where(Mci.clave == clave))


def test_paginas_nuevas(admin, db):
    m = _mci(db)
    for url in ["/", "/?area=ventas", "/mi-semana", f"/kardex/{m.id}", "/indicadores/captura", "/admin/prompts", "/voz-cliente", "/voz-cliente?tipo=objeciones",
                "/circulo", "/sesiones/nueva", "/admin/catalogo"]:
        r = admin.get(url)
        assert r.status_code == 200, (url, r.text[:400])
    assert admin.get("/kardex?area=ventas", follow_redirects=False).headers["location"] == f"/kardex/{m.id}"


def test_captura_y_serie_acumulada(admin, db):
    """La MCI se captura por mes: un valor por mes; recapturar el mismo mes lo reemplaza."""
    m = _mci(db)
    v = m.versiones[-1]
    from app.services.util import hoy
    v.tipo_meta, v.linea_base, v.fecha_meta = "acumulado", 0, hoy() + timedelta(days=364)  # meta a un año: no depende del mes en que corra
    db.commit()
    mes = indicadores.mes_actual()
    r = admin.post("/indicadores/captura", data={"mes": mes, f"valor_{m.id}": "10"}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    meds = list(db.scalars(select(Medicion)))
    assert len(meds) == 1 and meds[0].periodo == mes
    sr = indicadores.serie_mci(db, db.get(Mci, m.id), 3)
    assert sr.actual.mes == mes and sr.actual.valor == 10
    assert sr.actual.objetivo is not None and 0 < sr.actual.objetivo < 35
    assert sr.racha[0] in ("ganando", "perdiendo", "en_curso")
    assert "Kárdex" in admin.get(f"/kardex/{m.id}").text
    admin.post("/indicadores/captura", data={"mes": mes, f"valor_{m.id}": "15"})
    db.expire_all()
    assert len(list(db.scalars(select(Medicion)))) == 1
    assert indicadores.serie_mci(db, db.get(Mci, m.id), 3).actual.valor == 15


def test_inicio_de_seguimiento_y_meses(db):
    from app.services.util import inicio_seguimiento
    ini = inicio_seguimiento()
    assert all(s >= ini for s in indicadores.semanas(20))
    assert indicadores.mes_de("2026-W45") == "2026-11" and indicadores.mes_de("2026-W49") == "2026-11" and indicadores.mes_de("2026-W50") == "2026-12"
    assert indicadores.nombre_mes("2026-11") == "Noviembre 2026"
    assert indicadores.ultimo_dia("2026-02").day == 28
    assert indicadores.meses_disponibles()[0] == indicadores.mes_inicio()


def test_colaborador_no_captura(mario, db):
    m = _mci(db)
    mario.post("/indicadores/captura", data={"mes": indicadores.mes_actual(), f"valor_{m.id}": "50"})
    assert db.scalar(select(Medicion)) is None


def test_clasificacion_compromisos(db):
    m = _mci(db)
    p = db.scalar(select(Predictiva).where(Predictiva.mci_id == m.id))
    u = _manuel(db)
    sem = semana_iso(hoy())
    def comp(estado):
        c = Compromiso(semana=sem, area_id=m.area_id, responsable_id=u.id, autor_id=u.id, predictiva_id=p.id,
                       texto="x", fecha_limite=hoy(), estado=estado)
        db.add(c)
        db.flush()
        return c
    comp("cumplido")
    c2 = comp("no_cumplido")
    db.add(Remediacion(compromiso_id=c2.id, causa="c", accion="a", nueva_fecha=hoy() - timedelta(days=1), creado_por=u.id))
    c3 = comp("no_cumplido")
    db.add(Remediacion(compromiso_id=c3.id, causa="c", accion="a", nueva_fecha=hoy(), estado="cumplida", creado_por=u.id))
    comp("no_cumplido")
    db.commit()
    pt = indicadores.serie_mci(db, m, 1).puntos[-1]
    assert (pt.cumplidos, pt.remediados, pt.solo_texto) == (1, 1, 2)


def test_diagnostico_de_guardia_retirado(admin, db, fake):
    """El diagnóstico semanal por área se quitó del tablero, del menú y de los trabajos en segundo plano."""
    from app import jobs
    html = admin.get("/?area=ventas").text
    assert "tb-diag" not in html and "Abrir diagnóstico completo" not in html and 'href="/diagnostico' not in html
    assert admin.get("/diagnostico", follow_redirects=False).headers["location"] == "/"
    n = len(fake.prompts)
    admin.post("/diagnostico/generar", data={"area": "ventas"})
    assert len(fake.prompts) == n
    assert "retirado" in jobs.TAREAS["diagnostico-semanal"](db) and len(fake.prompts) == n

def _crear_compromiso_sesion(db):
    from app.models import Area
    ret = db.scalar(select(Area).where(Area.clave == "retencion"))
    p = db.scalar(select(Predictiva).where(Predictiva.nombre == "Sesiones 1:1 con minuta resuelta"))
    p.requiere_evidencia = True
    mario = db.scalar(select(Usuario).where(Usuario.email == "mpineda@onecore.mx"))
    c = Compromiso(semana=semana_iso(hoy()), area_id=ret.id, responsable_id=mario.id, autor_id=mario.id, predictiva_id=p.id,
                   texto="Sesión 1:1 con la cuenta que renueva en diciembre", fecha_limite=hoy())
    db.add(c)
    db.commit()
    return c


def test_sesion_retencion_evidencia_y_citas(mario, db, fake):
    c = _crear_compromiso_sesion(db)
    parametros.set_(db, "evidencia_sesion_obligatoria", True, None, "prueba")
    db.commit()
    r = mario.post(f"/compromisos/{c.id}/cumplido", follow_redirects=False)
    db.expire_all()
    assert db.get(Compromiso, c.id).estado == "abierto"  # sin evidencia no se cierra
    fake.respuestas = [{"evidencia": {"corresponde": True, "motivo": "Es la sesión 1:1 comprometida"}, "resumen": "r",
                        "riesgo_baja": "alto", "sentimiento": "neutral",
                        "hallazgos": [
                            {"cuadrante": "plataforma", "tema": "Disponibilidad ante caídas de VUCEM",
                             "cita": "cuando VUCEM se cae SAFE no nos deja validar y perdemos el día de despacho completo",
                             "sentimiento": "negativo", "severidad": "alta", "tipo": "queja"},
                            {"cuadrante": "producto", "tema": "Integración MVE con COVE",
                             "cita": "Nos encantaría una app móvil con inteligencia artificial generativa", "sentimiento": "neutral"}],
                        "acuerdos": [{"quien": "nosotros", "texto": "Enviar plan de contingencia de SAFE", "fecha": ""}]}]
    r = mario.post("/sesiones", data={"tipo": "retencion", "fecha": hoy().isoformat(), "compromiso_id": c.id,
                                      "cliente_nombre": "Cliente A", "consentimiento": "true"},
                   files={"archivo": ("sesion.txt", TRANSCRIPCION.encode("utf-8"), "text/plain")}, follow_redirects=False)
    assert r.status_code == 303, r.text
    s = db.scalar(select(SesionCliente))
    assert s.cifrada and "VUCEM" not in s.transcripcion and "VUCEM" in vozcliente.leer_texto(s)
    assert s.evidencia_verificada and s.citas_descartadas == 1 and len(s.hallazgos) == 1 and s.riesgo_baja == "alto"
    assert "Evidencia verificada" in mario.get(f"/sesiones/{s.id}").text
    mario.post(f"/sesiones/{s.id}/cumplido")
    db.expire_all()
    assert db.get(Compromiso, c.id).estado == "cumplido"
    # la transcripción completa no la ve un líder que no la cargó
    res = vozcliente.resumen(db, 12)
    assert res["n_sesiones"] == 1 and res["prioridad"][0]["tema"].startswith("Disponibilidad") and res["riesgo_alto"] == 1


def test_sesion_objeciones(manuel, db, fake):
    fake.respuestas = [{"evidencia": {"corresponde": False, "motivo": "sin compromiso"}, "resumen": "r",
                        "objeciones": [{"tipo": "precio", "cita": "nos van a pedir justificar el costo frente a otra opción más barata",
                                        "manejo": "explorada", "respuesta": "Comparar con multa", "avanzo": True}],
                        "spin": {"situacion": 4, "problema": 2, "implicacion": 0, "necesidad": 1}, "habla_vendedor": 64,
                        "preguntas_abiertas": 7, "descubrimiento": {"dolor": "rechazos"}, "coaching": "explora antes"}]
    manuel.post("/sesiones", data={"tipo": "objeciones", "fecha": hoy().isoformat(), "cliente_nombre": "Prospecto B",
                                   "consentimiento": "true"},
                files={"archivo": ("s.txt", TRANSCRIPCION.encode("latin-1"), "text/plain")})
    o = db.scalar(select(Objecion))
    assert o and o.tipo == "precio" and o.avanzo
    s = db.scalar(select(SesionCliente))
    assert s.resultado["habla_vendedor"] == 64 and not s.evidencia_verificada
    assert "Comparar con multa" in manuel.get("/voz-cliente?tipo=objeciones").text


def test_circulo_consolidar_votar_decidir(admin, manuel, db, fake):
    autor = _manuel(db)
    m = _mci(db, "ret-corp")
    i1 = Idea(autor_id=autor.id, area_id=m.area_id, titulo="Plan de contingencia SAFE", problema="Caídas de VUCEM",
              origen="queja", estado="validada")
    db.add(i1)
    db.commit()
    admin.post("/circulo", data={"mes": "2026-11", "puntos": 5, "maximo": 3})
    c = db.scalar(select(CirculoInnovacion))
    fake.respuestas = [{"lectura": "Atacan la renovación", "iniciativas": [
        {"titulo": "Contingencia SAFE ante caídas de VUCEM", "descripcion": "d", "impacto": 5, "esfuerzo": 2, "mci": "ret-corp",
         "fuentes": {"ideas": [f"I{i1.id}", "I9999"], "hallazgos": [], "objeciones": []}},
        {"titulo": "Sin fuentes", "descripcion": "x", "impacto": 3, "esfuerzo": 3, "fuentes": {"ideas": ["I9999"]}},
        {"titulo": "Informe de ahorro", "descripcion": "d", "impacto": 4, "esfuerzo": 2, "mci": "ventas-base",
         "fuentes": {"ideas": [f"I{i1.id}"]}}], "sueltas": []}]
    admin.post(f"/circulo/{c.id}/consolidar")
    db.expire_all()
    c = db.get(CirculoInnovacion, c.id)
    assert c.estado == "votacion" and [i.titulo for i in c.iniciativas] == ["Contingencia SAFE ante caídas de VUCEM", "Informe de ahorro"]
    a, b = c.iniciativas
    assert a.fuentes["ideas"] == [i1.id] and a.cuadrante == "Ganancia rápida"
    # reglas: máximo 3 por iniciativa y 5 en total
    manuel.post(f"/circulo/{c.id}/votar", data={"iniciativa_id": a.id, "puntos": 9})
    manuel.post(f"/circulo/{c.id}/votar", data={"iniciativa_id": b.id, "puntos": 3})
    db.expire_all()
    from app.models import Voto
    votos = {v.iniciativa_id: v.puntos for v in db.scalars(select(Voto))}
    assert votos == {a.id: 3}  # el segundo voto excedía los 5 puntos
    assert "Los resultados se muestran al cerrar" in manuel.get(f"/circulo/{c.id}").text
    admin.post(f"/circulo/{c.id}/cerrar-votacion")
    t = admin.get(f"/circulo/{c.id}").text
    assert "Decisiones del círculo" in t and "Contingencia SAFE" in t
    assert admin.get(f"/circulo/{c.id}/fuentes/{a.id}").status_code == 200
    assert manuel.post(f"/circulo/{c.id}/decisiones", data={}).status_code == 403
    admin.post(f"/circulo/{c.id}/decisiones", data={f"decision_{a.id}": "estrategia", f"responsable_{a.id}": str(autor.id),
                                                   f"decision_{b.id}": "banco"})
    db.expire_all()
    est = db.scalar(select(Estrategia))
    assert est and est.estado == "activa" and est.mci_id == m.id and est.responsable_id == autor.id
    assert db.get(Idea, i1.id).estado == "en_curso" and db.get(CirculoInnovacion, c.id).estado == "cerrado"
    assert "Ver estrategia creada" in admin.get(f"/circulo/{c.id}").text


def test_ventas_automaticas_desde_panel_ayf(admin, mario, db):
    from datetime import date
    from app.cli import ventas_auto_cmd
    from app.models import ClienteEstatus, VentaClienteMes
    from app.services import ventas_auto
    # base: ene-mar con 2 recurrentes de 100k c/u y un cliente no recurrente; hoy: un recurrente sube a 150k
    hoy_ = hoy()
    mes_act = f"{hoy_.year}-{hoy_.month:02d}"
    for per in ("2026-01", "2026-02", "2026-03"):
        db.add(VentaClienteMes(periodo=per, rfc="AAA", nombre="A", total_mxn=100000, facturas=1))
        db.add(VentaClienteMes(periodo=per, rfc="BBB", nombre="B", total_mxn=100000, facturas=1))
        db.add(VentaClienteMes(periodo=per, rfc="ZZZ", nombre="Z", total_mxn=50000, facturas=1))
    db.add(VentaClienteMes(periodo=mes_act, rfc="AAA", nombre="A", total_mxn=150000, facturas=1))
    db.add(VentaClienteMes(periodo=ventas_auto._mes_anterior(mes_act), rfc="BBB", nombre="B", total_mxn=100000, facturas=1))
    db.add(VentaClienteMes(periodo=ventas_auto._mes_anterior(mes_act), rfc="ZZZ", nombre="Z", total_mxn=300000, facturas=1))
    db.add_all([ClienteEstatus(rfc="AAA", recurrente=True), ClienteEstatus(rfc="BBB", recurrente=True),
                ClienteEstatus(rfc="ZZZ", recurrente=False)])
    db.commit()
    ventas_auto_cmd()
    db.expire_all()
    rec = _mci(db)
    v = rec.versiones[-1]
    v.fecha_meta = date(hoy_.year + 1, 6, 30)
    db.commit()
    r = ventas_auto.resumen(db, rec)
    # MRR: AAA 150k (mes actual) + BBB 100k (mes anterior) = 250k contra base 200k = +25%
    assert round(r.pct) == 25 and r.base == 200000 and r.actual == 250000
    assert r.meta_monto == 270000 and r.falta == 20000 and r.necesario_mensual > 0
    tot = _mci(db, "ventas-facturacion")
    rt = ventas_auto.resumen(db, tot)
    assert rt.base == 250000 and round(rt.pct) == 60  # último mes cerrado 400k vs 250k
    assert db.scalar(select(Medicion).where(Medicion.fuente == "cfdi")) is not None
    # todos ven % y crecimiento necesario; los montos solo con permiso confidencial
    t_admin = admin.get("/?area=ventas").text
    t_mario = mario.get("/?area=ventas").text
    assert "250,000" not in t_mario and "Panel AyF · informativo" not in t_admin  # el recuadro informativo se quitó
    # la captura manual ya no ofrece los indicadores automáticos
    assert f'name="v_{_mci(db).id}_' not in admin.get("/indicadores/captura").text.split('id="predictivas"')[0]  # automático: no se captura


def test_vista_consolidada_por_area(admin, db):
    t = admin.get("/?area=ventas").text
    assert "Palancas de Ventas" not in t  # palancas = medidas predictivas
    for txt in ("Metas y medidas predictivas · ", "mci-row", "pred-row", "Citas por LinkedIn",
                "Nuevo compromiso", "Tablero de tareas", "Voz del cliente · 6 semanas", "Ideas del área"):
        assert txt in t, txt
    t = admin.get("/").text
    assert "Resumen por área" in t and "Ver área" in t


def test_ventas_por_frentes_con_panel_ayf_informativo(admin, mario, db):
    from app.cli import ventas_auto_cmd, ventas_frentes
    from app.models import ClienteEstatus, VentaClienteMes
    from app.services import ventas_auto
    mes = f"{hoy().year}-{hoy().month:02d}"
    db.add_all([VentaClienteMes(periodo="2026-01", rfc="AAA", nombre="A", total_mxn=100000, facturas=1),
                VentaClienteMes(periodo=mes, rfc="AAA", nombre="A", total_mxn=130000, facturas=1),
                ClienteEstatus(rfc="AAA", recurrente=True)])
    db.commit()
    ventas_auto_cmd()
    ventas_frentes()
    ventas_frentes()  # idempotente
    db.expire_all()
    assert not _mci(db).activo and not _mci(db, "ventas-facturacion").activo
    cs, nv = _mci(db, "ventas-crossselling"), _mci(db, "ventas-nuevos")
    assert cs.activo and nv.activo and len(cs.predictivas) == 3 and len(nv.predictivas) == 3
    assert not ventas_auto.es_auto(cs)
    t_admin, t_mario = admin.get("/?area=ventas").text, mario.get("/?area=ventas").text
    assert "CrossSelling · clientes actuales cotizados" in t_admin
    assert "Panel AyF · informativo" not in t_admin and "130,000" not in t_mario  # el recuadro de Panel AyF se quitó
    assert f'name="v_{cs.id}_' in admin.get("/indicadores/captura").text.split('id="predictivas"')[0]


def test_compromisos_dentro_de_cada_predictiva(admin, db, monkeypatch):
    from app.config import get_settings
    from app.models import Area, Predictiva, Usuario
    from datetime import timedelta
    monkeypatch.setattr(get_settings(), "inicio_seguimiento", "2026-W01")  # que exista la semana pasada
    v = db.scalar(select(Area).where(Area.clave == "ventas"))
    p = db.scalar(select(Predictiva).where(Predictiva.clave.like("ventas%")))
    m = db.scalar(select(Usuario).where(Usuario.email == "mcoronado@onecore.mx"))
    largo = "Revisar si SAFE permite descargar de forma masiva los reportes " * 6
    db.add_all([Compromiso(semana=semana_iso(hoy()), area_id=v.id, responsable_id=m.id, autor_id=m.id, predictiva_id=p.id,
                           texto=largo, fecha_limite=hoy() + timedelta(days=2)),
                Compromiso(semana=indicadores.semanas(2)[0], area_id=v.id, responsable_id=m.id, autor_id=m.id,
                           predictiva_id=p.id, texto="Compromiso de la semana pasada", fecha_limite=hoy() - timedelta(days=5))])
    db.commit()
    t = admin.get("/?area=ventas").text
    assert f'data-sub="sub-{p.id}"' in t and f'id="sub-{p.id}"' in t and "Ver completo" in t
    previa = indicadores.semanas(2)[0]
    if indicadores.mes_de(previa) == indicadores.mes_actual():  # el tablero muestra las semanas del mes evaluado
        assert f'data-open="w-{p.id}-{previa}"' in t and "Compromiso de la semana pasada" in t
    assert f'data-fill-nc-pred="{p.id}"' in t and 'id="nuevo-compromiso"' in t
    assert "Compromisos de la semana</h2>" not in t


def test_diagnostico_parte_del_arranque(db, monkeypatch):
    from app.models import Area
    from app.services import diagnostico
    a = db.scalar(select(Area).where(Area.clave == "ventas"))
    ctx, _ = diagnostico._contexto(db, a, semana_iso(hoy()))
    assert "el seguimiento formal inició en la semana 2026-W46" in ctx and "se juzga al CIERRE del mes" in ctx
    assert "Corte mensual" in diagnostico.INSTRUCCION


def test_semanas_con_movimiento_y_lista_de_abiertos(admin, db):
    from datetime import timedelta
    from app.models import Area, Predictiva, Usuario
    from app.web.tablero import _semanas_vista
    v = db.scalar(select(Area).where(Area.clave == "ventas"))
    p = db.scalar(select(Predictiva).where(Predictiva.clave.like("ventas%")))
    m = db.scalar(select(Usuario).where(Usuario.email == "mcoronado@onecore.mx"))
    actual = semana_iso(hoy())
    viejas = [semana_iso(hoy() - timedelta(weeks=k)) for k in (2, 6)]  # previas al arranque o de otro mes
    for s_, est in ((viejas[0], "cumplido"), (viejas[1], "abierto")):
        db.add(Compromiso(semana=s_, area_id=v.id, responsable_id=m.id, autor_id=m.id, predictiva_id=p.id,
                          texto=f"Compromiso de {s_}", fecha_limite=hoy(), estado=est))
    db.commit()
    sems = _semanas_vista(db, v, [p], actual)
    assert sems[-1] == actual and viejas[0] in sems and viejas[1] in sems and len(sems) <= 5
    t = admin.get("/?area=ventas").text
    assert "Compromisos abiertos (1)" in t and f"Compromiso de {viejas[1]}" in t and 'data-vista-panel="lista"' in t


def test_borrar_sesion_solo_admin_o_quien_la_cargo(mario, manuel, admin, db, fake):
    from app.models import Auditoria, Objecion
    fake.respuestas = [{"evidencia": {"corresponde": False, "motivo": "sin compromiso"}, "resumen": "r",
                        "objeciones": [{"tipo": "precio", "cita": "nos van a pedir justificar el costo frente a otra opción más barata",
                                        "manejo": "explorada", "respuesta": "Comparar con multa", "avanzo": True}]}]
    manuel.post("/sesiones", data={"tipo": "objeciones", "fecha": hoy().isoformat(), "cliente_nombre": "Equivocado SA",
                                   "consentimiento": "true"},
                files={"archivo": ("s.txt", TRANSCRIPCION.encode("utf-8"), "text/plain")})
    s = db.scalar(select(SesionCliente).order_by(SesionCliente.id.desc()))
    assert s.estado == "analizada" and db.scalar(select(Objecion).where(Objecion.sesion_id == s.id))
    sid = f"SES-{s.id:04d}"
    assert sid in admin.get("/voz-cliente").text  # el ID aparece en la tabla de sesiones
    html = manuel.get(f"/sesiones/{s.id}").text
    assert sid in html and f"/sesiones/{s.id}/borrar" in html  # quien la cargó puede borrarla
    assert f"/sesiones/{s.id}/borrar" not in mario.get(f"/sesiones/{s.id}").text
    assert mario.post(f"/sesiones/{s.id}/borrar", data={"motivo": "No es mía", "confirmo": "1"}).status_code in (403, 404)
    manuel.post(f"/sesiones/{s.id}/borrar", data={"motivo": "x", "confirmo": "1"})  # sin motivo no se borra
    db.expire_all()
    assert db.get(SesionCliente, s.id).estado == "analizada"
    r = manuel.post(f"/sesiones/{s.id}/borrar", data={"motivo": "Se cargó la transcripción equivocada", "confirmo": "1"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/sesiones/nueva")
    db.expire_all()
    s = db.get(SesionCliente, s.id)
    assert s.estado == "borrada" and s.resultado["_borrada"]["motivo"].startswith("Se cargó")
    assert vozcliente.leer_texto(s)  # la transcripción se conserva como historial
    assert not db.scalar(select(Objecion).where(Objecion.sesion_id == s.id))  # lo de GuardIA ya no cuenta
    assert sid not in admin.get("/voz-cliente").text and vozcliente.resumen(db, 12)["n_sesiones"] == 0
    assert db.scalar(select(Auditoria).where(Auditoria.accion == "borrar", Auditoria.entidad == "sesion_cliente"))
    assert manuel.get(f"/sesiones/{s.id}").status_code == 404 and "Sesión borrada" in admin.get(f"/sesiones/{s.id}").text
    assert manuel.post(f"/sesiones/{s.id}/analizar").status_code == 404


def test_circulo_sin_limite_de_clusters_y_ranking_por_evidencia(admin, manuel, db, fake):
    autor, otro = _manuel(db), db.scalar(select(Usuario).where(Usuario.email == "mpineda@onecore.mx"))
    m = _mci(db, "ret-corp")
    ideas = []
    for k in range(14):
        i = Idea(autor_id=(otro if k % 2 else autor).id, area_id=m.area_id, titulo=f"Idea {k}", problema=f"Problema {k}",
                 origen="queja", estado="validada")
        db.add(i)
        ideas.append(i)
    db.commit()
    admin.post("/circulo", data={"mes": "2026-12"})
    c = db.scalar(select(CirculoInnovacion).order_by(CirculoInnovacion.id.desc()))
    clusters = [{"titulo": f"Cluster {k}", "descripcion": "d", "impacto": 3 + k % 3, "esfuerzo": 2 + k % 3, "mci": "ret-corp",
                 "fuentes": {"ideas": [f"I{ideas[k].id}"]}} for k in range(11)]
    # el último que manda GuardIA es el más respaldado: 3 ideas de 2 personas
    clusters.append({"titulo": "Cluster popular", "descripcion": "d", "impacto": 5, "esfuerzo": 2, "mci": "ret-corp",
                     "fuentes": {"ideas": [f"I{ideas[11].id}", f"I{ideas[12].id}", f"I{ideas[13].id}"]}})
    fake.respuestas = [{"lectura": "l", "iniciativas": clusters, "sueltas": []}]
    admin.post(f"/circulo/{c.id}/consolidar")
    assert "Máximo 8" not in fake.prompts[-1] and "NO hay límite de clusters" in fake.prompts[-1]
    db.expire_all()
    c = db.get(CirculoInnovacion, c.id)
    assert len(c.iniciativas) == 12  # ya no se corta en 8
    top = next(i for i in c.iniciativas if i.titulo == "Cluster popular")
    assert top.orden == 1  # el número del cluster es su lugar por evidencia
    from app.services import innovacion
    r = innovacion.ranking(db, c)
    assert r[0]["ini"].id == top.id and r[0]["ideas"] == 3 and r[0]["autores"] == 2
    t = admin.get(f"/circulo/{c.id}").text
    assert "Ranking de clusters" in t and "Top 1" in t and "Mapa de iniciativas" in t  # el mapa impacto/esfuerzo sigue
    assert "usan 14 de 14 fuentes disponibles" in t
    assert f'data-open="ver-ini-{top.id}"' in t and f'id="ver-ini-{top.id}"' in t  # clic en el cluster: modal con la descripción
    assert "data-rk-filtros" in t and 'data-ord="clientes"' in t  # tabla con filtros y orden por columna


def test_circulo_consolidacion_progresiva_por_lotes_reintentos_y_reanudar(admin, db, fake, monkeypatch):
    """Sin tiempo agotado: por lotes cortos, cada paso guardado; si falla, sigue desde ahí (botón o solo)."""
    from datetime import timedelta as _td
    from app.models import utcnow
    from app.services import innovacion
    monkeypatch.setattr(innovacion, "LOTE", 3)
    autor = _manuel(db)
    m = _mci(db, "ret-corp")
    ids = []
    for k in range(7):
        i = Idea(autor_id=autor.id, area_id=m.area_id, titulo=f"Idea {k}", problema=f"Problema {k}", origen="queja", estado="validada")
        db.add(i)
        db.flush()
        ids.append(i.id)
    db.commit()
    admin.post("/circulo", data={"mes": "2026-12"})
    c = db.scalar(select(CirculoInnovacion).order_by(CirculoInnovacion.id.desc()))

    def lote(nums):  # un cluster por idea del lote que llega en el prompt
        return {"clusters": [{"titulo": f"Cluster de idea {n}", "descripcion": "d", "impacto": 4, "esfuerzo": 2,
                              "mci": "ret-corp", "fuentes": [f"I{n}"]} for n in nums]}
    # 3 lotes; el 2º falla las 3 veces (tiempo agotado) → se detiene con el lote 1 guardado
    fake.respuestas = [lote(ids), TimeoutError("timeout"), TimeoutError("timeout"), TimeoutError("timeout")]
    admin.post(f"/circulo/{c.id}/consolidar")
    db.expire_all()
    c = db.get(CirculoInnovacion, c.id)
    pr = c.analisis["proceso"]
    assert pr["estado"] == "error" and pr["fase"] == "lotes" and len(pr["lotes"]) == 3 and list(pr["parciales_por_lote"]) == ["0"]
    assert "Continuar consolidación" in admin.get(f"/circulo/{c.id}").text
    n_prompts = len(fake.prompts)
    # continuar: NO repite el lote 1; hace lotes 2 y 3, la fusión (une dos clusters) y la lectura
    fake.respuestas = [lote(ids), lote(ids),
                       {"uniones": [{"une": ["C1", "C4"], "titulo": "Cluster unido", "descripcion": "u", "impacto": 5, "esfuerzo": 2,
                                     "mci": "ret-corp"}]},
                       {"lectura": "Lectura final"}]
    admin.post(f"/circulo/{c.id}/consolidar")
    assert len(fake.prompts) - n_prompts == 4 and "lote 2 de 3" in fake.prompts[n_prompts]
    db.expire_all()
    c = db.get(CirculoInnovacion, c.id)
    assert c.estado == "votacion" and c.analisis["proceso"]["estado"] == "listo" and c.analisis["lectura"] == "Lectura final"
    tit = [i.titulo for i in c.iniciativas]
    assert "Cluster unido" in tit and len(tit) == 6  # 7 ideas en 7 clusters, dos unidos en uno
    unido = next(i for i in c.iniciativas if i.titulo == "Cluster unido")
    assert len(unido.fuentes["ideas"]) == 2 and unido.orden == 1  # las fuentes las une el código; es el de más evidencia
    assert c.analisis["usadas"]["ideas"] == 7
    # si el servidor se cae a medias (sin latido), la página lo reanuda sola desde su último paso
    c.analisis = {**c.analisis, "proceso": {"estado": "corriendo", "fase": "lectura", "fusionados": [
        {"titulo": "Solo uno", "descripcion": "d", "impacto": 3, "esfuerzo": 3, "mci": "", "fuentes": [f"I{ids[0]}"], "cita": ""}],
        "lotes": [[f"I{ids[0]}"]], "latido": (utcnow() - _td(minutes=10)).isoformat()}}
    db.commit()
    fake.respuestas = [{"lectura": "Reanudada"}]
    admin.get(f"/circulo/{c.id}")
    db.expire_all()
    c = db.get(CirculoInnovacion, c.id)
    assert c.analisis["lectura"] == "Reanudada" and [i.titulo for i in c.iniciativas] == ["Solo uno"]


def test_circulo_lote_con_respuesta_incompleta_se_parte_en_dos(admin, db, fake, monkeypatch):
    from app.services import innovacion
    monkeypatch.setattr(innovacion, "LOTE", 40)
    autor = _manuel(db)
    m = _mci(db, "ret-corp")
    ids = []
    for k in range(8):
        i = Idea(autor_id=autor.id, area_id=m.area_id, titulo=f"Idea {k}", problema=f"Problema {k}", origen="queja", estado="validada")
        db.add(i)
        db.flush()
        ids.append(i.id)
    db.commit()
    admin.post("/circulo", data={"mes": "2026-12"})
    c = db.scalar(select(CirculoInnovacion).order_by(CirculoInnovacion.id.desc()))
    incompleta = ValueError("La IA devolvió una respuesta incompleta después de reintentar.")
    cl = lambda: {"clusters": [{"titulo": f"C{n}", "descripcion": "d", "impacto": 4, "esfuerzo": 2, "fuentes": [f"I{n}"]} for n in ids]}
    # el único lote sale incompleto 3 veces → se parte en dos; cada mitad responde; fusión; lectura
    fake.respuestas = [incompleta, incompleta, incompleta, cl(), cl(), {"uniones": []}, {"lectura": "ok"}]
    admin.post(f"/circulo/{c.id}/consolidar")
    db.expire_all()
    c = db.get(CirculoInnovacion, c.id)
    assert c.analisis["proceso"]["estado"] == "listo" and len(c.iniciativas) == 8 and c.analisis["proceso"]["lotes_total"] == 2


def test_admin_cambia_los_puntos_de_la_votacion_del_circulo(admin, manuel, db):
    from app.models import Iniciativa, Voto
    admin.post("/circulo", data={"mes": "2026-12"})
    c = db.scalar(select(CirculoInnovacion).order_by(CirculoInnovacion.id.desc()))
    assert c.puntos_por_persona == 10  # por omisión 10
    assert manuel.post(f"/circulo/{c.id}/puntos", data={"puntos": 20, "maximo": 3}).status_code == 403  # solo admin
    ini = Iniciativa(circulo_id=c.id, orden=1, titulo="X", descripcion="d", fuentes={"ideas": [1]})
    db.add(ini)
    c.estado = "votacion"
    db.commit()
    manuel.post(f"/circulo/{c.id}/votar", data={"iniciativa_id": ini.id, "puntos": 3})
    admin.post(f"/circulo/{c.id}/puntos", data={"puntos": 2, "maximo": 2})  # no puede quedar abajo de lo ya usado
    db.expire_all()
    assert db.get(CirculoInnovacion, c.id).puntos_por_persona == 10
    admin.post(f"/circulo/{c.id}/puntos", data={"puntos": 12, "maximo": 4})
    db.expire_all()
    c = db.get(CirculoInnovacion, c.id)
    assert (c.puntos_por_persona, c.max_por_iniciativa) == (12, 4) and "Cambiar puntos" in admin.get(f"/circulo/{c.id}").text


def test_reabrir_votacion_cerrada_por_error_solo_admin(admin, manuel, db):
    from app.models import Iniciativa, Voto
    admin.post("/circulo", data={"mes": "2026-12"})
    c = db.scalar(select(CirculoInnovacion).order_by(CirculoInnovacion.id.desc()))
    ini = Iniciativa(circulo_id=c.id, orden=1, titulo="X", descripcion="d", fuentes={"ideas": [1]})
    db.add(ini)
    c.estado = "votacion"
    db.commit()
    manuel.post(f"/circulo/{c.id}/votar", data={"iniciativa_id": ini.id, "puntos": 2})
    assert 'data-open="cerrar-voto"' in admin.get(f"/circulo/{c.id}").text  # cerrar pide confirmación
    assert 'data-open="cerrar-voto"' not in manuel.get(f"/circulo/{c.id}").text  # y solo el administrador
    assert manuel.post(f"/circulo/{c.id}/cerrar-votacion").status_code == 403
    admin.post(f"/circulo/{c.id}/cerrar-votacion")
    assert "Reabrir votación" in admin.get(f"/circulo/{c.id}").text
    assert manuel.post(f"/circulo/{c.id}/reabrir-votacion").status_code == 403
    admin.post(f"/circulo/{c.id}/reabrir-votacion")
    db.expire_all()
    assert db.get(CirculoInnovacion, c.id).estado == "votacion" and db.scalar(select(Voto)).puntos == 2  # votos conservados


def test_votacion_muestra_top_10_y_ver_mas(admin, manuel, db):
    from app.models import Iniciativa
    admin.post("/circulo", data={"mes": "2026-12"})
    c = db.scalar(select(CirculoInnovacion).order_by(CirculoInnovacion.id.desc()))
    inis = [Iniciativa(circulo_id=c.id, orden=i + 1, titulo=f"Iniciativa {i + 1}", descripcion="d", fuentes={"ideas": [1]})
            for i in range(12)]
    db.add_all(inis)
    c.estado, c.puntos_por_persona = "votacion", 30
    db.commit()
    for ini in inis:
        manuel.post(f"/circulo/{c.id}/votar", data={"iniciativa_id": ini.id, "puntos": 1})
    admin.post(f"/circulo/{c.id}/cerrar-votacion")
    html = admin.get(f"/circulo/{c.id}").text
    assert html.count('class="vt-fila"') == 12 and html.count("data-vt-extra hidden") == 2
    assert "Ver más (2)" in html
