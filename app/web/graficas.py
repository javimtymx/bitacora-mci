"""Gráficas SVG generadas en el servidor (sin librerías de JavaScript)."""
from __future__ import annotations

from html import escape

from markupsafe import Markup

from ..services.indicadores import SerieMci, fmt

VERDE, ROJO, GRIS, ROSA, AMBAR = "#2E8B3D", "#D7261E", "#AEB7BF", "#F3A39E", "#F0A020"
TEAL, TEXTO2 = "#053B3F", "#5B6570"


def barras_brecha(serie: SerieMci, n: int = 8, w: int = 300, h: int = 64) -> Markup:
    pts = serie.puntos[-n:]
    vals = [p.brecha for p in pts]
    mx = max([abs(v) for v in vals if v is not None] or [1]) or 1
    bw, mid = w / n, h / 2
    s = [f'<svg viewBox="0 0 {w} {h}" width="100%" height="{h}" preserveAspectRatio="none" role="img" '
         f'aria-label="Brecha semanal contra el objetivo: arriba gana, abajo pierde">'
         f'<line x1="0" y1="{mid}" x2="{w}" y2="{mid}" stroke="#CBD3DA"/>']
    for i, v in enumerate(vals):
        if v is None:
            s.append(f'<rect x="{i*bw+bw*.3:.1f}" y="{mid-1}" width="{bw*.4:.1f}" height="2" fill="#E6EBEF"/>')
            continue
        bh = max(abs(v) / mx * (mid - 4), 2)
        y = mid - bh if v >= 0 else mid
        c = VERDE if v > 1e-9 else (ROJO if v < -1e-9 else GRIS)
        s.append(f'<rect x="{i*bw+bw*.18:.1f}" y="{y:.1f}" width="{bw*.64:.1f}" height="{bh:.1f}" rx="2" fill="{c}">'
                 f'<title>{pts[i].semana}: {v:+.3g}</title></rect>')
    s.append("</svg>")
    return Markup("".join(s))


