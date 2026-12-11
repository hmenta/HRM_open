"""Context processor de la app: datos de la empresa disponibles en todas las plantillas (ver settings.TEMPLATES)."""
from django.conf import settings
from django.db import DatabaseError

from .models import CompanySettings


def company_context(request):
    """Disponibiliza en todas las pantallas el nombre/logo de la empresa y el enlace de vuelta al portal."""
    try:
        company = CompanySettings.load()
    except DatabaseError:          # por ejemplo, antes de correr las migraciones
        company = None
    return {'company': company, 'portal_url': settings.PORTAL_URL}
