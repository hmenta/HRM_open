"""Configuración de la app `puestos`: descripción y valuación de puestos, diccionario de competencias y evaluación en el legajo."""
from django.apps import AppConfig


class PuestosConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'puestos'
    verbose_name = 'Puestos'