def kardex(serie: SerieMci, eventos: list[tuple[str, str]], unidad: str = "", dec: int = 1, periodo: str = "semana",
           etiqueta=None) -> Markup:
    pts = serie.puntos
    nombre_p = "mes" if periodo == "mes" else "semana"
    n = len(pts)
    W, H = 900, 520
    x0, x1 = 120, 860
    X = (lambda i: x0 + i * (x1 - x0) / (n - 1)) if n > 1 else (lambda i: (x0 + x1) / 2)
    vals = [p.valor for p in pts if p.valor is not None] + [p.objetivo for p in pts if p.objetivo is not None]
    lo, hi = (min(vals), max(vals)) if vals else (0, 1)
    if hi - lo < 1e-9:
        lo, hi = lo - 1, hi + 1
    pad = (hi - lo) * 0.12
    lo, hi = lo - pad, hi + pad
    rango = hi - lo
    dec = 0 if rango >= 20 else (1 if rango >= 2 else min(dec, 3))
    yt, yb = 48, 190
    Y = lambda v: yb - (v - lo) / (hi - lo) * (yb - yt)
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Histórico {'mensual' if periodo == 'mes' else 'semanal'} del indicador, '
         f'su brecha y los compromisos de cada {nombre_p}">',
         f'<text x="8" y="22" font-size="12.5" font-weight="800" fill="#15191E">1 · Indicador</text>']
    for k in range(5):
        v = lo + (hi - lo) * k / 4
        s.append(f'<line x1="{x0}" x2="{x1}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#EEF1F4"/>'
                 f'<text x="{x0-24}" y="{Y(v)+4:.1f}" text-anchor="end" font-size="11" fill="{TEXTO2}">{fmt(v, dec)}{escape(unidad)}</text>')
    sems = [p.semana for p in pts]
    for j, (sem, _t) in enumerate(eventos[:9]):
        if sem in sems:
            i = sems.index(sem)
            s.append(f'<line x1="{X(i):.1f}" x2="{X(i):.1f}" y1="{yt-6}" y2="{H-34}" stroke="#2BA5A3" stroke-dasharray="3 4"/>'
                     f'<circle cx="{X(i):.1f}" cy="{yt-15}" r="9" fill="{TEAL}"/>'
                     f'<text x="{X(i):.1f}" y="{yt-11}" text-anchor="middle" font-size="11" font-weight="800" fill="#fff">{j+1}</text>')
    def linea(attr, color, extra):
        segs, cur = [], []
        for i, p in enumerate(pts):
            v = getattr(p, attr)
            if v is None:
                if cur:
                    segs.append(cur)
                cur = []
            else:
                cur.append(f"{X(i):.1f},{Y(v):.1f}")
        if cur:
            segs.append(cur)
        return "".join(f'<polyline points="{" ".join(sg)}" fill="none" stroke="{color}" {extra}/>' for sg in segs)
    s.append(linea("objetivo", "#8A949E", 'stroke-width="2" stroke-dasharray="6 5"'))
    s.append(linea("valor", TEAL, 'stroke-width="3"'))
    for i, p in enumerate(pts):
        if p.valor is not None:
            s.append(f'<circle cx="{X(i):.1f}" cy="{Y(p.valor):.1f}" r="3.5" fill="{TEAL}"><title>{p.semana}: '
                     f'{fmt(p.valor, dec)}{escape(unidad)}</title></circle>')
    # brecha
    gc = 250
    gaps = [p.brecha for p in pts]
    mx = max([abs(g) for g in gaps if g is not None] or [1]) or 1
    s.append(f'<text x="8" y="{gc-38}" font-size="12.5" font-weight="800" fill="#15191E">2 · Brecha vs objetivo</text>'
             f'<text x="{x0-24}" y="{gc-8}" text-anchor="end" font-size="11" fill="{TEXTO2}">gana ↑</text>'
             f'<text x="{x0-24}" y="{gc+18}" text-anchor="end" font-size="11" fill="{TEXTO2}">pierde ↓</text>'
             f'<line x1="{x0}" x2="{x1}" y1="{gc}" y2="{gc}" stroke="#CBD3DA"/>')
    bw = min(22, (x1 - x0) / max(n, 1) * 0.6)
    for i, g in enumerate(gaps):
        if g is None:
            continue
        bh = max(abs(g) / mx * 26, 2)
        y = gc - bh if g >= 0 else gc
        c = VERDE if g > 1e-9 else (ROJO if g < -1e-9 else GRIS)
        s.append(f'<rect x="{X(i)-bw/2:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="3" fill="{c}"/>')
    # compromisos
    cb = 400
    mxc = max([max(p.cumplidos, p.remediados + p.en_remediacion + p.solo_texto) for p in pts] or [1]) or 1
    unit = min(16, 70 / mxc)
    s.append(f'<text x="8" y="{cb-96}" font-size="12.5" font-weight="800" fill="#15191E">3 · Compromisos del {nombre_p}</text>'
             f'<text x="{x0-24}" y="{cb-8}" text-anchor="end" font-size="11" fill="{TEXTO2}">cumplidos ↑</text>'
             f'<text x="{x0-24}" y="{cb+18}" text-anchor="end" font-size="11" fill="{TEXTO2}">no cumplidos ↓</text>'
             f'<line x1="{x0}" x2="{x1}" y1="{cb}" y2="{cb}" stroke="#CBD3DA"/>')
    for i, p in enumerate(pts):
        if p.cumplidos:
            s.append(f'<rect x="{X(i)-bw/2:.1f}" y="{cb-p.cumplidos*unit:.1f}" width="{bw:.1f}" height="{p.cumplidos*unit:.1f}" rx="3" fill="{VERDE}"/>')
        y = cb + 1
        for cnt, col in ((p.remediados, ROSA), (p.en_remediacion, AMBAR), (p.solo_texto, ROJO)):
            if cnt:
                s.append(f'<rect x="{X(i)-bw/2:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{cnt*unit:.1f}" rx="3" fill="{col}"/>')
                y += cnt * unit
        pc = p.pct_cumplimiento
        if pc is not None:
            col = "#B3261E" if pc < 70 else ("#7A4600" if pc < 85 else "#1D6B2A")
            s.append(f'<text x="{X(i):.1f}" y="{cb-p.cumplidos*unit-6:.1f}" text-anchor="middle" font-size="10.5" '
                     f'font-weight="700" fill="{col}">{pc:.0f}%</text>')
        actual = i == n - 1
        s.append(f'<text x="{X(i):.1f}" y="{H-12}" text-anchor="middle" font-size="11.5" fill="{"#15191E" if actual else TEXTO2}" '
                 f'font-weight="{800 if actual else 400}">{escape(etiqueta(p.semana)) if etiqueta else "S" + p.semana[-2:]}</text>')
    s.append("</svg>")
    return Markup("".join(s))


