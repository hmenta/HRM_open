"""Configuración de la app `recruitment` (búsquedas, postulantes, etapas de selección y portal público de postulación)."""
from django.apps import AppConfig


class RecruitmentConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "recruitment"
    label = "recruitment"
    verbose_name = "Reclutamiento"
