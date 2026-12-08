"""Captura por periodo con histórico: grid de 3 meses, motivo obligatorio al corregir y bitácora de cambios."""
from sqlalchemy import select

from app.models import Area, Edicion, Medicion
from app.services import captura_historial as ch
from app.services import indicadores, ventas_auto
from app.services.util import hoy, semana_iso


def _pred_de_manuel(db):
    from app.models import Usuario
    yo = db.scalar(select(Usuario).where(Usuario.email == "mcoronado@onecore.mx"))
    m = next(x for x in indicadores.mcis_de(db) if not ventas_auto.es_auto(x) and x.predictivas
             and (x.dueno_id == yo.id or (yo.rol == "lider" and yo.area_id == x.area_id)))
    return m, next(x for x in m.predictivas if x.activo)


def test_ventanas():
    sems = ch.ventana_semanas()
    assert sems[-1] == semana_iso(hoy()) and 13 <= len(sems) <= 15  # ~3 meses de semanas, hasta la actual
    meses = ch.ventana_meses()
    assert len(meses) == 3 and meses[-1] == indicadores.mes_actual()


def test_grid_captura_motivo_y_bitacora(manuel, mario, db):
    m, p = _pred_de_manuel(db)
    url = f"/indicadores/historial/pred/{p.id}"
    sems = ch.ventana_semanas()
    html = manuel.get(url).text
    assert "Bitácora de cambios" in html and f'name="v_{sems[0]}"' in html and f'name="v_{sems[-1]}"' in html
    assert html.count('class="ch-mes"') >= 3  # el mes como columna compartida arriba de sus semanas
    # capturar dos semanas faltantes
    manuel.post(url, data={f"v_{sems[-2]}": "5", f"v_{sems[-3]}": "4"})
    db.expire_all()
    vp = [v.id for v in p.versiones]
    assert db.scalar(select(Medicion).where(Medicion.tipo == "predictiva", Medicion.version_id.in_(vp),
                                            Medicion.periodo == sems[-2])).valor == 5
    # corregir sin motivo no cambia nada
    manuel.post(url, data={f"v_{sems[-2]}": "6"})
    db.expire_all()
    assert db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sems[-2])).valor == 5
    # vacío no borra
    manuel.post(url, data={f"v_{sems[-3]}": ""})
    db.expire_all()
    assert db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sems[-3])).valor == 4
    # con motivo sí, y queda en la bitácora con antes → después
    manuel.post(url, data={f"v_{sems[-2]}": "6", "motivo": "Se recontó con el reporte"})
    db.expire_all()
    assert db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sems[-2])).valor == 6
    log = ch.bitacora(db, "pred", p.id)
    assert any(e.antes["valor"] == 5 and e.despues["valor"] == 6 and e.motivo == "Se recontó con el reporte" for e in log)
    assert any(e.antes["valor"] is None and e.despues["valor"] == 4 for e in log)  # la primera captura también
    html = manuel.get(url).text
    assert "Se recontó con el reporte" in html and "ch-pin" in html  # señal de modificado recientemente
    # el tablero marca el lápiz con el punto de cambio reciente
    a = db.get(Area, m.area_id)
    assert "tt-lapiz-a rec" in manuel.get(f"/?area={a.clave}").text


def test_sin_permiso_no_captura(admin, db):
    from app.models import Usuario
    from tests.conftest import login
    m, p = _pred_de_manuel(db)
    otro = db.scalar(select(Usuario).where(Usuario.rol == "colaborador", Usuario.activo.is_(True)))
    if otro is None:
        return
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app)
    login(c, otro.email)
    sem = ch.ventana_semanas()[-1]
    c.post(f"/indicadores/historial/pred/{p.id}", data={f"v_{sem}": "9"})
    db.expire_all()
    vp = [v.id for v in p.versiones]
    med = db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sem))
    assert med is None or float(med.valor) != 9
    assert db.scalar(select(Edicion).where(Edicion.entidad == "med_pred", Edicion.entidad_id == p.id)) is None


def test_pantalla_captura_en_grid(manuel, db):
    m, p = _pred_de_manuel(db)
    sems, meses = ch.ventana_semanas(), ch.ventana_meses()
    html = manuel.get("/indicadores/captura").text
    assert f'name="v_{m.id}_{meses[-1]}"' in html and f'name="v_{p.id}_{sems[-1]}"' in html
    assert f'href="/indicadores/historial/pred/{p.id}"' in html  # cada renglón abre su bitácora
    # capturar varias semanas y meses a la vez
    manuel.post("/indicadores/captura-grid", data={"seccion": "predictivas", f"v_{p.id}_{sems[-4]}": "2", f"v_{p.id}_{sems[-5]}": "1"})
    manuel.post("/indicadores/captura-grid", data={"seccion": "mci", f"v_{m.id}_{meses[0]}": "11", f"nota_{m.id}": "Cierre"})
    db.expire_all()
    vp = [v.id for v in p.versiones]
    assert db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sems[-5])).valor == 1
    vm = [v.id for v in m.versiones]
    assert db.scalar(select(Medicion).where(Medicion.tipo == "mci", Medicion.version_id.in_(vm), Medicion.periodo == meses[0])).valor == 11
    # corregir sin motivo: no guarda nada del lote
    manuel.post("/indicadores/captura-grid", data={"seccion": "predictivas", f"v_{p.id}_{sems[-5]}": "9", f"v_{p.id}_{sems[-6]}": "7"})
    db.expire_all()
    assert db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sems[-5])).valor == 1
    assert db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sems[-6])) is None
    manuel.post("/indicadores/captura-grid", data={"seccion": "predictivas", f"v_{p.id}_{sems[-5]}": "9", "motivo": "Faltaba un registro"})
    db.expire_all()
    assert db.scalar(select(Medicion).where(Medicion.version_id.in_(vp), Medicion.periodo == sems[-5])).valor == 9
    assert any(e.motivo == "Faltaba un registro" and e.antes["valor"] == 1 for e in ch.bitacora(db, "pred", p.id))


def test_renombrar_mci_y_predictiva(admin, manuel, db):
    from app.models import Auditoria
    m, p = _pred_de_manuel(db)
    html = admin.get("/admin/catalogo").text
    assert f'data-open="ren-mci-{m.id}"' in html and f'id="ren-pred-{p.id}"' in html
    antes = m.nombre
    admin.post(f"/admin/mci/{m.id}/nombre", data={"nombre": "  Venta   Nueva Corporativa ", "motivo": "Plan 2027"})
    admin.post(f"/admin/predictivas/{p.id}/nombre", data={"nombre": "Cotizaciones cross selling"})
    db.expire_all()
    assert db.get(type(m), m.id).nombre == "Venta Nueva Corporativa"
    assert db.get(type(p), p.id).nombre == "Cotizaciones cross selling"
    a = db.scalar(select(Auditoria).where(Auditoria.accion == "renombrar", Auditoria.entidad == "mci", Auditoria.entidad_id == m.id))
    assert a.detalle["antes"] == antes and a.detalle["motivo"] == "Plan 2027"
    # solo Dirección / admin
    r = manuel.post(f"/admin/mci/{m.id}/nombre", data={"nombre": "Otro nombre"}, follow_redirects=False)
    db.expire_all()
    assert db.get(type(m), m.id).nombre == "Venta Nueva Corporativa"
