"""Carga de tareas de un proyecto desde Excel.

La plantilla trae los catálogos del propio proyecto (responsables, sprints, entregas y estados) como listas
desplegables, para que lo que se capture tenga sentido. La carga es «todo o nada»: si un renglón no pasa la
validación no se crea ninguna tarea y se devuelve la lista de errores por renglón y columna.
"""
from __future__ import annotations

import io
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from sqlalchemy.orm import Session

from ..models import TAREA_ESTADOS, Proyecto, Tarea, Usuario
from . import proyectos as pj

HOJA = "Tareas"
COLUMNAS = [  # (encabezado, ancho, ayuda)
    ("Título *", 46, "Obligatorio. Qué hay que hacer, en una línea (mínimo 3 caracteres)."),
    ("Descripción", 50, "Opcional. Detalle, criterio de terminado o notas."),
    ("Responsable", 34, "Opcional. Elige de la lista (correo de la persona). Vacío = sin asignar."),
    ("Sprint", 28, "Opcional. Elige un sprint abierto del proyecto. Vacío = sin sprint."),
    ("Entrega", 26, "Opcional. Elige una entrega del proyecto. Vacío = sin entrega."),
    ("Estado", 16, "Opcional. Backlog, Por hacer, En curso, En revisión o Hecho. Vacío = Backlog."),
    ("Fecha de entrega", 18, "Opcional. Fecha (dd/mm/aaaa)."),
    ("Horas estimadas", 16, "Opcional. Número de 0 a 500, con decimales (ej. 1.5)."),
]
MAX_FILAS = 500
VERDE = "053B3F"


def _norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return " ".join(s.lower().split())


def catalogos(db: Session, p: Proyecto) -> dict:
    gente = pj.ingenieros(db) or []
    if not gente:
        from sqlalchemy import select
        gente = list(db.scalars(select(Usuario).where(Usuario.activo.is_(True)).order_by(Usuario.nombre)))
    return {
        "responsables": [g for g in gente if g.activo],
        "sprints": [s for s in p.sprints if s.estado != "cerrado"],
        "entregas": [e for e in p.entregas if e.etapa != "implementada"],
        "estados": list(TAREA_ESTADOS.items()),
    }