def mapa_iniciativas(inis) -> Markup:
    """Impacto contra esfuerzo; el tamaño del círculo es la evidencia."""
    W, H = 560, 420
    x0, x1, y0, y1 = 70, 530, 30, 370
    X = lambda e: x0 + (e - 0.5) / 5 * (x1 - x0)
    Y = lambda i: y1 - (i - 0.5) / 5 * (y1 - y0)
    col = {"Ganancia rápida": VERDE, "Proyecto": "#6A4BC4", "Relleno": "#8A949E", "Reconsiderar": "#C26A00"}
    mx, my = X(2.5), Y(3.5)
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Mapa de impacto contra esfuerzo de las iniciativas">',
         f'<rect x="{x0}" y="{y0}" width="{mx-x0}" height="{my-y0}" fill="#DDF7DC" opacity=".5"/>',
         f'<line x1="{mx}" x2="{mx}" y1="{y0}" y2="{y1}" stroke="#CBD3DA" stroke-dasharray="4 4"/>',
         f'<line x1="{x0}" x2="{x1}" y1="{my}" y2="{my}" stroke="#CBD3DA" stroke-dasharray="4 4"/>',
         f'<rect x="{x0}" y="{y0}" width="{x1-x0}" height="{y1-y0}" fill="none" stroke="#CBD3DA"/>']
    for t, x, y, a in (("Ganancia rápida", x0 + 10, y0 + 20, "start"), ("Proyecto", x1 - 10, y0 + 20, "end"),
                       ("Relleno", x0 + 10, y1 - 10, "start"), ("Reconsiderar", x1 - 10, y1 - 10, "end")):
        s.append(f'<text x="{x}" y="{y}" text-anchor="{a}" font-size="12" font-weight="800" fill="{col[t]}">{t}</text>')
    for v in range(1, 6):
        s.append(f'<text x="{X(v)}" y="{y1+20}" text-anchor="middle" font-size="11.5" fill="{TEXTO2}">{v}</text>'
                 f'<text x="{x0-12}" y="{Y(v)+4}" text-anchor="end" font-size="11.5" fill="{TEXTO2}">{v}</text>')
    s.append(f'<text x="{(x0+x1)/2}" y="{H-6}" text-anchor="middle" font-size="12" font-weight="700" fill="#3F4A54">Esfuerzo →</text>'
             f'<text x="18" y="{(y0+y1)/2}" text-anchor="middle" font-size="12" font-weight="700" fill="#3F4A54" '
             f'transform="rotate(-90 18 {(y0+y1)/2})">Impacto →</text>')
    import math
    inis = sorted(inis, key=lambda i: i.orden)  # el #1 (más evidencia) queda al centro de su casilla
    muchos = len(inis) > 15
    vistos: dict[tuple[int, int], int] = {}
    for ini in inis:
        k = (ini.esfuerzo, ini.impacto)
        j = vistos.get(k, 0)
        vistos[k] = j + 1
        # varios en la misma casilla: en espiral (ángulo áureo) para que no se encimen
        a, d = j * 2.39996, 19 * math.sqrt(j)
        dx, dy = d * math.cos(a), d * math.sin(a)
        ev = sum(len(ini.fuentes.get(x, [])) for x in ("ideas", "hallazgos", "objeciones", "benchmark"))
        r = min(9 + ev * 0.8, 22 if muchos else 34)
        c = col.get(ini.cuadrante, "#8A949E")
        cx = min(max(X(ini.esfuerzo) + dx, x0 + r), x1 - r)
        cy = min(max(Y(ini.impacto) + dy, y0 + r), y1 - r)
        s.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{c}" fill-opacity=".18" stroke="{c}" stroke-width="2">'
                 f'<title>{escape(ini.titulo)}</title></circle>'
                 f'<text x="{cx:.1f}" y="{cy+5:.1f}" text-anchor="middle" font-size="{12 if muchos else 14}" font-weight="800" fill="#15191E">{ini.orden}</text>')
    s.append("</svg>")
    return Markup("".join(s))


