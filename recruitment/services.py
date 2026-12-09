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

    def _borrar():
        try:
            storage.delete(name)
        except Exception:
            logger.exception("No se pudo borrar el archivo %s", name)

    transaction.on_commit(_borrar)


def reemplazar_cv(candidate, nuevo):
    """Guarda `nuevo` como CV del postulante y borra el archivo anterior al confirmar. El texto del CV viejo se descarta."""
    with transaction.atomic():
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

    completados = []
    for field in FILL_FIELDS:
        value = data.get(field)
        if field == "linkedin" and value:
            try:
                URLValidator(schemes=["http", "https"])(value)
            except ValidationError:
                value = ""
        max_len = getattr(Candidate._meta.get_field(field), "max_length", None)
        if isinstance(value, str) and max_len:
            value = value[:max_len]
        if value and not getattr(candidate, field):
            setattr(candidate, field, value)
            completados.append(field)
    if data.get("cv_text"):
        candidate.cv_text = data["cv_text"]
    candidate.save()
    if completados:
        return True, f"CV leído: se completaron {len(completados)} campo(s) vacío(s). Revisá los datos."
    return True, "CV leído: no había datos nuevos para completar."


def save_portal_candidate(data):
    """Guarda una postulación del portal público."""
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