def plantilla(db: Session, p: Proyecto) -> bytes:
    cat = catalogos(db, p)
    wb = Workbook()
    ws = wb.active
    ws.title = HOJA
    titulo = Font(bold=True, color="FFFFFF")
    for i, (enc, ancho, ayuda) in enumerate(COLUMNAS, 1):
        c = ws.cell(row=1, column=i, value=enc)
        c.font, c.fill = titulo, PatternFill("solid", fgColor=VERDE)
        c.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[c.column_letter].width = ancho
        from openpyxl.comments import Comment
        c.comment = Comment(ayuda, "Bitácora MCI")
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "A2"
    for fila in range(2, MAX_FILAS + 2):
        ws.cell(row=fila, column=7).number_format = "DD/MM/YYYY"
        ws.cell(row=fila, column=8).number_format = "0.0#"

    # catálogos en una hoja aparte (visible: así se sabe qué se puede elegir)
    cs = wb.create_sheet("Catálogos")
    listas = [("Responsable", [g.email for g in cat["responsables"]], [g.nombre for g in cat["responsables"]]),
              ("Sprint", [s.nombre for s in cat["sprints"]], [f"{s.inicio:%d/%m} – {s.fin:%d/%m}" for s in cat["sprints"]]),
              ("Entrega", [e.nombre for e in cat["entregas"]], [e.version or "" for e in cat["entregas"]]),
              ("Estado", [t for _k, t in cat["estados"]], ["" for _ in cat["estados"]])]
    col = 1
    rangos = {}
    for nombre, valores, notas in listas:
        h = cs.cell(row=1, column=col, value=nombre)
        h.font, h.fill = titulo, PatternFill("solid", fgColor=VERDE)
        n = cs.cell(row=1, column=col + 1, value="Referencia")
        n.font, n.fill = titulo, PatternFill("solid", fgColor=VERDE)
        for j, (v, nt) in enumerate(zip(valores, notas), 2):
            cs.cell(row=j, column=col, value=v)
            cs.cell(row=j, column=col + 1, value=nt)
        letra = cs.cell(row=1, column=col).column_letter
        cs.column_dimensions[letra].width = 34
        cs.column_dimensions[cs.cell(row=1, column=col + 1).column_letter].width = 22
        if valores:
            rangos[nombre] = f"'Catálogos'!${letra}$2:${letra}${len(valores) + 1}"
        col += 3

    # listas desplegables y validaciones en la hoja de captura
    def lista(nombre: str, columna: str):
        if nombre not in rangos:
            return
        dv = DataValidation(type="list", formula1=rangos[nombre], allow_blank=True, showErrorMessage=True,
                            errorTitle="Valor fuera del catálogo", error=f"Elige un valor de la lista de {nombre} (hoja Catálogos).")
        ws.add_data_validation(dv)
        dv.add(f"{columna}2:{columna}{MAX_FILAS + 1}")
    lista("Responsable", "C")
    lista("Sprint", "D")
    lista("Entrega", "E")
    lista("Estado", "F")
    dv_f = DataValidation(type="date", operator="greaterThan", formula1="DATE(2020,1,1)", allow_blank=True, showErrorMessage=True,
                          errorTitle="Fecha no válida", error="Escribe una fecha dd/mm/aaaa.")
    dv_h = DataValidation(type="decimal", operator="between", formula1="0", formula2="500", allow_blank=True, showErrorMessage=True,
                          errorTitle="Horas no válidas", error="Escribe un número de 0 a 500.")
    dv_t = DataValidation(type="textLength", operator="between", formula1="0", formula2="250", allow_blank=True, showErrorMessage=True,
                          errorTitle="Título muy largo", error="Máximo 250 caracteres.")
    for dv, rango in ((dv_f, f"G2:G{MAX_FILAS + 1}"), (dv_h, f"H2:H{MAX_FILAS + 1}"), (dv_t, f"A2:A{MAX_FILAS + 1}")):
        ws.add_data_validation(dv)
        dv.add(rango)

    # instrucciones
    ins = wb.create_sheet("Cómo llenar", 0)
    ins.column_dimensions["A"].width = 24
    ins.column_dimensions["B"].width = 90
    ins["A1"] = f"Carga de tareas · PR-{p.id} {p.nombre}"
    ins["A1"].font = Font(bold=True, size=14, color=VERDE)
    pasos = ["Captura una tarea por renglón en la hoja «Tareas», desde el renglón 2. No cambies los encabezados.",
             "Responsable, Sprint, Entrega y Estado se eligen de la lista: salen de la hoja «Catálogos» de ESTE proyecto.",
             "Si falta un sprint o una entrega, créalo primero en el proyecto y descarga de nuevo la plantilla.",
             f"Hasta {MAX_FILAS} tareas por archivo. Los renglones vacíos se ignoran.",
             "Al cargar, la Bitácora valida todo: si un renglón tiene un error no se crea ninguna tarea y verás qué corregir.",
             "Una tarea con el mismo título que una que ya existe en el proyecto se marca como error (para no duplicar)."]
    for i, t in enumerate(pasos, 3):
        ins.cell(row=i, column=1, value=f"Paso {i - 2}").font = Font(bold=True)
        ins.cell(row=i, column=2, value=t).alignment = Alignment(wrap_text=True)
    fila = len(pasos) + 5
    ins.cell(row=fila, column=1, value="Columna").font = Font(bold=True)
    ins.cell(row=fila, column=2, value="Qué va").font = Font(bold=True)
    for k, (enc, _a, ayuda) in enumerate(COLUMNAS, fila + 1):
        ins.cell(row=k, column=1, value=enc)
        ins.cell(row=k, column=2, value=ayuda).alignment = Alignment(wrap_text=True)
    wb.active = 1
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


@dataclass
class Resultado:
    tareas: list[dict] = field(default_factory=list)
    errores: list[tuple[int, str, str]] = field(default_factory=list)  # (renglón, columna, mensaje)

    @property
    def ok(self) -> bool:
        return not self.errores and bool(self.tareas)


def _fecha(v) -> date | None | str:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return "error"


