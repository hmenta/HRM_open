"""Modelos de Reclutamiento.

- Position (búsqueda): un puesto a cubrir, con estado, fechas de vigencia y vacantes.
- Candidate (postulante): una persona, única por email, con su CV y los datos que se le extraen.
- Application (postulación): une un postulante con una búsqueda y guarda la etapa actual dentro del flujo de selección.
- StageLog: historial de cada cambio de etapa (quién, cuándo y por qué).
"""
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class Position(models.Model):
    """Búsqueda laboral."""

    class Status(models.TextChoices):
        OPEN = "abierta", "Abierta"
        PAUSED = "pausada", "Pausada"
        CLOSED = "cerrada", "Cerrada"

    title = models.CharField("Título", max_length=150)
    client = models.CharField("Cliente / Área", max_length=150, blank=True)
    description = models.TextField("Descripción", blank=True)
    requirements = models.TextField("Requisitos", blank=True)
    status = models.CharField("Estado", max_length=10, choices=Status.choices, default=Status.OPEN)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="Responsable", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="positions",
    )
    start_date = models.DateField("Fecha de inicio", null=True, blank=True)
    closing_date = models.DateField("Fecha de cierre", null=True, blank=True)
    vacancies = models.PositiveSmallIntegerField("Vacantes", default=1)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "búsqueda"

    def __str__(self):
        return self.title

    def clean(self):
        if self.start_date and self.closing_date and self.closing_date < self.start_date:
            raise ValidationError({"closing_date": "La fecha de cierre no puede ser anterior a la de inicio."})

    @property
    def is_expired(self):
        """Sigue marcada como abierta pero su fecha de cierre ya pasó."""
        return (self.status == self.Status.OPEN and self.closing_date is not None
                and self.closing_date < timezone.localdate())

    @classmethod
    def vigentes(cls):
        """Búsquedas abiertas y no vencidas (las que se ofrecen en el portal público)."""
        hoy = timezone.localdate()
        return cls.objects.filter(status=cls.Status.OPEN).filter(
            models.Q(closing_date__isnull=True) | models.Q(closing_date__gte=hoy))


class Candidate(models.Model):
    """Postulante (perfil único por email)."""

    class Source(models.TextChoices):
        MANUAL = "manual", "Carga manual"
        PORTAL = "portal", "Portal de candidatos"

    first_name = models.CharField("Nombre", max_length=100)
    last_name = models.CharField("Apellido", max_length=100)
    email = models.EmailField("Email", unique=True)
    phone = models.CharField("Teléfono", max_length=40, blank=True)
    location = models.CharField("Ubicación", max_length=150, blank=True)
    linkedin = models.URLField("LinkedIn", blank=True)
    current_title = models.CharField("Puesto actual", max_length=150, blank=True)
    years_experience = models.PositiveSmallIntegerField("Años de experiencia", null=True, blank=True)
    skills = models.TextField("Habilidades", blank=True)
    education = models.TextField("Formación", blank=True)
    summary = models.TextField("Resumen profesional", blank=True)
    cv_file = models.FileField("CV", upload_to="cvs/%Y/%m/", blank=True)
    cv_text = models.TextField("Texto del CV (para búsquedas)", blank=True)
    source = models.CharField("Origen", max_length=10, choices=Source.choices, default=Source.MANUAL)
    consent_given = models.BooleanField("Consentimiento de datos", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "postulante"

    def __str__(self):
        return f"{self.first_name} {self.last_name}".strip()


class Application(models.Model):
    """Postulación de un candidato a una búsqueda, con etapa dentro del flujo."""

    # Etapas del flujo. NO_APLICA y BAJA son de descarte; CONTRATADO cierra el proceso; las demás son intermedias.
    class Stage(models.TextChoices):
        NEW = "nuevo", "Nuevo"
        REVIEW = "en_revision", "En revisión"
        INTERVIEW_1 = "entrevista_1", "Entrevista 1"
        INTERVIEW_2 = "entrevista_2", "Entrevista 2"
        PSICO = "psico", "Psicotécnico"
        MEDICAL = "medico", "Médico"
        OFFER = "oferta", "Oferta"
        HIRED = "contratado", "Contratado"
        NO_APLICA = "no_aplica", "No Aplica"
        BAJA = "baja", "Baja"

    candidate = models.ForeignKey(Candidate, on_delete=models.CASCADE, related_name="applications")
    position = models.ForeignKey(Position, on_delete=models.CASCADE, related_name="applications")
    stage = models.CharField("Etapa", max_length=20, choices=Stage.choices, default=Stage.NEW)
    # Notas libres por etapa, como {clave de etapa: texto}; solo hay una nota por etapa (ver views.application_save_stage_note).
    stage_notes = models.JSONField("Notas por etapa", default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Un postulante no puede estar dos veces en la misma búsqueda (si vuelve, se reactiva la postulación existente).
            models.UniqueConstraint(fields=["candidate", "position"], name="uniq_candidate_position"),
        ]

    def __str__(self):
        return f"{self.candidate} → {self.position}"


class StageLog(models.Model):
    """Historial de cambios de etapa (auditoría del flujo)."""

    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="logs")
    from_stage = models.CharField(max_length=20, blank=True)
    to_stage = models.CharField(max_length=20, choices=Application.Stage.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
    )
    comment = models.CharField("Comentario", max_length=300, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at"]

    @property
    def from_stage_label(self):
        """Nombre legible de la etapa de origen (o el valor crudo si no está entre las etapas; vacío en la primera carga)."""
        return dict(Application.Stage.choices).get(self.from_stage, self.from_stage)
