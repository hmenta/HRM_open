#!/usr/bin/env python
"""Utilidad de línea de comandos de Django (runserver, migrate, test, asegurar_perfiles, etc.)."""
import os
import sys

def main():
    """Apunta a hrm_open.settings (si no hay otra configuración en el entorno) y ejecuta el comando pedido."""
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrm_open.settings')
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)

if __name__ == '__main__':
    main()
