from django.apps import AppConfig
from django.db import connection
from django.db.backends.signals import connection_created


class EmployeesConfig(AppConfig):
    name = 'employees'

    def ready(self):
        from . import busqueda
        connection_created.connect(busqueda.registrar_en_sqlite)
        if connection.connection is not None:       # por si la conexión se abrió antes de arrancar la app
            busqueda.registrar_en_sqlite(connection=connection)
