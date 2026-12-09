"""Pestaña Gráfica del tablero: marca OneCore (meta) contra persona (real) acumulado y modal de compromisos por mes."""
from datetime import date
from types import SimpleNamespace as NS

from app.services import graficas_mci as gm
from app.web import graficas


def _celda(s, v, m):
    return NS(semana=s, valor=v, meta=m)


def test_predictiva_acumulada_y_nivel():
    sems = ["2026-W46", "2026-W47", "2026-W48", "2026-W49", "2026-W50"]
    ver = NS(unidad="cotizaciones", sentido="mayor", meta_semanal=16, vigente_desde=date(2020, 1, 1), vigente_hasta=None, version=1)
    p = NS(id=1, nombre="Cotizaciones", versiones=[ver])
    fila = [_celda(sems[0], 10, 30), _celda(sems[1], None, 30),  # 30 = meta de una versión anterior: no se suma
             _celda(sems[2], 20, 16), _celda(sems[3], 12, 16),
            _celda(sems[4], None, 16)]
    s = gm.serie_predictiva(p, fila, sems)
    assert s.modo == "acumulado"
    assert s.meta == [16, 32, 48, 64, 80]  # siempre la meta actual (16), sin el histórico
    assert s.real == [10, 10, 30, 42, None]  # la semana sin captura suma 0; la actual sin captura no se pinta
    assert s.capturado == [True, False, True, True, False]
    assert s.ultimo == (42, 64) and s.ganando is False
    svg = str(graficas.cabra(s))
    assert ">Inicio · " in svg  # el acumulado arranca en 0 al inicio del periodo
    assert "Meta (objetivo)" in svg and "#3FB8BE" in svg and "🚶" in svg and "sin captura esa semana" in svg
    ver.unidad = "% de uso"
    s2 = gm.serie_predictiva(p, fila, sems)
    assert s2.modo == "nivel" and s2.meta[0] == 16 and s2.real[2] == 20
    assert "Inicio" not in str(graficas.cabra(s2))  # en nivel (porcentajes) no se arranca en 0


def test_n_semanas_y_mes_del_lunes():
    from app.services import indicadores as ind
    assert gm.n_semanas("2026-12") == 4 and gm.n_semanas("2026-11") == 5
    assert ind.mes_de("2026-W49") == "2026-11" and ind.mes_de("2026-W50") == "2026-12"  # S49 empieza el lun 30/nov
    assert ind.ultima_semana("2026-11") == "2026-W49" and ind.ultima_semana("2026-12") == "2026-W53"




def test_tablero_area_trae_pestana_grafica(admin, db):
    from sqlalchemy import select
    from app.models import Area
    for a in db.scalars(select(Area)):
        r = admin.get(f"/?area={a.clave}")
        assert r.status_code == 200, (a.clave, r.text[:400])
        if 'data-vista="pred"' in r.text:
            assert 'data-vista="graf"' in r.text and 'data-vista-panel="graf"' in r.text
            assert "Ver compromisos ejecutados por mes" in r.text and 'id="cb-ej-' in r.text
            if 'class="cb-pal"' in r.text:  # cada palanca abre el modal con su gráfica grande y sus compromisos por mes
                assert 'id="cb-palm"' in r.text and 'data-fill-cb-pal-i="0"' in r.text and "Compromisos por mes" in r.text