def _arco(r: float, a0: float, a1: float) -> str:
    """Arco en sentido horario de a0 a a1 grados (0 = las 3 en punto)."""
    import math
    if a1 <= a0:
        a1 += 360
    p = lambda a: (r * math.cos(math.radians(a)), r * math.sin(math.radians(a)))
    (xa, ya), (xb, yb) = p(a0), p(a1)
    return f"M{xa:.2f},{ya:.2f} A{r},{r} 0 {1 if a1 - a0 > 180 else 0} 1 {xb:.2f},{yb:.2f}"


def _punto(r: float, a: float) -> tuple[float, float]:
    import math
    return r * math.cos(math.radians(a)), r * math.sin(math.radians(a))


def marca_onecore() -> str:
    """Símbolo de OneCore (anillos grises abiertos con puntos turquesa), centrado en 0,0 y de radio ~50."""
    gris, turq = "#4A4A4A", "#3FB8BE"
    anillos = [(42, 285, 215), (42, 320, 60), (30, 120, 60), (18, 300, 240)]
    puntos = [(42, 278), (30, 230), (30, 112)]
    d = " ".join(_arco(r, a, b) for r, a, b in anillos)
    out = [f'<path d="{d}" fill="none" stroke="{gris}" stroke-width="8" stroke-linecap="butt"/>']
    for r, a in puntos:
        x, y = _punto(r, a)
        out.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="6.5" fill="{turq}"/>')
    return "".join(out)


def logo_onecore(tam: int = 16) -> Markup:
    return Markup(f'<svg viewBox="-52 -52 104 104" width="{tam}" height="{tam}" aria-hidden="true" '
                  f'style="vertical-align:-3px">{marca_onecore()}</svg>')


def _escala(lo: float, hi: float, enteros: bool = False, marcas: int = 5) -> tuple[float, float, float]:
    """Rango y paso «redondos» para el eje: el paso es 1, 2 o 5 × 10ⁿ (mínimo 1 si son enteros)."""
    import math
    if hi <= lo:
        hi = lo + 1
    bruto = (hi - lo) / marcas
    base = 10 ** math.floor(math.log10(bruto))
    paso = next(m * base for m in (1, 2, 5, 10) if m * base >= bruto)
    if enteros:
        paso = max(1.0, round(paso))
    return math.floor(lo / paso) * paso, math.ceil(hi / paso) * paso, paso


def _num(v: float, dec: int) -> str:
    txt = f"{v:,.{dec}f}"
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


def corto(v, dec: int = 1) -> str:
    """Cifras grandes abreviadas para leerse de un vistazo: 6,300 → 6.3k · 55,000 → 55k · 1,250,000 → 1.3M."""
    if v is None:
        return "—"
    v = float(v)
    a = abs(v)
    if a >= 1_000_000:
        txt, suf = f"{v / 1_000_000:.1f}", "M"
    elif a >= 1_000:
        txt, suf = (f"{v / 1_000:.1f}" if a < 100_000 else f"{v / 1_000:.0f}"), "k"
    else:
        return _num(v, dec)
    return (txt[:-2] if txt.endswith(".0") else txt) + suf


