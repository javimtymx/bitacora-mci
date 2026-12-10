"""Modelo de datos de la Bitácora MCI.

Principios:
- La estrategia es versionada: una MCI o medida predictiva nunca se edita en sitio;
  un cambio de meta crea una versión nueva con vigencia, así el histórico conserva
  contra qué meta se midió cada semana.
- Las estrategias (palancas) llevan bitácora de eventos: por qué se activaron,
  pausaron o descartaron, con evidencia.
- Las excepciones al cumplimiento se solicitan, se aprueban y quedan registradas;
  el cálculo las aplica, pero nunca borra el dato original.
- Los parámetros del sistema (umbrales, automatizaciones) guardan historial.
- Toda revisión y acción de la IA queda registrada con su resultado y la decisión humana.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import false as sa_false
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- personas y áreas

class Area(Base):
    __tablename__ = "areas"
    id: Mapped[int] = mapped_column(primary_key=True)
    clave: Mapped[str] = mapped_column(String(40), unique=True)
    nombre: Mapped[str] = mapped_column(String(120))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


ROLES = ("colaborador", "lider", "direccion", "admin")


class Usuario(Base):
    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(160))
    email: Mapped[str] = mapped_column(String(190), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    rol: Mapped[str] = mapped_column(String(20), default="colaborador")
    area_id: Mapped[int | None] = mapped_column(ForeignKey("areas.id"))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    puede_confidencial: Mapped[bool] = mapped_column(Boolean, default=False)
    recibe_correos: Mapped[bool] = mapped_column(Boolean, default=True)
    # aparece en «Indicador de cada persona» del tablero (solo visibilidad; todo lo demás funciona igual)
    en_indicador_personas: Mapped[bool] = mapped_column(Boolean, default=True)
    avisos_triage: Mapped[bool] = mapped_column(Boolean, default=True)  # correo de cada ticket nuevo por clasificar
    # puesto para avisos de la agenda de clientes (Customer Success recibe cada agenda; directores, la escalación en rojo)
    puesto: Mapped[str | None] = mapped_column(String(30))
    avisos_agenda: Mapped[bool | None] = mapped_column(Boolean)  # None = según su puesto (Customer Success sí)
    menus_bloqueados: Mapped[list | None] = mapped_column(JSON)  # claves de menú que Dirección le quitó
    menus_extra: Mapped[list | None] = mapped_column(JSON)  # menús por otorgamiento que Dirección le dio
    jefe_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))  # jefe directo (recibe copia de sus tickets)
    costo_hora: Mapped[float | None] = mapped_column(Numeric(10, 2))  # pesos por hora, para el costo de los tickets
    # puede cerrar o regresar a «En curso» tickets en revisión de otros (además de quien lo levantó); lo da Dirección
    revisa_tickets: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    horas_dia: Mapped[float | None] = mapped_column(Numeric(4, 1))  # horas al día para tickets; vacío = 4
    foto: Mapped[str | None] = mapped_column(String(300))  # ruta en el almacén; sin foto se muestran sus iniciales
    es_ingeniero: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())  # vista semanal y daily
    autoriza_vobo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())  # VoBo de proyectos
    puede_borrar_proyectos: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())  # eliminar proyectos y tareas
    area_ticket: Mapped[str | None] = mapped_column(String(40))  # clave del catálogo «área del usuario» (ticket_opciones)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ultimo_acceso: Mapped[datetime | None] = mapped_column(DateTime)
    baja_en: Mapped[datetime | None] = mapped_column(DateTime)
    baja_motivo: Mapped[str | None] = mapped_column(Text)

    area: Mapped[Area | None] = relationship()
    jefe: Mapped["Usuario | None"] = relationship(remote_side="Usuario.id", foreign_keys=[jefe_id])

    @property
    def es_lider(self) -> bool:
        return self.rol in ("lider", "direccion", "admin")

    @property
    def recibe_agenda(self) -> bool:
        """Recibe la invitación de cada sesión de la agenda de clientes (lo decide él en su perfil)."""
        return self.puesto == "customer_success" if self.avisos_agenda is None else bool(self.avisos_agenda)

    @property
    def es_direccion(self) -> bool:
        return self.rol in ("direccion", "admin")


# ---------------------------------------------------------------- catálogo estratégico versionado

class Mci(Base):
    __tablename__ = "mci"
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    clave: Mapped[str] = mapped_column(String(60), unique=True)
    nombre: Mapped[str] = mapped_column(String(200))
    dueno_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    area: Mapped[Area] = relationship()
    dueno: Mapped[Usuario | None] = relationship()
    versiones: Mapped[list["MciVersion"]] = relationship(back_populates="mci", order_by="MciVersion.version")
    predictivas: Mapped[list["Predictiva"]] = relationship(back_populates="mci")


class MciVersion(Base):
    __tablename__ = "mci_versiones"
    __table_args__ = (UniqueConstraint("mci_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    mci_id: Mapped[int] = mapped_column(ForeignKey("mci.id"))
    version: Mapped[int] = mapped_column(Integer)
    descripcion: Mapped[str] = mapped_column(Text)
    meta: Mapped[float | None] = mapped_column(Numeric(18, 4))
    unidad: Mapped[str] = mapped_column(String(30), default="")
    sentido: Mapped[str] = mapped_column(String(10), default="mayor")
    periodicidad: Mapped[str] = mapped_column(String(20), default="mensual")
    # nivel: la meta se compara directo cada semana (ej. retención 95%).
    # acumulado: se avanza de linea_base a meta para fecha_meta; el ritmo esperado es lineal.
    tipo_meta: Mapped[str] = mapped_column(String(12), default="nivel")
    linea_base: Mapped[float | None] = mapped_column(Numeric(18, 4))
    fecha_meta: Mapped[date | None] = mapped_column(Date)
    # captura | cfdi_recurrente | cfdi_total. Las fuentes CFDI se miden solas como % de crecimiento contra la base.
    fuente: Mapped[str] = mapped_column(String(20), default="captura")
    base_desde: Mapped[str | None] = mapped_column(String(7))  # AAAA-MM; vacío = primeros 3 meses con datos
    base_hasta: Mapped[str | None] = mapped_column(String(7))
    vigente_desde: Mapped[date] = mapped_column(Date)
    vigente_hasta: Mapped[date | None] = mapped_column(Date)
    motivo_cambio: Mapped[str | None] = mapped_column(Text)
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    mci: Mapped[Mci] = relationship(back_populates="versiones")


class Predictiva(Base):
    __tablename__ = "predictivas"
    id: Mapped[int] = mapped_column(primary_key=True)
    mci_id: Mapped[int] = mapped_column(ForeignKey("mci.id"))
    clave: Mapped[str] = mapped_column(String(60), unique=True)
    nombre: Mapped[str] = mapped_column(String(200))
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    requiere_evidencia: Mapped[bool] = mapped_column(Boolean, default=False)

    mci: Mapped[Mci] = relationship(back_populates="predictivas")
    versiones: Mapped[list["PredictivaVersion"]] = relationship(
        back_populates="predictiva", order_by="PredictivaVersion.version"
    )


class PredictivaVersion(Base):
    __tablename__ = "predictiva_versiones"
    __table_args__ = (UniqueConstraint("predictiva_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    predictiva_id: Mapped[int] = mapped_column(ForeignKey("predictivas.id"))
    version: Mapped[int] = mapped_column(Integer)
    descripcion: Mapped[str] = mapped_column(Text)
    meta_semanal: Mapped[float | None] = mapped_column(Numeric(18, 4))
    unidad: Mapped[str] = mapped_column(String(30), default="")
    sentido: Mapped[str] = mapped_column(String(10), default="mayor")
    fuente: Mapped[str] = mapped_column(String(20), default="captura")
    vigente_desde: Mapped[date] = mapped_column(Date)
    vigente_hasta: Mapped[date | None] = mapped_column(Date)
    motivo_cambio: Mapped[str | None] = mapped_column(Text)
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    predictiva: Mapped[Predictiva] = relationship(back_populates="versiones")


class Medicion(Base):
    """Valor de una MCI o predictiva en un periodo, ligado a la versión vigente."""
    __tablename__ = "mediciones"
    __table_args__ = (UniqueConstraint("tipo", "version_id", "periodo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(12))  # mci | predictiva
    version_id: Mapped[int] = mapped_column(Integer)
    periodo: Mapped[str] = mapped_column(String(10))  # 2026-10 o 2026-W45
    valor: Mapped[float] = mapped_column(Numeric(18, 4))
    fuente: Mapped[str] = mapped_column(String(20), default="captura")
    nota: Mapped[str | None] = mapped_column(Text)
    capturado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


ESTADOS_ESTRATEGIA = ("propuesta", "activa", "pausada", "descartada", "exitosa")


class Estrategia(Base):
    """Palanca o iniciativa acordada. Su ciclo de vida queda en EstrategiaEvento."""
    __tablename__ = "estrategias"
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    mci_id: Mapped[int | None] = mapped_column(ForeignKey("mci.id"))
    nombre: Mapped[str] = mapped_column(String(200))
    descripcion: Mapped[str] = mapped_column(Text, default="")
    hipotesis: Mapped[str] = mapped_column(Text, default="")
    responsable_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    estado: Mapped[str] = mapped_column(String(20), default="propuesta")
    inicio: Mapped[date | None] = mapped_column(Date)
    fin: Mapped[date | None] = mapped_column(Date)
    seguimiento: Mapped[str] = mapped_column(String(20), default="semanal")
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    area: Mapped[Area] = relationship()
    mci: Mapped[Mci | None] = relationship()
    responsable: Mapped[Usuario | None] = relationship(foreign_keys=[responsable_id])
    eventos: Mapped[list["EstrategiaEvento"]] = relationship(
        back_populates="estrategia", order_by="EstrategiaEvento.creado"
    )


class EstrategiaEvento(Base):
    __tablename__ = "estrategia_eventos"
    id: Mapped[int] = mapped_column(primary_key=True)
    estrategia_id: Mapped[int] = mapped_column(ForeignKey("estrategias.id"))
    tipo: Mapped[str] = mapped_column(String(30))  # creada | cambio_estado | ajuste | evaluacion_ia | nota
    estado_anterior: Mapped[str | None] = mapped_column(String(20))
    estado_nuevo: Mapped[str | None] = mapped_column(String(20))
    motivo: Mapped[str] = mapped_column(Text, default="")
    evidencia: Mapped[str | None] = mapped_column(Text)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    estrategia: Mapped[Estrategia] = relationship(back_populates="eventos")
    usuario: Mapped[Usuario | None] = relationship()


# ---------------------------------------------------------------- captura

ESTADOS_COMPROMISO = ("abierto", "cumplido", "no_cumplido", "cancelado")


class Compromiso(Base):
    __tablename__ = "compromisos"
    id: Mapped[int] = mapped_column(primary_key=True)
    semana: Mapped[str] = mapped_column(String(8), index=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    responsable_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    autor_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    predictiva_id: Mapped[int | None] = mapped_column(ForeignKey("predictivas.id"))
    predictiva_version_id: Mapped[int | None] = mapped_column(ForeignKey("predictiva_versiones.id"))
    estrategia_id: Mapped[int | None] = mapped_column(ForeignKey("estrategias.id"))
    recomendacion_id: Mapped[int | None] = mapped_column(ForeignKey("recomendaciones_ia.id"))
    texto: Mapped[str] = mapped_column(Text)
    fecha_limite: Mapped[date] = mapped_column(Date)
    estado: Mapped[str] = mapped_column(String(20), default="abierto", index=True)
    avance: Mapped[int] = mapped_column(Integer, default=0)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    cerrado: Mapped[datetime | None] = mapped_column(DateTime)
    archivado: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false(), index=True)
    archivado_en: Mapped[datetime | None] = mapped_column(DateTime)
    # verificación de GuardIA al cerrar: verificando | concluido | dudoso | no_corresponde | sin_verificar
    cierre_veredicto: Mapped[str | None] = mapped_column(String(20))
    cierre_detalle: Mapped[dict | None] = mapped_column(JSON)

    area: Mapped[Area] = relationship()
    responsable: Mapped[Usuario] = relationship(foreign_keys=[responsable_id])
    autor: Mapped[Usuario] = relationship(foreign_keys=[autor_id])
    predictiva: Mapped[Predictiva | None] = relationship()
    predictiva_version: Mapped[PredictivaVersion | None] = relationship()
    estrategia: Mapped[Estrategia | None] = relationship()
    notas: Mapped[list["CompromisoNota"]] = relationship(order_by="CompromisoNota.creado")
    # solo las vigentes; las retiradas viven en evidencias_retiradas (historial)
    evidencias: Mapped[list["EvidenciaArchivo"]] = relationship(
        primaryjoin="and_(Compromiso.id == EvidenciaArchivo.compromiso_id, EvidenciaArchivo.retirada.is_(False))",
        order_by="EvidenciaArchivo.creado")
    evidencias_retiradas: Mapped[list["EvidenciaArchivo"]] = relationship(
        primaryjoin="and_(Compromiso.id == EvidenciaArchivo.compromiso_id, EvidenciaArchivo.retirada.is_(True))",
        order_by="EvidenciaArchivo.retirada_en", viewonly=True)
    subtareas: Mapped[list["CompromisoSubtarea"]] = relationship(order_by="CompromisoSubtarea.orden, CompromisoSubtarea.id")
    remediaciones: Mapped[list["Remediacion"]] = relationship(
        back_populates="compromiso", order_by="Remediacion.creado"
    )

    @property
    def remediacion(self) -> "Remediacion | None":
        return self.remediaciones[-1] if self.remediaciones else None


class Edicion(Base):
    """Historial de cambios de compromisos e ideas: qué cambió, quién y cuándo."""
    __tablename__ = "ediciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    entidad: Mapped[str] = mapped_column(String(20), index=True)  # compromiso | idea
    entidad_id: Mapped[int] = mapped_column(Integer, index=True)
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    antes: Mapped[dict] = mapped_column(JSON)
    despues: Mapped[dict] = mapped_column(JSON)
    motivo: Mapped[str] = mapped_column(Text, default="")
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    usuario: Mapped[Usuario] = relationship()


class EvidenciaArchivo(Base):
    """Archivo de evidencia de un compromiso. El contenido vive en el almacén (S3 o disco), no en la base."""
    __tablename__ = "evidencias_archivo"
    id: Mapped[int] = mapped_column(primary_key=True)
    compromiso_id: Mapped[int] = mapped_column(ForeignKey("compromisos.id"), index=True)
    nombre: Mapped[str] = mapped_column(String(255))
    ruta: Mapped[str] = mapped_column(String(300))
    tipo: Mapped[str] = mapped_column(String(120), default="")
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    subido_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # retirar no borra: el archivo se conserva en el historial y deja de contar para el cierre y el diagnóstico
    retirada: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false(), index=True)
    retirada_en: Mapped[datetime | None] = mapped_column(DateTime)
    retirada_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    retirada_motivo: Mapped[str | None] = mapped_column(Text)

    autor: Mapped[Usuario] = relationship(foreign_keys=[subido_por])
    retiro: Mapped[Usuario | None] = relationship(foreign_keys=[retirada_por])


class SolicitudEliminacion(Base):
    """Petición de enviar un compromiso (y su remediación y seguimiento) al archivo. Solo un admin la autoriza."""
    __tablename__ = "solicitudes_eliminacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    compromiso_id: Mapped[int] = mapped_column(ForeignKey("compromisos.id"), index=True)
    motivo: Mapped[str] = mapped_column(Text)
    solicitado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    estado: Mapped[str] = mapped_column(String(12), default="pendiente", index=True)  # pendiente | aprobada | rechazada
    resuelto_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    resuelto_en: Mapped[datetime | None] = mapped_column(DateTime)
    comentario: Mapped[str | None] = mapped_column(Text)

    compromiso: Mapped["Compromiso"] = relationship()
    solicitante: Mapped[Usuario] = relationship(foreign_keys=[solicitado_por])
    resolutor: Mapped[Usuario | None] = relationship(foreign_keys=[resuelto_por])


class CompromisoSubtarea(Base):
    """Pasos de un compromiso (vista de tablero): se marcan hechos; no cambian solos el avance ni el estado."""
    __tablename__ = "compromiso_subtareas"
    id: Mapped[int] = mapped_column(primary_key=True)
    compromiso_id: Mapped[int] = mapped_column(ForeignKey("compromisos.id"), index=True)
    texto: Mapped[str] = mapped_column(String(500))
    responsable_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    fecha: Mapped[date | None] = mapped_column(Date)
    hecha: Mapped[bool] = mapped_column(Boolean, default=False)
    hecha_en: Mapped[datetime | None] = mapped_column(DateTime)
    orden: Mapped[int] = mapped_column(Integer, default=0)
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    responsable: Mapped[Usuario | None] = relationship(foreign_keys=[responsable_id])


class CompromisoNota(Base):
    __tablename__ = "compromiso_notas"
    id: Mapped[int] = mapped_column(primary_key=True)
    compromiso_id: Mapped[int] = mapped_column(ForeignKey("compromisos.id"))
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    avance: Mapped[int] = mapped_column(Integer)
    texto: Mapped[str] = mapped_column(Text, default="")
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    usuario: Mapped[Usuario] = relationship()


CATEGORIAS_CAUSA = (
    "dependencia_interna",
    "dependencia_cliente",
    "capacidad",
    "prioridad_cambiada",
    "compromiso_mal_definido",
    "ejecucion",
    "externa",
    "otra",
)


class Remediacion(Base):
    __tablename__ = "remediaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    compromiso_id: Mapped[int] = mapped_column(ForeignKey("compromisos.id"))
    causa: Mapped[str] = mapped_column(Text)
    causa_categoria: Mapped[str] = mapped_column(String(40), default="otra")
    accion: Mapped[str] = mapped_column(Text)
    nueva_fecha: Mapped[date] = mapped_column(Date)
    estado: Mapped[str] = mapped_column(String(20), default="abierta")  # abierta | cumplida | no_cumplida | cancelada
    resultado: Mapped[str | None] = mapped_column(Text)
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    cerrada: Mapped[datetime | None] = mapped_column(DateTime)

    compromiso: Mapped[Compromiso] = relationship(back_populates="remediaciones")


ESTADOS_IDEA = ("propuesta", "validada", "en_curso", "implementada", "descartada")


class Idea(Base):
    __tablename__ = "ideas"
    id: Mapped[int] = mapped_column(primary_key=True)
    autor_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    titulo: Mapped[str] = mapped_column(String(200))
    problema: Mapped[str] = mapped_column(Text)
    beneficio: Mapped[str] = mapped_column(Text, default="")
    origen: Mapped[str] = mapped_column(String(40))
    estado: Mapped[str] = mapped_column(String(20), default="propuesta")
    avance: Mapped[int] = mapped_column(Integer, default=0)
    impacto: Mapped[int | None] = mapped_column(Integer)
    esfuerzo: Mapped[int | None] = mapped_column(Integer)
    cuadrante: Mapped[str | None] = mapped_column(String(30))
    fortaleza: Mapped[str | None] = mapped_column(String(10))
    duplicado_de: Mapped[int | None] = mapped_column(ForeignKey("ideas.id"))
    sesion_id: Mapped[int | None] = mapped_column(ForeignKey("sesiones_cliente.id"))  # si nació de la voz del cliente
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    autor: Mapped[Usuario] = relationship()
    area: Mapped[Area] = relationship()


# ---------------------------------------------------------------- IA

class RevisionIA(Base):
    __tablename__ = "revisiones_ia"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(30), index=True)
    entidad_id: Mapped[int | None] = mapped_column(Integer, index=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    veredicto: Mapped[str] = mapped_column(String(30), default="")
    resultado: Mapped[dict] = mapped_column(JSON, default=dict)
    sugerencia: Mapped[str | None] = mapped_column(Text)
    aceptada: Mapped[bool | None] = mapped_column(Boolean)
    motivo_rechazo: Mapped[str | None] = mapped_column(Text)
    modelo: Mapped[str] = mapped_column(String(60), default="")
    prompt_version: Mapped[str] = mapped_column(String(20), default="")
    tokens_entrada: Mapped[int] = mapped_column(Integer, default=0)
    tokens_salida: Mapped[int] = mapped_column(Integer, default=0)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---------------------------------------------------------------- excepciones y parámetros

class Excepcion(Base):
    """Excepción al cumplimiento. Una vez aprobada, el cálculo la respeta;
    el registro original no se modifica."""
    __tablename__ = "excepciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo_entidad: Mapped[str] = mapped_column(String(20))  # compromiso | predictiva | mci | persona
    entidad_id: Mapped[int] = mapped_column(Integer, index=True)
    periodo_desde: Mapped[date] = mapped_column(Date)
    periodo_hasta: Mapped[date] = mapped_column(Date)
    categoria: Mapped[str] = mapped_column(String(40))
    efecto: Mapped[str] = mapped_column(String(20), default="excluir")  # excluir | meta_ajustada
    meta_ajustada: Mapped[float | None] = mapped_column(Numeric(18, 4))
    justificacion: Mapped[str] = mapped_column(Text)
    solicitada_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    estado: Mapped[str] = mapped_column(String(20), default="solicitada")  # solicitada | aprobada | rechazada
    resuelta_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    resuelta_en: Mapped[datetime | None] = mapped_column(DateTime)
    comentario_resolucion: Mapped[str | None] = mapped_column(Text)
    visible_socio: Mapped[bool] = mapped_column(Boolean, default=True)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    solicitante: Mapped[Usuario] = relationship(foreign_keys=[solicitada_por])
    resolvio: Mapped[Usuario | None] = relationship(foreign_keys=[resuelta_por])


class Parametro(Base):
    __tablename__ = "parametros"
    clave: Mapped[str] = mapped_column(String(60), primary_key=True)
    valor: Mapped[dict] = mapped_column(JSON)
    descripcion: Mapped[str] = mapped_column(Text, default="")
    categoria: Mapped[str] = mapped_column(String(40), default="general")
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))


class ParametroHistorial(Base):
    __tablename__ = "parametros_historial"
    id: Mapped[int] = mapped_column(primary_key=True)
    clave: Mapped[str] = mapped_column(String(60), index=True)
    valor_anterior: Mapped[dict | None] = mapped_column(JSON)
    valor_nuevo: Mapped[dict] = mapped_column(JSON)
    motivo: Mapped[str] = mapped_column(Text, default="")
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---------------------------------------------------------------- agente: acciones e informes

class AccionAgente(Base):
    __tablename__ = "acciones_agente"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(20))  # correo | recordatorio | informe
    origen: Mapped[str] = mapped_column(String(30))  # agente | plan_remediacion | estrategia | usuario
    titulo: Mapped[str] = mapped_column(String(200))
    destinatarios: Mapped[list] = mapped_column(JSON, default=list)  # ids de usuario
    asunto: Mapped[str] = mapped_column(String(200), default="")
    cuerpo: Mapped[str] = mapped_column(Text, default="")
    instrucciones: Mapped[str | None] = mapped_column(Text)
    entidad_tipo: Mapped[str | None] = mapped_column(String(30))
    entidad_id: Mapped[int | None] = mapped_column(Integer)
    programada_para: Mapped[datetime | None] = mapped_column(DateTime)
    estado: Mapped[str] = mapped_column(String(20), default="propuesta", index=True)
    requiere_aprobacion: Mapped[bool] = mapped_column(Boolean, default=True)
    aprobada_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    aprobada_en: Mapped[datetime | None] = mapped_column(DateTime)
    ejecutada_en: Mapped[datetime | None] = mapped_column(DateTime)
    error: Mapped[str | None] = mapped_column(Text)
    informe_id: Mapped[int | None] = mapped_column(ForeignKey("informes.id"))
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Informe(Base):
    __tablename__ = "informes"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(30), index=True)  # pm_diario | remediacion | estrategia | semanal | socio
    titulo: Mapped[str] = mapped_column(String(200))
    periodo: Mapped[str] = mapped_column(String(20), default="")
    contenido: Mapped[str] = mapped_column(Text, default="")
    datos: Mapped[dict] = mapped_column(JSON, default=dict)
    origen: Mapped[str] = mapped_column(String(20), default="agente")
    generado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# ---------------------------------------------------------------- ventas desde CFDI

class VentaMensual(Base):
    __tablename__ = "ventas_mensuales"
    periodo: Mapped[str] = mapped_column(String(7), primary_key=True)
    total_mxn: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    facturas: Mapped[int] = mapped_column(Integer, default=0)
    clientes: Mapped[int] = mapped_column(Integer, default=0)
    clientes_nuevos: Mapped[int] = mapped_column(Integer, default=0)
    total_nuevos_mxn: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    sincronizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ClienteEstatus(Base):
    """Estatus del cliente en Panel AYF (saas_estatus_cliente): recurrente y baja."""
    __tablename__ = "clientes_estatus"
    rfc: Mapped[str] = mapped_column(String(13), primary_key=True)
    recurrente: Mapped[bool] = mapped_column(Boolean, default=False)
    baja: Mapped[bool] = mapped_column(Boolean, default=False)
    fecha_baja: Mapped[date | None] = mapped_column(Date)
    sincronizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class VentaClienteMes(Base):
    """Confidencial: solo usuarios con puede_confidencial."""
    __tablename__ = "ventas_cliente_mes"
    __table_args__ = (UniqueConstraint("periodo", "rfc"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    periodo: Mapped[str] = mapped_column(String(7), index=True)
    rfc: Mapped[str] = mapped_column(String(13))
    nombre: Mapped[str] = mapped_column(String(255), default="")
    total_mxn: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    facturas: Mapped[int] = mapped_column(Integer, default=0)


# ---------------------------------------------------------------- vista para el socio y auditoría

class PublicacionSocio(Base):
    """Corte consolidado que Dirección publica para el socio. Se arma a partir de los
    mismos datos; las metas ajustadas y excepciones aprobadas se muestran como tales."""
    __tablename__ = "publicaciones_socio"
    id: Mapped[int] = mapped_column(primary_key=True)
    periodo: Mapped[str] = mapped_column(String(7))
    titulo: Mapped[str] = mapped_column(String(200))
    contenido: Mapped[dict] = mapped_column(JSON, default=dict)
    narrativa: Mapped[str] = mapped_column(Text, default="")
    estado: Mapped[str] = mapped_column(String(20), default="borrador")
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    publicada_en: Mapped[datetime | None] = mapped_column(DateTime)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Auditoria(Base):
    __tablename__ = "auditoria"
    id: Mapped[int] = mapped_column(primary_key=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    actor: Mapped[str] = mapped_column(String(20), default="usuario")  # usuario | agente | sistema
    accion: Mapped[str] = mapped_column(String(60))
    entidad: Mapped[str] = mapped_column(String(40))
    entidad_id: Mapped[int | None] = mapped_column(Integer)
    detalle: Mapped[dict] = mapped_column(JSON, default=dict)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


# ---------------------------------------------------------------- diagnóstico semanal por área

class PromptArea(Base):
    """Especialización de la IA por área. Versionado: cada diagnóstico guarda con qué versión se hizo."""
    __tablename__ = "prompts_area"
    __table_args__ = (UniqueConstraint("area_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    version: Mapped[int] = mapped_column(Integer)
    especialidad: Mapped[str] = mapped_column(String(300))
    instrucciones: Mapped[str] = mapped_column(Text)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    motivo: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    area: Mapped[Area] = relationship()


class DiagnosticoSemanal(Base):
    """Foto semanal del diagnóstico de la IA por área: lo que vio, lo que concluyó y lo que recomendó."""
    __tablename__ = "diagnosticos_semanales"
    id: Mapped[int] = mapped_column(primary_key=True)
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"), index=True)
    semana: Mapped[str] = mapped_column(String(8), index=True)
    veredicto: Mapped[str] = mapped_column(String(20), default="")
    resultado: Mapped[dict] = mapped_column(JSON, default=dict)
    investigacion: Mapped[dict | None] = mapped_column(JSON)
    contexto: Mapped[str] = mapped_column(Text, default="")
    prompt_area_id: Mapped[int | None] = mapped_column(ForeignKey("prompts_area.id"))
    modelo: Mapped[str] = mapped_column(String(60), default="")
    prompt_version: Mapped[str] = mapped_column(String(20), default="")
    generado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    area: Mapped[Area] = relationship()
    prompt_area: Mapped[PromptArea | None] = relationship()
    recomendaciones: Mapped[list["RecomendacionIA"]] = relationship(
        back_populates="diagnostico", order_by="RecomendacionIA.orden")


class RecomendacionIA(Base):
    __tablename__ = "recomendaciones_ia"
    id: Mapped[int] = mapped_column(primary_key=True)
    diagnostico_id: Mapped[int] = mapped_column(ForeignKey("diagnosticos_semanales.id"))
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"), index=True)
    semana: Mapped[str] = mapped_column(String(8))
    orden: Mapped[int] = mapped_column(Integer, default=1)
    texto: Mapped[str] = mapped_column(Text)
    tecnica: Mapped[str] = mapped_column(String(200), default="")
    impacto: Mapped[str] = mapped_column(String(10), default="medio")
    estado: Mapped[str] = mapped_column(String(20), default="propuesta")  # propuesta | convertida | descartada
    ejecucion: Mapped[str | None] = mapped_column(String(20))  # la IA la evalúa la semana siguiente: si | parcial | no
    efecto: Mapped[str | None] = mapped_column(Text)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    diagnostico: Mapped[DiagnosticoSemanal] = relationship(back_populates="recomendaciones")


# ---------------------------------------------------------------- voz del cliente

CUADRANTES = {
    "producto": "Producto e innovación",
    "plataforma": "Plataforma",
    "servicio": "Servicio y atención",
    "valor": "Valor comercial",
}
TIPOS_OBJECION = ("precio", "urgencia", "autoridad", "necesidad", "confianza", "competencia", "otra")


class SesionCliente(Base):
    """Sesión con cliente (1:1 de retención u objeciones de ventas). Es evidencia de ejecución y fuente de insights."""
    __tablename__ = "sesiones_cliente"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(20))  # retencion | objeciones | venta_nueva
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    compromiso_id: Mapped[int | None] = mapped_column(ForeignKey("compromisos.id"), index=True)
    cliente_rfc: Mapped[str] = mapped_column(String(13), default="")
    cliente_nombre: Mapped[str] = mapped_column(String(255), default="")
    fecha: Mapped[date] = mapped_column(Date)
    participantes: Mapped[str] = mapped_column(String(300), default="")
    # etiquetas de quién participó: [{"nombre","email","lado":"cliente|onecore","rol","origen":"captura|detectado"}]
    participantes_det: Mapped[list | None] = mapped_column(JSON)
    consentimiento: Mapped[bool] = mapped_column(Boolean, default=False)
    transcripcion: Mapped[str] = mapped_column(Text().with_variant(Text(length=4294967295), "mysql"))
    cifrada: Mapped[bool] = mapped_column(Boolean, default=False)
    transcripcion_ruta: Mapped[str | None] = mapped_column(String(300))  # "s3:<llave>" cuando vive en S3
    palabras: Mapped[int] = mapped_column(Integer, default=0)
    estado: Mapped[str] = mapped_column(String(20), default="cargada")  # cargada | analizando | analizada | error
    resultado: Mapped[dict] = mapped_column(JSON, default=dict)
    riesgo_baja: Mapped[str] = mapped_column(String(10), default="")
    evidencia_verificada: Mapped[bool] = mapped_column(Boolean, default=False)
    citas_descartadas: Mapped[int] = mapped_column(Integer, default=0)
    autor_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    area: Mapped[Area] = relationship()
    autor: Mapped[Usuario] = relationship()
    compromiso: Mapped["Compromiso | None"] = relationship()
    hallazgos: Mapped[list["Hallazgo"]] = relationship(back_populates="sesion")
    objeciones: Mapped[list["Objecion"]] = relationship(back_populates="sesion")


TIPOS_OPORTUNIDAD = {"producto": "Producto", "servicio": "Servicio", "capacitacion": "Capacitación", "proceso": "Proceso interno",
                     "precio": "Precio o empaque"}


class Hallazgo(Base):
    __tablename__ = "hallazgos"
    id: Mapped[int] = mapped_column(primary_key=True)
    sesion_id: Mapped[int] = mapped_column(ForeignKey("sesiones_cliente.id"), index=True)
    cuadrante: Mapped[str] = mapped_column(String(20), index=True)
    tema: Mapped[str] = mapped_column(String(200))
    cita: Mapped[str] = mapped_column(Text)
    sentimiento: Mapped[str] = mapped_column(String(12), default="neutral")  # positivo | neutral | negativo
    severidad: Mapped[str] = mapped_column(String(10), default="media")
    tipo: Mapped[str] = mapped_column(String(20), default="queja")  # queja | necesidad | elogio | riesgo
    normativo: Mapped[bool] = mapped_column(Boolean, default=False)
    # propuesta de valor: la frustración convertida en el trabajo del cliente (JTBD) y en lo que OneCore puede hacer
    trabajo: Mapped[str | None] = mapped_column(Text)            # «Cuando…, quiero…, para…»
    oportunidad: Mapped[str | None] = mapped_column(Text)        # acción concreta para OneCore (empieza con verbo)
    tipo_oportunidad: Mapped[str | None] = mapped_column(String(15))  # producto | servicio | capacitacion | proceso | precio
    idea_id: Mapped[int | None] = mapped_column(ForeignKey("ideas.id"))  # ya se envió a Ideas
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    sesion: Mapped[SesionCliente] = relationship(back_populates="hallazgos")


class Objecion(Base):
    __tablename__ = "objeciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    sesion_id: Mapped[int] = mapped_column(ForeignKey("sesiones_cliente.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(20), index=True)
    cita: Mapped[str] = mapped_column(Text)
    manejo: Mapped[str] = mapped_column(String(20), default="")  # explorada | sin_explorar | no_manejada
    respuesta: Mapped[str] = mapped_column(Text, default="")
    avanzo: Mapped[bool] = mapped_column(Boolean, default=False)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    sesion: Mapped[SesionCliente] = relationship(back_populates="objeciones")


# ---------------------------------------------------------------- círculo de innovación

class CirculoInnovacion(Base):
    __tablename__ = "circulos_innovacion"
    id: Mapped[int] = mapped_column(primary_key=True)
    mes: Mapped[str] = mapped_column(String(7))
    nombre: Mapped[str] = mapped_column(String(200))
    estado: Mapped[str] = mapped_column(String(20), default="preparacion")  # preparacion | votacion | decisiones | cerrado
    puntos_por_persona: Mapped[int] = mapped_column(Integer, default=10)
    max_por_iniciativa: Mapped[int] = mapped_column(Integer, default=3)
    analisis: Mapped[dict] = mapped_column(JSON, default=dict)
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    iniciativas: Mapped[list["Iniciativa"]] = relationship(back_populates="circulo", order_by="Iniciativa.orden")


class Iniciativa(Base):
    __tablename__ = "iniciativas"
    id: Mapped[int] = mapped_column(primary_key=True)
    circulo_id: Mapped[int] = mapped_column(ForeignKey("circulos_innovacion.id"), index=True)
    orden: Mapped[int] = mapped_column(Integer, default=1)
    titulo: Mapped[str] = mapped_column(String(200))
    descripcion: Mapped[str] = mapped_column(Text, default="")
    impacto: Mapped[int] = mapped_column(Integer, default=3)
    esfuerzo: Mapped[int] = mapped_column(Integer, default=3)
    cuadrante: Mapped[str] = mapped_column(String(30), default="")
    mci_id: Mapped[int | None] = mapped_column(ForeignKey("mci.id"))
    fuentes: Mapped[dict] = mapped_column(JSON, default=dict)  # {"ideas":[ids], "hallazgos":[ids], "objeciones":[ids]}
    cita: Mapped[str] = mapped_column(Text, default="")
    decision: Mapped[str] = mapped_column(String(20), default="")  # estrategia | proyecto | banco | descartar
    responsable_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    primera_revision: Mapped[date | None] = mapped_column(Date)
    estrategia_id: Mapped[int | None] = mapped_column(ForeignKey("estrategias.id"))

    circulo: Mapped[CirculoInnovacion] = relationship(back_populates="iniciativas")
    mci: Mapped[Mci | None] = relationship()
    responsable: Mapped[Usuario | None] = relationship()
    votos: Mapped[list["Voto"]] = relationship(back_populates="iniciativa")


class PropuestaValor(Base):
    """Profundización de una iniciativa con el lienzo de propuesta de valor: evidencia de todas las fuentes, perfil
    del cliente (trabajos, frustraciones, alegrías), mapa de valor (productos y servicios, aliviadores, creadores),
    funciones, épicas, historias de usuario y el prompt para prototipar en Claude.
    Corre por etapas: cada etapa se guarda al terminar, así un tiempo agotado o un reinicio solo repite la etapa en
    curso. Cada corrida es una versión; regenerar crea otra y la anterior se conserva."""
    __tablename__ = "propuestas_valor"
    id: Mapped[int] = mapped_column(primary_key=True)
    iniciativa_id: Mapped[int] = mapped_column(ForeignKey("iniciativas.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    estado: Mapped[str] = mapped_column(String(12), default="pendiente")  # pendiente | corriendo | listo | error
    etapa: Mapped[str] = mapped_column(String(20), default="")
    etapas: Mapped[dict] = mapped_column(JSON, default=dict)      # {etapa: {estado, intentos, inicio, fin, error}}
    evidencia: Mapped[list] = mapped_column(JSON, default=list)
    perfil: Mapped[dict] = mapped_column(JSON, default=dict)
    mapa: Mapped[dict] = mapped_column(JSON, default=dict)
    epicas: Mapped[dict] = mapped_column(JSON, default=dict)      # {"funciones": [...], "epicas": [... con "historias"]}
    prompt_prototipo: Mapped[str] = mapped_column(Text().with_variant(Text(length=4294967295), "mysql"), default="")
    error: Mapped[str] = mapped_column(String(500), default="")
    latido: Mapped[datetime | None] = mapped_column(DateTime)     # señal de vida mientras corre
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    iniciativa: Mapped["Iniciativa"] = relationship()
    autor: Mapped[Usuario | None] = relationship()


class Voto(Base):
    __tablename__ = "votos"
    __table_args__ = (UniqueConstraint("iniciativa_id", "usuario_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    iniciativa_id: Mapped[int] = mapped_column(ForeignKey("iniciativas.id"))
    usuario_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    puntos: Mapped[int] = mapped_column(Integer, default=0)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    iniciativa: Mapped[Iniciativa] = relationship(back_populates="votos")
    usuario: Mapped[Usuario] = relationship()


# ---------------------------------------------------------------- clientes: agenda, pendientes y benchmark

PUESTOS = {"director_general": "Director general", "director_comercial": "Director comercial",
           "director_operaciones": "Director de operaciones", "customer_success": "Responsable de Customer Success"}
PUESTOS_ESCALACION = ("director_general", "director_comercial", "director_operaciones")

AGENDA_TIPOS = {"operativa": "Operativa", "resultado": "Resultado mensual"}
AGENDA_ESTADOS = {"programada": "Programada", "reprogramada": "Reprogramada", "analizando": "Analizando transcripción",
                  "realizada": "Ejecutada", "con_huecos": "Ejecutada con huecos", "no_corresponde": "Transcripción no corresponde",
                  "cancelada": "Cancelada"}
PENDIENTE_TIPOS = {"queja": "Queja", "tarea": "Tarea"}
PENDIENTE_ESTADOS = {"propuesta": "Por decidir (minuta)", "pendiente": "Por atender", "en_curso": "En curso",
                     "revision": "En revisión", "delegado": "Delegado a soporte", "resuelto": "Resuelto",
                     "historico": "Histórico · no pasó al kanban", "no_vigente": "No vigente (confirmado por Customer Success)"}
PENDIENTE_KANBAN = ("pendiente", "en_curso", "revision", "delegado", "resuelto")


class AgendaCliente(Base):
    """Sesión planeada con un cliente en el mes: agenda, invitados, asistencia y la transcripción que confirma que se hizo."""
    __tablename__ = "agenda_clientes"
    id: Mapped[int] = mapped_column(primary_key=True)
    mes: Mapped[str] = mapped_column(String(7), index=True)
    tipo: Mapped[str] = mapped_column(String(12))  # operativa | resultado
    area_id: Mapped[int] = mapped_column(ForeignKey("areas.id"))
    responsable_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    cliente_rfc: Mapped[str] = mapped_column(String(13), default="")
    cliente_nombre: Mapped[str] = mapped_column(String(255), default="")
    fecha: Mapped[date] = mapped_column(Date, index=True)
    hora: Mapped[str] = mapped_column(String(5), default="")
    puntos: Mapped[list] = mapped_column(JSON, default=list)          # puntos de la agenda (texto)
    invitados: Mapped[list] = mapped_column(JSON, default=list)       # [{"nombre","email","lado","asistio"}]
    estado: Mapped[str] = mapped_column(String(16), default="programada", index=True)
    serie_id: Mapped[str | None] = mapped_column(String(36), index=True)   # citas recurrentes: misma serie
    recurrencia: Mapped[str | None] = mapped_column(String(10))           # semanal | quincenal | mensual | trimestral
    sesion_id: Mapped[int | None] = mapped_column(ForeignKey("sesiones_cliente.id"))
    ejecucion: Mapped[dict] = mapped_column(JSON, default=dict)      # lectura de GuardIA: puntos cubiertos, asistentes
    historial: Mapped[list] = mapped_column(JSON, default=list)      # reprogramaciones y cancelaciones con motivo
    avisos: Mapped[list] = mapped_column(JSON, default=list)         # correos internos enviados (invitación, recordatorio)
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    area: Mapped[Area] = relationship()
    responsable: Mapped[Usuario] = relationship(foreign_keys=[responsable_id])
    autor: Mapped[Usuario] = relationship(foreign_keys=[creado_por])
    sesion: Mapped["SesionCliente | None"] = relationship()
    pendientes: Mapped[list["PendienteCliente"]] = relationship(back_populates="agenda", order_by="PendienteCliente.id")


class PendienteCliente(Base):
    """Queja o tarea de un cliente que Operaciones debe resolver; se cierra con evidencia que GuardIA verifica."""
    __tablename__ = "pendientes_cliente"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(10), default="tarea")  # queja | tarea
    titulo: Mapped[str] = mapped_column(String(200))
    detalle: Mapped[str] = mapped_column(Text, default="")
    cita: Mapped[str] = mapped_column(Text, default="")
    severidad: Mapped[str] = mapped_column(String(8), default="media")  # alta | media | baja
    cliente_rfc: Mapped[str] = mapped_column(String(13), default="")
    cliente_nombre: Mapped[str] = mapped_column(String(255), default="")
    origen: Mapped[str] = mapped_column(String(10), default="manual")  # sesion | manual
    producto: Mapped[str] = mapped_column(String(80), default="")   # módulo, del catálogo de productos de tickets
    menu: Mapped[str] = mapped_column(String(120), default="")
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"), index=True)  # delegado a soporte
    agenda_id: Mapped[int | None] = mapped_column(ForeignKey("agenda_clientes.id"), index=True)
    sesion_id: Mapped[int | None] = mapped_column(ForeignKey("sesiones_cliente.id"), index=True)
    estado: Mapped[str] = mapped_column(String(12), default="pendiente", index=True)
    asignado_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), index=True)
    fecha_compromiso: Mapped[date | None] = mapped_column(Date)
    resolucion: Mapped[str] = mapped_column(Text, default="")
    resuelto_en: Mapped[datetime | None] = mapped_column(DateTime)
    # decisión del operativo (pasa o no al kanban) y auditoría de Customer Success sobre lo que no pasó
    decision_motivo: Mapped[str | None] = mapped_column(Text)
    decidido_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    decidido_en: Mapped[datetime | None] = mapped_column(DateTime)
    auditoria_motivo: Mapped[str | None] = mapped_column(Text)
    auditado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    auditado_en: Mapped[datetime | None] = mapped_column(DateTime)
    veredicto: Mapped[str | None] = mapped_column(String(20))  # verificando | concluido | dudoso | no_corresponde | sin_verificar
    verificacion: Mapped[dict | None] = mapped_column(JSON)
    historial: Mapped[list] = mapped_column(JSON, default=list)
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    agenda: Mapped[AgendaCliente | None] = relationship(back_populates="pendientes")
    sesion: Mapped["SesionCliente | None"] = relationship()
    ticket: Mapped["Ticket | None"] = relationship()
    asignado: Mapped[Usuario | None] = relationship(foreign_keys=[asignado_id])
    autor: Mapped[Usuario | None] = relationship(foreign_keys=[creado_por])
    decisor: Mapped[Usuario | None] = relationship(foreign_keys=[decidido_por])
    auditor: Mapped[Usuario | None] = relationship(foreign_keys=[auditado_por])
    evidencias: Mapped[list["ArchivoCliente"]] = relationship(
        primaryjoin="and_(foreign(ArchivoCliente.entidad_id) == PendienteCliente.id, ArchivoCliente.entidad == 'pendiente', "
                    "ArchivoCliente.retirada.is_(False))", order_by="ArchivoCliente.creado", viewonly=True)
    evidencias_retiradas: Mapped[list["ArchivoCliente"]] = relationship(
        primaryjoin="and_(foreign(ArchivoCliente.entidad_id) == PendienteCliente.id, ArchivoCliente.entidad == 'pendiente', "
                    "ArchivoCliente.retirada.is_(True))", order_by="ArchivoCliente.retirada_en", viewonly=True)
    # anexos del alta (contexto del pendiente); no son evidencia de resolución ni entran a la verificación
    anexos: Mapped[list["ArchivoCliente"]] = relationship(
        primaryjoin="and_(foreign(ArchivoCliente.entidad_id) == PendienteCliente.id, ArchivoCliente.entidad == 'pend_anexo')",
        order_by="ArchivoCliente.creado", viewonly=True)

    @property
    def folio(self) -> str:
        return f"PC-{self.id:04d}"


class ArchivoCliente(Base):
    """Archivos de la sección Clientes: evidencias de resolución de pendientes y pantallas de sesiones con competidores."""
    __tablename__ = "archivos_cliente"
    id: Mapped[int] = mapped_column(primary_key=True)
    entidad: Mapped[str] = mapped_column(String(12), index=True)  # pendiente | benchmark
    entidad_id: Mapped[int] = mapped_column(Integer, index=True)
    nombre: Mapped[str] = mapped_column(String(255))
    ruta: Mapped[str] = mapped_column(String(300))
    tipo: Mapped[str] = mapped_column(String(120), default="")
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    subido_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    retirada: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())
    retirada_en: Mapped[datetime | None] = mapped_column(DateTime)
    retirada_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    retirada_motivo: Mapped[str | None] = mapped_column(Text)

    autor: Mapped[Usuario] = relationship(foreign_keys=[subido_por])
    retiro: Mapped[Usuario | None] = relationship(foreign_keys=[retirada_por])


class AnalisisServicio(Base):
    """Análisis compilado de recurrencias de servicio (quejas, tareas de minutas, riesgos, temas abiertos) de las
    sesiones con clientes. Cuadrante frecuencia × impacto y plan de acción por tema."""
    __tablename__ = "analisis_servicio"
    id: Mapped[int] = mapped_column(primary_key=True)
    desde: Mapped[date] = mapped_column(Date)
    hasta: Mapped[date] = mapped_column(Date)
    estado: Mapped[str] = mapped_column(String(12), default="analizando")  # analizando | listo | error
    resultado: Mapped[dict] = mapped_column(JSON, default=dict)
    autor_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    autor: Mapped[Usuario] = relationship()


class Competidor(Base):
    __tablename__ = "competidores"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(160), unique=True)
    sitio: Mapped[str] = mapped_column(String(255), default="")
    notas: Mapped[str] = mapped_column(Text, default="")
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    sesiones: Mapped[list["SesionCompetidor"]] = relationship(back_populates="competidor", order_by="SesionCompetidor.fecha")


class SesionCompetidor(Base):
    """Junta con (o sobre) un competidor: la transcripción es la fuente; las pantallas acompañan. GuardIA la analiza con
    lienzo de propuesta de valor, lienzo estratégico (océano azul) y matriz ERIC."""
    __tablename__ = "sesiones_competidor"
    id: Mapped[int] = mapped_column(primary_key=True)
    competidor_id: Mapped[int] = mapped_column(ForeignKey("competidores.id"), index=True)
    fecha: Mapped[date] = mapped_column(Date)
    titulo: Mapped[str] = mapped_column(String(200), default="")
    contexto: Mapped[str] = mapped_column(Text, default="")
    participantes: Mapped[str] = mapped_column(String(300), default="")
    transcripcion: Mapped[str] = mapped_column(Text().with_variant(Text(length=4294967295), "mysql"), default="")
    cifrada: Mapped[bool] = mapped_column(Boolean, default=False)
    transcripcion_ruta: Mapped[str | None] = mapped_column(String(300))
    palabras: Mapped[int] = mapped_column(Integer, default=0)
    estado: Mapped[str] = mapped_column(String(12), default="cargada")  # cargada | analizando | analizada | error
    resultado: Mapped[dict] = mapped_column(JSON, default=dict)
    autor_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    competidor: Mapped[Competidor] = relationship(back_populates="sesiones")
    autor: Mapped[Usuario] = relationship()
    insights: Mapped[list["InsightBenchmark"]] = relationship(back_populates="sesion", order_by="InsightBenchmark.id")
    pantallas: Mapped[list["ArchivoCliente"]] = relationship(
        primaryjoin="and_(foreign(ArchivoCliente.entidad_id) == SesionCompetidor.id, ArchivoCliente.entidad == 'benchmark', "
                    "ArchivoCliente.retirada.is_(False))", order_by="ArchivoCliente.creado", viewonly=True)


INSIGHT_TIPOS = {"nuestro": "Diferenciador nuestro", "suyo": "Diferenciador del competidor",
                 "oportunidad": "Oportunidad de servicio", "eliminar": "Eliminar", "reducir": "Reducir",
                 "incrementar": "Incrementar", "crear": "Crear"}


class ModuloOneCore(Base):
    """Lo que SÍ hace OneCore, módulo por módulo, con detalle: es la base contra la que GuardIA compara a los
    competidores (benchmark), evalúa el encaje con clientes y diseña propuestas de valor. Cada cambio guarda la
    versión anterior en «historial»."""
    __tablename__ = "modulos_onecore"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(80), unique=True)
    resumen: Mapped[str] = mapped_column(String(300), default="")
    para_quien: Mapped[str] = mapped_column(Text, default="")
    proceso: Mapped[str] = mapped_column(Text, default="")          # cómo funciona, paso a paso
    funciones: Mapped[str] = mapped_column(Text, default="")        # una por renglón
    integraciones: Mapped[str] = mapped_column(Text, default="")
    diferenciadores: Mapped[str] = mapped_column(Text, default="")
    no_hace: Mapped[str] = mapped_column(Text, default="")          # límites conocidos: evita que la IA nos sobrecalifique
    en_desarrollo: Mapped[str] = mapped_column(Text, default="")
    # kardex: lo que se confirmó en cada benchmark que OneCore sí hace (o hace en parte), con cómo lo hace y su fuente
    confirmaciones: Mapped[list] = mapped_column(JSON, default=list)
    orden: Mapped[int] = mapped_column(Integer, default=0)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    historial: Mapped[list] = mapped_column(JSON, default=list)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))

    autor: Mapped[Usuario | None] = relationship()


class AnalisisFactor(Base):
    """Explicación de GuardIA de un factor del lienzo estratégico: qué hace mejor cada competidor y qué puede hacer
    OneCore para competir. Cada generación es un registro nuevo (se muestra el último); «firma» detecta si cambiaron
    los datos que la sostienen."""
    __tablename__ = "analisis_factor"
    id: Mapped[int] = mapped_column(primary_key=True)
    clave: Mapped[str] = mapped_column(String(160), index=True)
    factor: Mapped[str] = mapped_column(String(160))
    firma: Mapped[str] = mapped_column(String(64), default="")
    resultado: Mapped[dict] = mapped_column(JSON, default=dict)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))


class InsightBenchmark(Base):
    """Conclusión de una sesión con competidor, con cita textual. Las oportunidades y la matriz ERIC alimentan el Círculo."""
    __tablename__ = "insights_benchmark"
    id: Mapped[int] = mapped_column(primary_key=True)
    sesion_id: Mapped[int] = mapped_column(ForeignKey("sesiones_competidor.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(12), index=True)
    titulo: Mapped[str] = mapped_column(String(200))
    detalle: Mapped[str] = mapped_column(Text, default="")
    cita: Mapped[str] = mapped_column(Text, default="")
    impacto: Mapped[str] = mapped_column(String(8), default="media")
    idea_id: Mapped[int | None] = mapped_column(ForeignKey("ideas.id"))  # ya se envió a Ideas a evaluar
    onecore: Mapped[str] = mapped_column(String(8), default="")        # si | parcial: alguien confirmó que OneCore lo hace
    onecore_modulo_id: Mapped[int | None] = mapped_column(ForeignKey("modulos_onecore.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    sesion: Mapped[SesionCompetidor] = relationship(back_populates="insights")
    onecore_modulo: Mapped["ModuloOneCore | None"] = relationship()


# ---------------------------------------------------------------- compromisos archivados
# Un compromiso archivado (eliminación autorizada por un admin) desaparece de todas las consultas: listas,
# indicadores, reportes y la IA. Solo se ve cuando la consulta lo pide con execution_options(include_archivados=True).
from sqlalchemy import event as _event  # noqa: E402
from sqlalchemy.orm import Session as _Session, with_loader_criteria as _wlc  # noqa: E402


@_event.listens_for(_Session, "do_orm_execute")
def _ocultar_archivados(st):
    if st.is_select and not st.is_column_load and not st.is_relationship_load \
            and not st.execution_options.get("include_archivados", False):
        st.statement = st.statement.options(_wlc(Compromiso, lambda c: c.archivado.is_(False), include_aliases=True))


# ---------------------------------------------------------------- GuardIA Ticket

TICKET_TIPOS = {"error": "Error", "duda": "Duda", "mejora": "Mejora", "configuracion": "Configuración"}
TICKET_IMPACTOS = {"bloquea": "Bloquea la operación", "afecta": "Afecta pero hay forma de seguir", "menor": "Molestia menor"}
TICKET_ESTADOS = {"nuevo": "Por triage", "pendiente": "Pendiente", "planeado": "Planeado", "en_curso": "En curso",
                  "revision": "En revisión", "vobo": "V°B° cliente", "info": "Esperando información", "cerrado": "Cerrado"}
TICKET_CIERRES = {"corregido": "Corregido en código", "configuracion": "Ajuste de configuración o datos",
                  "capacitacion": "Uso / capacitación", "no_reproducible": "No se pudo reproducir",
                  "duplicado": "Duplicado", "backlog": "Pasa a backlog de mejoras",
                  "aclaracion": "Aclaración (no era falla)", "cancelado": "Cancelado"}
# cierres sin causa raíz: solo motivo; no alimentan la base de conocimiento de GuardIA
TICKET_CIERRES_SIN_CAUSA = ("aclaracion", "cancelado", "proyecto")
TICKET_CIERRE_PROYECTO = ("proyecto", "Pasó a proyecto")  # cierre automático: el trabajo sigue en GuardIA Projects


class TicketOpcion(Base):
    """Opciones de los combos «Tipo» e «Impacto» del ticket. Nunca se borran: al quitarlas se desactivan y los
    tickets que ya las usan las siguen mostrando con su nombre."""
    __tablename__ = "ticket_opciones"
    __table_args__ = (UniqueConstraint("catalogo", "clave"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    catalogo: Mapped[str] = mapped_column(String(12))  # tipo | impacto | area (área del usuario)
    clave: Mapped[str] = mapped_column(String(40))     # no cambia aunque se renombre la etiqueta
    etiqueta: Mapped[str] = mapped_column(String(120))
    orden: Mapped[int] = mapped_column(Integer, default=0)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    prioridad: Mapped[str | None] = mapped_column(String(2))  # impacto: prioridad que sugiere (P1..P4)
    menor: Mapped[bool] = mapped_column(Boolean, default=False)  # tipo: dudas y mejoras bajan la prioridad
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TicketCatalogo(Base):
    """Producto › menú › pantalla. Sirve para que el usuario ubique el problema y la IA lo clasifique."""
    __tablename__ = "ticket_catalogo"
    __table_args__ = (UniqueConstraint("producto", "menu", "pantalla"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    producto: Mapped[str] = mapped_column(String(80))
    menu: Mapped[str] = mapped_column(String(120), default="")
    pantalla: Mapped[str] = mapped_column(String(160), default="")
    activo: Mapped[bool] = mapped_column(Boolean, default=True)


class TicketPrompt(Base):
    """Instrucciones de GuardIA para revisar un ticket al levantarlo. Versionado: cada ticket guarda con cuál se revisó."""
    __tablename__ = "ticket_prompts"
    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    instrucciones: Mapped[str] = mapped_column(Text)
    reglas: Mapped[list] = mapped_column(JSON, default=list)       # reglas aprendidas de desarrollo
    requeridos: Mapped[dict] = mapped_column(JSON, default=dict)   # {tipo: [campo, ...]}
    motivo: Mapped[str] = mapped_column(Text, default="")
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    autor: Mapped[Usuario | None] = relationship()


class Ticket(Base):
    __tablename__ = "tickets"
    id: Mapped[int] = mapped_column(primary_key=True)
    titulo: Mapped[str] = mapped_column(String(200))
    descripcion: Mapped[str] = mapped_column(Text)
    tipo: Mapped[str] = mapped_column(String(20), default="error")
    impacto: Mapped[str] = mapped_column(String(20), default="afecta")
    producto: Mapped[str] = mapped_column(String(80), default="")
    menu: Mapped[str] = mapped_column(String(120), default="")
    pantalla: Mapped[str] = mapped_column(String(160), default="")
    cliente: Mapped[str] = mapped_column(String(200), default="")
    referencia: Mapped[str] = mapped_column(String(300), default="")  # pedimento, folio o archivo de ejemplo
    pasos: Mapped[str] = mapped_column(Text, default="")
    esperado: Mapped[str] = mapped_column(Text, default="")
    obtenido: Mapped[str] = mapped_column(Text, default="")
    estado: Mapped[str] = mapped_column(String(20), default="nuevo", index=True)
    estado_previo: Mapped[str | None] = mapped_column(String(20))
    prioridad: Mapped[str | None] = mapped_column(String(2))  # P1..P4, la pone triage
    asignado_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), index=True)
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    # cómo llegó: completo (GuardIA no pidió nada) | incompleto (se levantó sin un dato) | sin_ia (GuardIA no respondió)
    validacion: Mapped[str] = mapped_column(String(20), default="completo")
    faltantes: Mapped[list] = mapped_column(JSON, default=list)
    captura: Mapped[dict] = mapped_column(JSON, default=dict)     # conversación con GuardIA al levantarlo
    prompt_version: Mapped[int | None] = mapped_column(Integer)
    ia_triage: Mapped[dict] = mapped_column(JSON, default=dict)   # sugerencia de prioridad, responsable y similares
    sla_vence: Mapped[datetime | None] = mapped_column(DateTime)
    paquete_cursor: Mapped[str | None] = mapped_column(Text)
    resolucion: Mapped[dict] = mapped_column(JSON, default=dict)  # causa, solución, tipo de cierre, módulos tocados
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    triage_en: Mapped[datetime | None] = mapped_column(DateTime)
    cerrado_en: Mapped[datetime | None] = mapped_column(DateTime)
    cc: Mapped[list] = mapped_column(JSON, default=list)  # correos extra que reciben copia de los avisos
    # planeación y costo: horas y fecha de entrega al planearlo; horas reales y tarifa del ingeniero al cerrarlo
    horas_estimadas: Mapped[float | None] = mapped_column(Numeric(8, 2))
    fecha_entrega: Mapped[date | None] = mapped_column(Date)
    planeado_en: Mapped[datetime | None] = mapped_column(DateTime)
    horas_reales: Mapped[float | None] = mapped_column(Numeric(8, 2))
    costo_hora: Mapped[float | None] = mapped_column(Numeric(10, 2))
    pago_id: Mapped[int | None] = mapped_column(ForeignKey("ticket_pagos.id"), index=True)
    horas_originales: Mapped[float | None] = mapped_column(Numeric(8, 2))  # primera estimación (no cambia)
    orden_cola: Mapped[int | None] = mapped_column(Integer)  # orden manual en la cola del ingeniero (pantalla de cargas)
    inicio_plan: Mapped[date | None] = mapped_column(Date)    # «no antes de»: día mínimo en que empieza
    area: Mapped[str | None] = mapped_column(String(40))  # área de quien lo levantó, fija al levantarlo
    # proyecto: «vinculado» (trabajo que acompaña al proyecto) u «origen» (el ticket que se convirtió en proyecto)
    proyecto_id: Mapped[int | None] = mapped_column(ForeignKey("proyectos.id"), index=True)
    proyecto_rel: Mapped[str | None] = mapped_column(String(10))
    trabajo_migrado: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_false())  # sale del WIP

    autor: Mapped[Usuario] = relationship(foreign_keys=[creado_por])
    proyecto: Mapped["Proyecto | None"] = relationship(foreign_keys=[proyecto_id])
    asignado: Mapped[Usuario | None] = relationship(foreign_keys=[asignado_id])
    anexos: Mapped[list["TicketAnexo"]] = relationship(back_populates="ticket", order_by="TicketAnexo.id")
    comentarios: Mapped[list["TicketComentario"]] = relationship(back_populates="ticket", order_by="TicketComentario.id")

    pago: Mapped["TicketPago | None"] = relationship(back_populates="tickets")
    estimaciones: Mapped[list["TicketEstimacion"]] = relationship(back_populates="ticket",
                                                                  order_by="TicketEstimacion.version")

    @property
    def folio(self) -> str:
        return f"ONE-{self.id}"

    @property
    def horas_modificadas(self) -> bool:
        """Las horas planeadas ya no son las de la estimación original."""
        return (self.horas_originales is not None and self.horas_estimadas is not None
                and round(float(self.horas_estimadas), 2) != round(float(self.horas_originales), 2))

    @property
    def desviacion_plan(self) -> float | None:
        """Horas estimadas vigentes − originales (cuánto se movió la estimación)."""
        if self.horas_originales is None or self.horas_estimadas is None:
            return None
        return round(float(self.horas_estimadas) - float(self.horas_originales), 2)

    @property
    def desviacion_real(self) -> float | None:
        """Horas reales − originales (contra la primera estimación)."""
        if self.horas_originales is None or self.horas_reales is None:
            return None
        return round(float(self.horas_reales) - float(self.horas_originales), 2)

    @property
    def desviacion_pct(self) -> float | None:
        base = float(self.horas_originales or 0)
        d = self.desviacion_real if self.horas_reales is not None else self.desviacion_plan
        return None if d is None or not base else round(100 * d / base, 1)

    @property
    def costo(self) -> float | None:
        """Costo del trabajo cerrado (horas reales × tarifa del ingeniero al cerrar)."""
        if self.horas_reales is None or self.costo_hora is None:
            return None
        return round(float(self.horas_reales) * float(self.costo_hora), 2)


class TicketEstimacion(Base):
    """Historia de la planeación del ticket: cada cambio de horas, fecha de entrega o ingeniero es una versión."""
    __tablename__ = "ticket_estimaciones"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    horas: Mapped[float] = mapped_column(Numeric(8, 2))
    fecha_entrega: Mapped[date | None] = mapped_column(Date)
    asignado_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    motivo: Mapped[str] = mapped_column(Text, default="")
    por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ticket: Mapped[Ticket] = relationship(back_populates="estimaciones")
    asignado: Mapped[Usuario | None] = relationship(foreign_keys=[asignado_id])
    autor: Mapped[Usuario] = relationship(foreign_keys=[por])


class TicketPago(Base):
    """Pago a un ingeniero por tickets cerrados, con su comprobante (en el almacén) como evidencia."""
    __tablename__ = "ticket_pagos"
    id: Mapped[int] = mapped_column(primary_key=True)
    ingeniero_id: Mapped[int] = mapped_column(ForeignKey("usuarios.id"), index=True)
    fecha: Mapped[date] = mapped_column(Date)
    monto: Mapped[float] = mapped_column(Numeric(12, 2))
    nota: Mapped[str] = mapped_column(Text, default="")
    comprobante_ruta: Mapped[str] = mapped_column(String(300), default="")
    comprobante_nombre: Mapped[str] = mapped_column(String(255), default="")
    comprobante_tipo: Mapped[str] = mapped_column(String(120), default="")
    comprobante_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    registrado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ingeniero: Mapped[Usuario] = relationship(foreign_keys=[ingeniero_id])
    autor: Mapped[Usuario] = relationship(foreign_keys=[registrado_por])
    tickets: Mapped[list[Ticket]] = relationship(back_populates="pago", order_by="Ticket.id")


class TicketAnexo(Base):
    """Anexo de un ticket. El contenido vive en el almacén (S3)."""
    __tablename__ = "ticket_anexos"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    nombre: Mapped[str] = mapped_column(String(255))
    ruta: Mapped[str] = mapped_column(String(300))
    tipo: Mapped[str] = mapped_column(String(120), default="")
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    subido_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ticket: Mapped[Ticket] = relationship(back_populates="anexos")
    autor: Mapped[Usuario] = relationship()


class TicketImagen(Base):
    """Imagen pegada dentro del texto de un ticket (descripción o comentario), no como anexo: el texto la referencia
    como ![imagen](/tickets-img/ID). Se sube antes de existir el ticket (al levantarlo) y se liga al guardar."""
    __tablename__ = "ticket_imagenes"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"), index=True)
    pendiente_id: Mapped[int | None] = mapped_column(ForeignKey("pendientes_cliente.id"), index=True)  # o de un pendiente de cliente
    ruta: Mapped[str] = mapped_column(String(300))
    tipo: Mapped[str] = mapped_column(String(60), default="image/png")
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    subido_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TicketComentario(Base):
    __tablename__ = "ticket_comentarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    autor_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    tipo: Mapped[str] = mapped_column(String(20), default="comentario")  # comentario | pedir_info | respuesta | sistema
    texto: Mapped[str] = mapped_column(Text)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ticket: Mapped[Ticket] = relationship(back_populates="comentarios")
    autor: Mapped[Usuario | None] = relationship()


class TicketRegla(Base):
    """Regla que propone desarrollo al pedir más información, para que GuardIA la pida desde la captura."""
    __tablename__ = "ticket_reglas"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    texto: Mapped[str] = mapped_column(Text)
    propuesto_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    estado: Mapped[str] = mapped_column(String(12), default="pendiente", index=True)  # pendiente | aprobada | descartada
    resuelto_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    resuelto_en: Mapped[datetime | None] = mapped_column(DateTime)
    prompt_version: Mapped[int | None] = mapped_column(Integer)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ticket: Mapped[Ticket | None] = relationship()
    autor: Mapped[Usuario] = relationship(foreign_keys=[propuesto_por])


class TicketDiagnostico(Base):
    """Diagnóstico de GuardIA sobre los tickets de un periodo, agrupado por área o por producto."""
    __tablename__ = "ticket_diagnosticos"
    id: Mapped[int] = mapped_column(primary_key=True)
    dimension: Mapped[str] = mapped_column(String(12))  # area | producto
    dias: Mapped[int] = mapped_column(Integer, default=30)
    estado: Mapped[str] = mapped_column(String(12), default="generando")  # generando | listo | error
    resultado: Mapped[dict] = mapped_column(JSON, default=dict)  # {"general": {...}, "grupos": [{grupo, salud, ...}]}
    modelo: Mapped[str] = mapped_column(String(60), default="")
    generado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    autor: Mapped[Usuario | None] = relationship()


# ======================================================================== Proyectos de software (GuardIA Projects)

PROYECTO_ETAPAS = {"backlog": "Backlog", "planeacion": "Planeación", "desarrollo": "Desarrollo", "qa": "QA",
                   "vobo": "VoBo de Operaciones", "implementacion": "Implementación", "cerrado": "Cerrado"}
ENTREGA_ETAPAS = ("desarrollo", "qa", "vobo", "implementacion", "implementada")
TAREA_ESTADOS = {"backlog": "Backlog", "por_hacer": "Por hacer", "en_curso": "En curso", "revision": "En revisión",
                 "hecho": "Hecho"}


class Proyecto(Base):
    __tablename__ = "proyectos"
    id: Mapped[int] = mapped_column(primary_key=True)
    nombre: Mapped[str] = mapped_column(String(200))
    objetivo: Mapped[str] = mapped_column(Text, default="")
    area_solicitante: Mapped[str] = mapped_column(String(80), default="")
    alcance: Mapped[str] = mapped_column(Text, default="")
    criterios: Mapped[str] = mapped_column(Text, default="")  # criterios de aceptación
    responsable_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), index=True)
    etapa: Mapped[str] = mapped_column(String(20), default="backlog", index=True)
    fecha_inicio: Mapped[date | None] = mapped_column(Date)
    fecha_objetivo: Mapped[date | None] = mapped_column(Date)
    fecha_objetivo_original: Mapped[date | None] = mapped_column(Date)
    firmantes: Mapped[list] = mapped_column(JSON, default=list)  # firmas requeridas en el VoBo: [{"nombre","rol"}]
    ticket_origen_id: Mapped[int | None] = mapped_column(Integer, unique=True)  # ticket que lo originó; evita duplicar
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    cerrado_en: Mapped[datetime | None] = mapped_column(DateTime)
    # eliminado: deja de verse en todas partes, pero el registro y su historial se conservan (con quién, cuándo y motivo)
    eliminado_en: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    eliminado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    eliminado_motivo: Mapped[str] = mapped_column(Text, default="")

    responsable: Mapped[Usuario | None] = relationship(foreign_keys=[responsable_id])
    autor: Mapped[Usuario] = relationship(foreign_keys=[creado_por])
    sprints: Mapped[list["Sprint"]] = relationship(back_populates="proyecto", order_by="Sprint.inicio")
    entregas: Mapped[list["Entrega"]] = relationship(back_populates="proyecto", order_by="Entrega.id")
    tareas: Mapped[list["Tarea"]] = relationship(
        back_populates="proyecto", order_by="Tarea.id",
        primaryjoin="and_(Proyecto.id == Tarea.proyecto_id, Tarea.eliminado_en.is_(None))")  # las eliminadas no cuentan


class Sprint(Base):
    __tablename__ = "proyecto_sprints"
    id: Mapped[int] = mapped_column(primary_key=True)
    proyecto_id: Mapped[int] = mapped_column(ForeignKey("proyectos.id"), index=True)
    nombre: Mapped[str] = mapped_column(String(120))
    objetivo: Mapped[str] = mapped_column(Text, default="")
    inicio: Mapped[date] = mapped_column(Date)
    fin: Mapped[date] = mapped_column(Date)
    estado: Mapped[str] = mapped_column(String(12), default="planeado")  # planeado | activo | cerrado
    cierre: Mapped[dict] = mapped_column(JSON, default=dict)  # foto al cerrar: tareas hechas y pendientes, para QA
    cerrado_en: Mapped[datetime | None] = mapped_column(DateTime)

    proyecto: Mapped[Proyecto] = relationship(back_populates="sprints")


class Entrega(Base):
    """Una entrega a producción: puede reunir trabajo de uno o varios sprints; tiene su propio QA, VoBo e implementación."""
    __tablename__ = "proyecto_entregas"
    id: Mapped[int] = mapped_column(primary_key=True)
    proyecto_id: Mapped[int] = mapped_column(ForeignKey("proyectos.id"), index=True)
    nombre: Mapped[str] = mapped_column(String(120))
    version: Mapped[str] = mapped_column(String(60), default="")
    alcance: Mapped[str] = mapped_column(Text, default="")
    sprints: Mapped[list] = mapped_column(JSON, default=list)  # ids de sprint
    etapa: Mapped[str] = mapped_column(String(20), default="desarrollo")
    comprometida: Mapped[bool] = mapped_column(Boolean, default=True)
    fecha_prevista: Mapped[date | None] = mapped_column(Date)
    qa: Mapped[dict] = mapped_column(JSON, default=dict)  # casos, resultados, defectos pendientes
    vobo: Mapped[dict] = mapped_column(JSON, default=dict)  # vigente: documento, firmas, versión y alcance aprobados
    vobo_historial: Mapped[list] = mapped_column(JSON, default=list)
    implementacion: Mapped[dict] = mapped_column(JSON, default=dict)  # fecha real, versión, validación
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    implementada_en: Mapped[datetime | None] = mapped_column(DateTime)

    proyecto: Mapped[Proyecto] = relationship(back_populates="entregas")


class Tarea(Base):
    __tablename__ = "proyecto_tareas"
    id: Mapped[int] = mapped_column(primary_key=True)
    proyecto_id: Mapped[int] = mapped_column(ForeignKey("proyectos.id"), index=True)
    sprint_id: Mapped[int | None] = mapped_column(ForeignKey("proyecto_sprints.id"), index=True)
    entrega_id: Mapped[int | None] = mapped_column(ForeignKey("proyecto_entregas.id"))
    titulo: Mapped[str] = mapped_column(String(250))
    descripcion: Mapped[str] = mapped_column(Text, default="")
    estado: Mapped[str] = mapped_column(String(12), default="backlog", index=True)
    asignado_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), index=True)
    fecha_entrega: Mapped[date | None] = mapped_column(Date)
    horas: Mapped[float | None] = mapped_column(Numeric(8, 2))
    bloqueo: Mapped[str] = mapped_column(Text, default="")  # motivo; vacío = sin bloqueo
    creado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    hecho_en: Mapped[datetime | None] = mapped_column(DateTime)
    eliminado_en: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    eliminado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    eliminado_motivo: Mapped[str] = mapped_column(Text, default="")

    proyecto: Mapped[Proyecto] = relationship(back_populates="tareas")
    sprint: Mapped[Sprint | None] = relationship()
    asignado: Mapped[Usuario | None] = relationship(foreign_keys=[asignado_id])


class ChecklistPunto(Base):
    """Plantilla del checklist de salida por transición, ajustable por OneCore."""
    __tablename__ = "proyecto_checklist"
    id: Mapped[int] = mapped_column(primary_key=True)
    transicion: Mapped[str] = mapped_column(String(40), index=True)  # «backlog>planeacion», …, «implementacion>cerrado»
    texto: Mapped[str] = mapped_column(String(300))
    ayuda: Mapped[str] = mapped_column(Text, default="")
    obligatorio: Mapped[bool] = mapped_column(Boolean, default=True)
    evidencia: Mapped[bool] = mapped_column(Boolean, default=False)  # exige anexo o vínculo
    orden: Mapped[int] = mapped_column(Integer, default=0)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)


class ChecklistRegistro(Base):
    """Quién, cuándo y con qué evidencia completó un punto. Al regresar de etapa deja de estar vigente (historial)."""
    __tablename__ = "proyecto_checks"
    id: Mapped[int] = mapped_column(primary_key=True)
    proyecto_id: Mapped[int] = mapped_column(ForeignKey("proyectos.id"), index=True)
    entrega_id: Mapped[int | None] = mapped_column(ForeignKey("proyecto_entregas.id"), index=True)
    punto_id: Mapped[int] = mapped_column(ForeignKey("proyecto_checklist.id"))
    nota: Mapped[str] = mapped_column(Text, default="")
    vinculo: Mapped[str] = mapped_column(String(500), default="")
    anexos: Mapped[list] = mapped_column(JSON, default=list)  # ids de ProyectoAnexo
    vigente: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    en: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    punto: Mapped[ChecklistPunto] = relationship()
    autor: Mapped[Usuario] = relationship()


class ProyectoAnexo(Base):
    __tablename__ = "proyecto_anexos"
    id: Mapped[int] = mapped_column(primary_key=True)
    proyecto_id: Mapped[int] = mapped_column(ForeignKey("proyectos.id"), index=True)
    entrega_id: Mapped[int | None] = mapped_column(ForeignKey("proyecto_entregas.id"))
    tipo: Mapped[str] = mapped_column(String(20), default="evidencia")  # evidencia | plan | vobo | despliegue | qa
    nombre: Mapped[str] = mapped_column(String(255))
    ruta: Mapped[str] = mapped_column(String(300))
    mime: Mapped[str] = mapped_column(String(120), default="")
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    subido_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    autor: Mapped[Usuario] = relationship()


class ProyectoEvento(Base):
    """Historial: avances y regresos de etapa, VoBo, cambios de fecha, vínculos de tickets, sprints."""
    __tablename__ = "proyecto_eventos"
    id: Mapped[int] = mapped_column(primary_key=True)
    proyecto_id: Mapped[int] = mapped_column(ForeignKey("proyectos.id"), index=True)
    entrega_id: Mapped[int | None] = mapped_column(ForeignKey("proyecto_entregas.id"))
    tipo: Mapped[str] = mapped_column(String(20), index=True)  # avance | regreso | vobo | fecha | ticket | sprint | entrega | nota
    de: Mapped[str] = mapped_column(String(40), default="")
    a: Mapped[str] = mapped_column(String(40), default="")
    motivo: Mapped[str] = mapped_column(Text, default="")
    detalle: Mapped[dict] = mapped_column(JSON, default=dict)
    por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    en: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    autor: Mapped[Usuario | None] = relationship()


class PlanDiario(Base):
    """Lo que se acordó atender un día en la daily (ticket o tarea). Replanear no borra el compromiso anterior."""
    __tablename__ = "plan_diario"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    tipo: Mapped[str] = mapped_column(String(8))  # ticket | tarea
    item_id: Mapped[int] = mapped_column(Integer, index=True)
    ingeniero_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"), index=True)
    avance_esperado: Mapped[str] = mapped_column(Text, default="")  # para trabajo de varios días
    estado: Mapped[str] = mapped_column(String(12), default="pendiente")  # pendiente | cumplido | incumplido | replaneado
    daily_id: Mapped[int | None] = mapped_column(ForeignKey("dailies.id"))
    acordado_por: Mapped[int] = mapped_column(ForeignKey("usuarios.id"))
    acordado_en: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    evaluado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    evaluado_en: Mapped[datetime | None] = mapped_column(DateTime)
    nota: Mapped[str] = mapped_column(Text, default="")

    ingeniero: Mapped[Usuario | None] = relationship(foreign_keys=[ingeniero_id])


class Daily(Base):
    """La daily de Sistemas y Operaciones: el diagnóstico que prepara GuardIA Projects y los acuerdos confirmados."""
    __tablename__ = "dailies"
    id: Mapped[int] = mapped_column(primary_key=True)
    fecha: Mapped[date] = mapped_column(Date, index=True)
    estado: Mapped[str] = mapped_column(String(12), default="generando")  # generando | borrador | confirmada | error
    datos: Mapped[dict] = mapped_column(JSON, default=dict)  # la foto de los datos que vio la IA (para sustentar)
    diagnostico: Mapped[dict] = mapped_column(JSON, default=dict)
    modelo: Mapped[str] = mapped_column(String(60), default="")
    generado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    confirmado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    confirmado_en: Mapped[datetime | None] = mapped_column(DateTime)


# ---------------------------------------------------------------- roadmap de valor (Innovación)

class LienzoMaestro(Base):
    """Lienzo de propuesta de valor consolidado de TODAS las propuestas: cada componente (trabajos, frustraciones,
    alegrías, productos, aliviadores, creadores, diferenciadores, hipótesis) en su bloque, con su evidencia, encaje y
    puntaje de oportunidad, más el backlog de épicas ligado a esos elementos. Versionado: cada recálculo es uno nuevo."""
    __tablename__ = "lienzos_maestros"
    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    estado: Mapped[str] = mapped_column(String(12), default="pendiente")  # pendiente | corriendo | listo | error
    etapa: Mapped[str] = mapped_column(String(30), default="")
    progreso: Mapped[dict] = mapped_column(JSON, default=dict)   # {etapa: {estado, intentos, error}} + datos intermedios
    insumos: Mapped[dict] = mapped_column(JSON, default=dict)    # propuestas e iniciativas que entraron
    bloques: Mapped[dict] = mapped_column(JSON, default=dict)    # {bloque: [elementos maestros]}
    epicas: Mapped[list] = mapped_column(JSON, default=list)     # backlog de épicas consolidado
    error: Mapped[str] = mapped_column(String(500), default="")
    detalle: Mapped[str] = mapped_column(String(300), default="")  # qué está haciendo ahora (lote, elementos)
    llamadas: Mapped[int] = mapped_column(Integer, default=0)      # llamadas a GuardIA hechas en este cálculo
    latido: Mapped[datetime | None] = mapped_column(DateTime)
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


ROADMAP_HORIZONTES = {"ahora": "Ahora", "siguiente": "Siguiente", "despues": "Después"}
ROADMAP_ESTADOS = {"propuesta": "Propuesta", "aprobada": "Aprobada", "proyecto": "En proyecto", "descartada": "Descartada"}


class RoadmapTarjeta(Base):
    """Sprint de valor: un resultado para el cliente que combina épicas de uno o varios clusters. Vive en un carril
    (módulo) y un horizonte. Propuesta = la recalcula GuardIA; aprobada o en proyecto = fija (no se recalcula)."""
    __tablename__ = "roadmap_tarjetas"
    id: Mapped[int] = mapped_column(primary_key=True)
    titulo: Mapped[str] = mapped_column(String(200))
    resultado: Mapped[str] = mapped_column(Text, default="")
    indicador: Mapped[str] = mapped_column(String(300), default="")
    por_que: Mapped[str] = mapped_column(Text, default="")
    carril: Mapped[str] = mapped_column(String(60), default="")
    horizonte: Mapped[str] = mapped_column(String(12), default="despues", index=True)
    estado: Mapped[str] = mapped_column(String(12), default="propuesta", index=True)
    orden: Mapped[int] = mapped_column(Integer, default=0)
    valor: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    esfuerzo: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    epicas: Mapped[list] = mapped_column(JSON, default=list)       # claves crudas de épica ("pv12:E3") que la forman
    elementos: Mapped[list] = mapped_column(JSON, default=list)    # elementos del lienzo que atiende (texto + bloque + id)
    iniciativas: Mapped[list] = mapped_column(JSON, default=list)  # clusters de origen
    mci_id: Mapped[int | None] = mapped_column(ForeignKey("mci.id"))
    lienzo_id: Mapped[int | None] = mapped_column(ForeignKey("lienzos_maestros.id"))
    proyecto_id: Mapped[int | None] = mapped_column(ForeignKey("proyectos.id"))
    decidido_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    decidido_en: Mapped[datetime | None] = mapped_column(DateTime)
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actualizado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    mci: Mapped[Mci | None] = relationship()
    proyecto: Mapped["Proyecto | None"] = relationship()


class RoadmapVersion(Base):
    """Foto de cada recálculo del roadmap: qué propuso GuardIA, qué cambió contra el anterior y qué se aplicó."""
    __tablename__ = "roadmap_versiones"
    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    estado: Mapped[str] = mapped_column(String(12), default="borrador")  # borrador | aplicada | descartada
    lienzo_id: Mapped[int | None] = mapped_column(ForeignKey("lienzos_maestros.id"))
    motivo: Mapped[str] = mapped_column(String(300), default="")
    propuesta: Mapped[list] = mapped_column(JSON, default=list)   # tarjetas propuestas en este recálculo
    cambios: Mapped[list] = mapped_column(JSON, default=list)     # diferencias contra lo vigente, con su porqué
    foto: Mapped[dict] = mapped_column(JSON, default=dict)        # roadmap completo y madurez al aplicar
    creado_por: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    creado: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    aplicada_en: Mapped[datetime | None] = mapped_column(DateTime)
