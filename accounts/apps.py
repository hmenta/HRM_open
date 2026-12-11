"""Configuración de la app `accounts` (ingreso al sistema y administración endurecida de usuarios)."""
from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'accounts'
    verbose_name = 'Cuentas'