def cabra(serie, grande: bool = True) -> Markup:
    """Meta (marca OneCore, punteada con triángulos) contra real (persona, línea sólida con círculos), semana a semana."""
    from datetime import timedelta
    from ..services.indicadores import viernes_de
    # acumulado: las dos líneas arrancan en 0 al inicio del periodo para que se lea el avance (en nivel no aplica)
    sems, metas, reales, cap = list(serie.sems), list(serie.meta), list(serie.real), list(serie.capturado)
    origen = serie.modo == "acumulado" and bool(sems)
    if origen:
        sems.insert(0, "inicio")
        metas.insert(0, 0.0 if any(v is not None for v in metas) else None)
        reales.insert(0, 0.0 if any(v is not None for v in reales) else None)
        cap.insert(0, True)
    n = len(sems)
    W, H = (760, 270) if grande else (440, 220)
    x0, x1, y0, y1 = 46, W - 34, 18, H - 30
    X = (lambda i: x0 + i * (x1 - x0) / (n - 1)) if n > 1 else (lambda i: (x0 + x1) / 2)
    vals = [v for v in metas + reales if v is not None]
    final = getattr(serie, "meta_final", None)
    if final is not None:
        vals.append(final)  # el eje alcanza la meta final aunque falte mucho para llegar
    # el eje siempre arranca en 0 (también en nivel) para que la distancia a la meta se vea en su proporción real
    lo = min(0.0, min(vals or [0]))
    hi = max(vals or [1]) * 1.12 or 1
    if (serie.unidad or "").strip().startswith("%") and max(vals or [0]) <= 100:
        hi = min(hi, 105)  # un porcentaje llega a 100: un poco de aire arriba para la marca de la meta
    # eje con marcas redondas (1, 2 o 5 × 10ⁿ); en acumulado siempre enteras
    enteros = serie.modo == "acumulado" or all(float(v).is_integer() for v in vals)  # conteos y sí/no: marcas enteras
    lo, hi, paso = _escala(lo, hi, enteros=enteros, marcas=6)
    pct = (serie.unidad or "").strip().startswith("%")
    miles = max(abs(lo), abs(hi)) >= 1000  # el eje en «k» o «M» cuando las cifras son grandes
    Y = lambda v: y1 - (v - lo) / (hi - lo) * (y1 - y0)
    fs = 12 if grande else 11
    u = escape(serie.unidad or "")
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" class="cabra-svg" '
         f'aria-label="{escape(serie.titulo)}: meta contra real por semana ({serie.modo})">']
    # bandas grises horizontales, como en la gráfica de referencia
    k = max(1, round((hi - lo) / paso))
    dec_eje = 0 if paso >= 1 else (1 if paso >= 0.1 else 2)
    for j in range(k + 1):
        ya = Y(lo + paso * j)
        if j < k and j % 2:
            yb = Y(lo + paso * (j + 1))
            s.append(f'<rect x="{x0}" y="{yb:.1f}" width="{x1 - x0}" height="{ya - yb:.1f}" fill="#E9EDF0"/>')
        if pct and lo + paso * j > 100 + 1e-9:
            continue  # un porcentaje no pasa de 100: el espacio de arriba queda sin etiqueta
        s.append(f'<text x="{x0 - 6}" y="{ya + 4:.1f}" text-anchor="end" font-size="{fs - 1}" fill="{TEXTO2}">'
                 f'{corto(lo + paso * j, dec_eje) if miles else _num(lo + paso * j, dec_eje)}</text>')
    por_mes = getattr(serie, "periodo", "semana") == "mes"
    for i, sm in enumerate(sems):
        if por_mes:
            if sm == "inicio":
                et = f"Inicio{'' if not grande else f' · 1/{int(sems[1][5:7])}'}"
            else:
                from ..services.indicadores import nombre_mes
                et = nombre_mes(sm, anio=False)[:3] + ("" if not grande else f" {sm[2:4]}")
            s.append(f'<text x="{X(i):.1f}" y="{H - 10}" text-anchor="middle" font-size="{fs - 1}" fill="{TEXTO2}">{et}</text>')
            continue
        if sm == "inicio":
            d = viernes_de(sems[1]) - timedelta(days=4)  # lunes de la primera semana
            et = f"Inicio{'' if not grande else f' · {d.day}/{d.month}'}"
        else:
            d = viernes_de(sm) - timedelta(days=4)  # se rotula con su lunes (la semana es del mes en que empieza)
            et = f'S{int(sm.split("-W")[1])}{"" if not grande else f" · {d.day}/{d.month}"}'
        s.append(f'<text x="{X(i):.1f}" y="{H - 10}" text-anchor="middle" font-size="{fs - 1}" fill="{TEXTO2}">{et}</text>')

    def tramo(serie_v, estilo):
        pts = [(X(i), Y(v)) for i, v in enumerate(serie_v) if v is not None]
        if len(pts) < 2:
            return ""
        d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        return f'<polyline points="{d}" fill="none" {estilo}/>'

    if final is not None:  # meta final (con fecha): línea de referencia arriba, con su etiqueta
        yf = Y(final)
        s.append(f'<line x1="{x0}" x2="{x1}" y1="{yf:.1f}" y2="{yf:.1f}" stroke="#C9A227" stroke-width="1.5" stroke-dasharray="8 5"/>')
        tam_l = 26 if grande else 20  # deja libre el lugar de la marca OneCore al final de la meta
        s.append(f'<text x="{x1 - tam_l - 6:.1f}" y="{yf - 6:.1f}" text-anchor="end" font-size="{fs}" font-weight="700" fill="#8A6D0B" '
                 f'stroke="#fff" stroke-width="3" paint-order="stroke">{escape(serie.meta_final_txt)}: '
                 f'{corto(final, max(serie.dec, 2))}{"%" if pct else (" " + u if u and len(serie.unidad) <= 14 else "")}</text>')
    s.append(tramo(metas, f'stroke="#8C959E" stroke-width="2" stroke-dasharray="3 4"'))
    s.append(tramo(reales, f'stroke="{TEAL}" stroke-width="2.5"'))
    for i, v in enumerate(metas):
        if v is None or (origen and i == 0):  # el punto de partida en 0 no lleva marca
            continue
        x, y = X(i), Y(v)
        s.append(f'<path d="M{x:.1f},{y - 5:.1f} L{x + 5:.1f},{y + 4:.1f} L{x - 5:.1f},{y + 4:.1f} Z" fill="#8C959E">'
                 f'<title>{sems[i]} · meta{" acumulada" if serie.modo == "acumulado" else ""}: '
                 f'{_num(v, serie.dec)} {u}</title></path>')
    for i, v in enumerate(reales):
        if v is None or (origen and i == 0):
            continue
        lleno = cap[i]
        s.append(f'<circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="{5 if grande else 4}" '
                 f'fill="{TEAL if lleno else "#fff"}" stroke="{TEAL}" stroke-width="2"><title>{sems[i]} · real'
                 f'{" acumulado" if serie.modo == "acumulado" else ""}: {_num(v, serie.dec)} {u}'
                 f'{"" if lleno else " (sin captura esa semana)"}</title></circle>')
    # cabra al final de la meta y persona en el último real
    im = max((i for i, v in enumerate(metas) if v is not None), default=None)
    ir = max((i for i, v in enumerate(reales) if v is not None), default=None)
    tam = 26 if grande else 20
    if im is not None:
        e = tam * 1.25 / 104
        s.append(f'<g transform="translate({X(im) - tam * .6:.1f},{Y(metas[im]) - tam * .75:.1f}) scale({e:.3f})">'
                 f'<title>Meta (objetivo)</title>{marca_onecore()}</g>')
    if ir is not None:
        s.append(f'<text x="{X(ir) + 6:.1f}" y="{Y(reales[ir]) + tam * .35:.1f}" font-size="{tam}">'
                 f'🚶<title>Real (persona)</title></text>')
        # el valor actual, encima del último punto real (con halo blanco para que se lea sobre las líneas)
        txt = corto(reales[ir], max(serie.dec, 2)) + ("%" if pct else "")
        ya = Y(reales[ir]) - (12 if grande else 10)
        mt = metas[ir] if ir < len(metas) else None
        if mt is not None and abs(Y(mt) - ya) < 14 and Y(mt) < Y(reales[ir]):
            ya = Y(reales[ir]) + (22 if grande else 18)  # la meta pasa justo encima: la cifra va abajo del punto
        if ya < y0 + 4:
            ya = Y(reales[ir]) + (22 if grande else 18)
        s.append(f'<text x="{X(ir):.1f}" y="{ya:.1f}" text-anchor="{"end" if ir == n - 1 else "middle"}" '
                 f'font-size="{fs + (3 if grande else 1)}" font-weight="700" fill="{TEAL}" stroke="#fff" stroke-width="4" '
                 f'paint-order="stroke" class="cb-actual">{escape(txt)}<title>Valor actual: {_num(reales[ir], serie.dec)} {u}'
                 f'</title></text>')
    if not vals:
        s.append(f'<text x="{(x0 + x1) / 2}" y="{(y0 + y1) / 2}" text-anchor="middle" font-size="{fs + 1}" '
                 f'fill="{TEXTO2}">Sin capturas ni meta en estas semanas</text>')
    s.append("</svg>")
    return Markup("".join(s))


