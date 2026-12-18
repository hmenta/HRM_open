"""Configuración de la app `compensaciones`: matriz salarial (grados y valores) y su bitácora. TODO lo de acá es confidencial:
se ve y se edita solo con los permisos propios (ver compensaciones/permisos.py)."""
from django.apps import AppConfig


class CompensacionesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'compensaciones'
    verbose_name = 'Compensaciones'
