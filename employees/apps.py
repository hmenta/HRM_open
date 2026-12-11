"""Configuración de la app «employees»: al arrancar, deja lista la búsqueda sin tildes en SQLite."""
from django.apps import AppConfig
from django.db import connection
from django.db.backends.signals import connection_created


class EmployeesConfig(AppConfig):
    """Config de la app. En ready() engancha la función SIN_TILDES a cada conexión SQLite (ver búsqueda.py)."""
    name = 'employees'

    def ready(self):
        from . import busqueda
        # Cada conexión que se abra a partir de ahora recibe la función SQL; PostgreSQL la trae de una migración.
        connection_created.connect(busqueda.registrar_en_sqlite)
        if connection.connection is not None:       # por si la conexión se abrió antes de arrancar la app
            busqueda.registrar_en_sqlite(connection=connection)
