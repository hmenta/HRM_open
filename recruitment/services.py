"""Operaciones de negocio de Reclutamiento que no son de una sola vista: manejo de archivos de CV, lectura de CV con IA
y alta de postulaciones desde el portal público.

Los archivos de CV se borran recién cuando la transacción se confirma (`transaction.on_commit`): así, si la operación
falla y se revierte, nunca queda un registro apuntando a un archivo ya borrado.
"""
import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction

from cv_agent import parser as _agente

from .models import Application, Candidate, StageLog

logger = logging.getLogger(__name__)

# Contrato con cv_agent.parser (lo programa otro módulo). Si todavía no define estos nombres, se usan equivalentes.
parse_cv = _agente.parse_cv
CVAgentError = getattr(_agente, "CVAgentError", None)
if CVAgentError is None:
    class CVAgentError(Exception):
        """Error legible del lector de CV."""
# (idem para agente_habilitado)
agente_habilitado = getattr(_agente, "agente_habilitado", None)
if agente_habilitado is None:
    def agente_habilitado():
        return bool(getattr(settings, "CV_AGENT_ENABLED", False))

# Campos que el agente puede completar, sin pisar lo que ya cargó alguien.
FILL_FIELDS = [
    "first_name", "last_name", "phone", "location", "linkedin", "current_title",
    "years_experience", "skills", "education", "summary",
]


def borrar_archivo_al_confirmar(storage, name):
    """Borra un archivo del disco cuando la transacción en curso se confirma (nunca antes ni si se revierte)."""
    if not name:
        return

    # Un fallo al borrar se registra pero no rompe el pedido: a lo sumo queda un archivo huérfano en disco.
    def _borrar():
        try:
            storage.delete(name)
        except Exception:
            logger.exception("No se pudo borrar el archivo %s", name)

    transaction.on_commit(_borrar)


def reemplazar_cv(candidate, nuevo):
    """Guarda `nuevo` como CV del postulante y borra el archivo anterior al confirmar. El texto del CV viejo se descarta."""
    with transaction.atomic():
        # El texto extraído del CV viejo ya no corresponde al archivo nuevo: se vacía (se vuelve a leer con la IA si se pide).
        viejo = candidate.cv_file.name
        storage = candidate.cv_file.storage
        candidate.cv_file = nuevo
        candidate.cv_text = ""
        candidate.save()
        if viejo and viejo != candidate.cv_file.name:
            borrar_archivo_al_confirmar(storage, viejo)


def eliminar_candidato(candidate):
    """Borra el registro (con sus postulaciones e historial) y, ya confirmado, el archivo del CV."""
    with transaction.atomic():
        storage = candidate.cv_file.storage
        name = candidate.cv_file.name
        candidate.delete()
        borrar_archivo_al_confirmar(storage, name)


def enrich_from_cv(candidate):
    """Lee el CV guardado con el agente y completa los campos vacíos.

    Devuelve (ok, mensaje): el mensaje es para mostrarle al usuario (éxito o motivo del fallo).
    """
    if not candidate.cv_file:
        return False, "El postulante no tiene CV adjunto."
    try:
        data = parse_cv(candidate.cv_file.path)
    except CVAgentError as exc:
        logger.warning("El agente no pudo leer el CV del candidato %s: %s", candidate.pk, exc)
        return False, str(exc) or "El lector de CV no pudo procesar el archivo."
    except Exception:
        logger.exception("Falla inesperada leyendo el CV del candidato %s", candidate.pk)
        return False, "No se pudo leer el CV (error inesperado)."
    if not isinstance(data, dict):
        return False, "El lector de CV devolvió una respuesta que no se entiende."

    # Solo se completan campos que estén vacíos: lo que alguien ya cargó a mano nunca se pisa.
    completados = []
    for field in FILL_FIELDS:
        value = data.get(field)
        # El enlace de LinkedIn solo se acepta si es una URL http(s) válida.
        if field == "linkedin" and value:
            try:
                URLValidator(schemes=["http", "https"])(value)
            except ValidationError:
                value = ""
        max_len = getattr(Candidate._meta.get_field(field), "max_length", None)
        # Se recorta al largo del campo en el modelo: PostgreSQL rechaza lo que supere max_length.
        if isinstance(value, str) and max_len:
            value = value[:max_len]
        if value and not getattr(candidate, field):
            setattr(candidate, field, value)
            completados.append(field)
    # El texto completo del CV se guarda siempre (sirve para buscar postulantes por contenido).
    if data.get("cv_text"):
        candidate.cv_text = data["cv_text"]
    candidate.save()
    if completados:
        return True, f"CV leído: se completaron {len(completados)} campo(s) vacío(s). Revisá los datos."
    return True, "CV leído: no había datos nuevos para completar."


def save_portal_candidate(data):
    """Guarda una postulación del portal público y devuelve el postulante.

    `data` trae first_name, last_name, email, phone, cv_file y, opcional, position. Si el email ya existía no se toca nada
    del perfil; solo se agrega la postulación a la búsqueda elegida (si hay una y no estaba ya).
    """
    email = data["email"].strip().lower()
    with transaction.atomic():
        candidate, _creado = Candidate.objects.get_or_create(
            email=email,
            defaults={
                "first_name": data["first_name"].strip(),
                "last_name": data["last_name"].strip(),
                "phone": data.get("phone", ""),
                "cv_file": data["cv_file"],
                "source": Candidate.Source.PORTAL,
                "consent_given": True,
            },
        )
        # Si el email ya tenía perfil, un anónimo no puede modificarlo (ni CV, ni teléfono, ni consentimiento):
        # solo se registra la postulación a la búsqueda elegida.
        position = data.get("position")
        if position:
            application, nueva = Application.objects.get_or_create(candidate=candidate, position=position)
            if nueva:
                StageLog.objects.create(
                    application=application, from_stage="",
                    to_stage=Application.Stage.NEW, comment="Postulación desde portal",
                )

    # El portal NO llama al lector de CV por IA (tarda y es público): el reclutador lo usa desde la ficha.
    return candidate