def mapa_oportunidades(puntos: list[dict], ancho: int = 760, alto: int = 420) -> Markup:
    """Mapa de oportunidades (Outcome-Driven Innovation): importancia para el cliente contra qué tan resuelto está hoy.
    Arriba a la izquierda queda lo importante y sin resolver: lo que se ataca primero."""
    colores = {"trabajos": "#1D4ED8", "frustraciones": "#DC2626", "alegrias": "#16A34A"}
    x0, x1, y0, y1 = 56, ancho - 20, 34, alto - 46
    X = lambda v: x0 + (0.04 + v * 0.92) * (x1 - x0)           # margen interior: los puntos no se montan en el borde
    Y = lambda v: y1 - (0.04 + v / 10 * 0.92) * (y1 - y0)
    s = [f'<svg viewBox="0 0 {ancho} {alto}" width="100%" role="img" aria-label="Mapa de oportunidades: importancia contra qué tan resuelto está">',
         f'<rect x="{x0}" y="{y0}" width="{(x1 - x0) / 2:.1f}" height="{(y1 - y0) / 2:.1f}" fill="#FEF2F2"/>',
         f'<text x="{x0 + 4}" y="{y0 - 10}" font-size="12" font-weight="700" fill="#B91C1C">Atacar primero: importante y sin resolver</text>',
         f'<text x="{x1 - 4}" y="{y0 - 10}" font-size="12" font-weight="700" fill="#15803D" text-anchor="end">Fortaleza: importante y resuelto</text>',
         f'<text x="{x0 + 8}" y="{y1 - 8}" font-size="12" fill="{TEXTO2}">Poco importante y sin resolver</text>',
         f'<text x="{x1 - 8}" y="{y1 - 8}" font-size="12" fill="{TEXTO2}" text-anchor="end">Resuelto de más</text>',
         f'<line x1="{(x0 + x1) / 2:.1f}" y1="{y0}" x2="{(x0 + x1) / 2:.1f}" y2="{y1}" stroke="#D5DCE1" stroke-dasharray="4 4"/>',
         f'<line x1="{x0}" y1="{(y0 + y1) / 2:.1f}" x2="{x1}" y2="{(y0 + y1) / 2:.1f}" stroke="#D5DCE1" stroke-dasharray="4 4"/>',
         f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="none" stroke="#C9D2D8"/>']
    for v in (0, 2.5, 5, 7.5, 10):
        s.append(f'<text x="{x0 - 8}" y="{Y(v) + 4:.1f}" font-size="11" fill="{TEXTO2}" text-anchor="end">{v:g}</text>')
    for v, et in ((0, "No resuelto"), (0.5, "A medias"), (1, "Resuelto")):
        s.append(f'<text x="{X(v):.1f}" y="{y1 + 18}" font-size="11" fill="{TEXTO2}" text-anchor="middle">{et}</text>')
    s.append(f'<text x="{(x0 + x1) / 2:.1f}" y="{alto - 6}" font-size="12" fill="{TEXTO2}" text-anchor="middle">Qué tan resuelto está hoy →</text>')
    s.append(f'<text x="16" y="{(y0 + y1) / 2:.1f}" font-size="12" fill="{TEXTO2}" text-anchor="middle" transform="rotate(-90 16 {(y0 + y1) / 2:.1f})">Importancia para el cliente →</text>')
    import random
    rnd = random.Random(7)  # dispersión estable para que no se encimen los puntos con el mismo valor
    for p in sorted(puntos, key=lambda p: -p["r"]):
        cx = X(min(max(p["x"] + rnd.uniform(-0.035, 0.035), 0), 1))
        cy = Y(min(max(p["y"] + rnd.uniform(-0.18, 0.18), 0), 10))
        r = 4 + min(p["r"], 30) / 3
        s.append(f'<a href="#el-{escape(p["id"])}"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{colores.get(p["bloque"], "#64748B")}" '
                 f'fill-opacity=".55" stroke="#fff"><title>{escape(p["id"])} · {escape(p["texto"])} · oportunidad {p["r"]:g} · '
                 f'{p["clientes"]} cliente(s)</title></circle></a>')
    s.append("</svg>")
    return Markup("".join(s))
