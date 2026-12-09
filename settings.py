"""
OBSOLETO — no usar este archivo.

El settings activo del proyecto es:
    hrm_open.settings

manage.py / wsgi / asgi apuntan a ese módulo.
Si importás este archivo por error, fallamos a propósito para evitar
despliegues con configuración insegura o divergente.
"""

from django.core.exceptions import ImproperlyConfigured

raise ImproperlyConfigured(
    'settings.py en la raíz está obsoleto. Usá DJANGO_SETTINGS_MODULE=hrm_open.settings'
)
