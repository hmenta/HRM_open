"""Punto de entrada WSGI: gunicorn arranca con `hrm_open.wsgi:application` (ver entrypoint.sh)."""
import os
from django.core.wsgi import get_wsgi_application
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'hrm_open.settings')
application = get_wsgi_application()