def validar(db: Session, p: Proyecto, contenido: bytes) -> Resultado:
    r = Resultado()
    try:
        wb = load_workbook(io.BytesIO(contenido), data_only=True, read_only=True)
    except Exception:  # noqa: BLE001
        r.errores.append((0, "Archivo", "No se pudo leer: sube el .xlsx de la plantilla (no .xls ni .csv)."))
        return r
    if HOJA not in wb.sheetnames:
        r.errores.append((0, "Archivo", f"No encontré la hoja «{HOJA}». Descarga la plantilla y captura ahí."))
        return r
    ws = wb[HOJA]
    filas = list(ws.iter_rows(values_only=True))
    if not filas:
        r.errores.append((0, "Archivo", "La hoja está vacía."))
        return r
    enc = [_norm(x).rstrip(" *") for x in filas[0][:len(COLUMNAS)]]
    esperado = [_norm(c[0]).rstrip(" *") for c in COLUMNAS]
    if enc != esperado:
        r.errores.append((1, "Encabezados", "Los encabezados no coinciden con la plantilla. Descarga la plantilla de nuevo y no muevas columnas."))
        return r

    cat = catalogos(db, p)
    por_correo = {_norm(g.email): g for g in cat["responsables"]}
    por_nombre = {_norm(g.nombre): g for g in cat["responsables"]}
    sprints = {_norm(s.nombre): s for s in cat["sprints"]}
    entregas = {_norm(e.nombre): e for e in cat["entregas"]}
    estados = {_norm(t): k for k, t in cat["estados"]} | {_norm(k): k for k, _t in cat["estados"]}
    existentes = {_norm(t.titulo) for t in p.tareas}
    vistos: dict[str, int] = {}

    datos = [f for f in filas[1:] if any(v not in (None, "") and str(v).strip() for v in f[:len(COLUMNAS)])]
    if len(datos) > MAX_FILAS:
        r.errores.append((0, "Archivo", f"Trae {len(datos)} tareas; el máximo por archivo es {MAX_FILAS}."))
        return r
    num = 1
    for f in filas[1:]:
        num += 1
        f = list(f[:len(COLUMNAS)]) + [None] * (len(COLUMNAS) - len(f[:len(COLUMNAS)]))
        if not any(v not in (None, "") and str(v).strip() for v in f):
            continue
        titulo, desc, resp, sprint, entrega, estado, fecha, horas = f
        errs = []
        t = " ".join(str(titulo or "").split())
        if len(t) < 3:
            errs.append(("Título", "Escribe el título (mínimo 3 caracteres)."))
        elif len(t) > 250:
            errs.append(("Título", "Máximo 250 caracteres."))
        elif _norm(t) in existentes:
            errs.append(("Título", "Ya existe una tarea con este título en el proyecto."))
        elif _norm(t) in vistos:
            errs.append(("Título", f"Repetido en el archivo (renglón {vistos[_norm(t)]})."))
        vistos.setdefault(_norm(t), num)
        g = None
        if resp not in (None, ""):
            g = por_correo.get(_norm(resp)) or por_nombre.get(_norm(resp))
            if not g:
                errs.append(("Responsable", f"«{resp}» no está en el catálogo de responsables."))
        s = None
        if sprint not in (None, ""):
            s = sprints.get(_norm(sprint))
            if not s:
                errs.append(("Sprint", f"«{sprint}» no es un sprint abierto de este proyecto."))
        e = None
        if entrega not in (None, ""):
            e = entregas.get(_norm(entrega))
            if not e:
                errs.append(("Entrega", f"«{entrega}» no es una entrega de este proyecto."))
        k = "backlog"
        if estado not in (None, ""):
            k = estados.get(_norm(estado))
            if not k:
                errs.append(("Estado", f"«{estado}» no es un estado válido (Backlog, Por hacer, En curso, En revisión, Hecho)."))
        fe = _fecha(fecha)
        if fe == "error":
            errs.append(("Fecha de entrega", f"«{fecha}» no es una fecha (usa dd/mm/aaaa)."))
        h = None
        if horas not in (None, ""):
            try:
                h = round(float(str(horas).replace(",", ".")), 2)
                if not 0 <= h <= 500:
                    raise ValueError
            except ValueError:
                errs.append(("Horas estimadas", f"«{horas}» debe ser un número de 0 a 500."))
        if errs:
            r.errores += [(num, c, m) for c, m in errs]
            continue
        r.tareas.append({"renglon": num, "titulo": t, "descripcion": str(desc or "").strip(), "asignado": g, "sprint": s,
                         "entrega": e, "estado": k, "fecha": fe, "horas": h})
    if not r.tareas and not r.errores:
        r.errores.append((0, "Archivo", "No hay tareas capturadas en la hoja «Tareas»."))
    return r


def importar(db: Session, u: Usuario, p: Proyecto, r: Resultado) -> int:
    from ..models import utcnow
    for x in r.tareas:
        db.add(Tarea(proyecto_id=p.id, titulo=x["titulo"][:250], descripcion=x["descripcion"], estado=x["estado"],
                     asignado_id=x["asignado"].id if x["asignado"] else None, sprint_id=x["sprint"].id if x["sprint"] else None,
                     entrega_id=x["entrega"].id if x["entrega"] else None, fecha_entrega=x["fecha"], horas=x["horas"],
                     creado_por=u.id, bloqueo="", hecho_en=utcnow() if x["estado"] == "hecho" else None))
    pj._evento(db, p, "tareas", u, a="carga de Excel", motivo=f"{len(r.tareas)} tarea(s) cargadas desde Excel")
    return len(r.tareas)
