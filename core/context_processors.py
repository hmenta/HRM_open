"""Procesador de contexto con los datos de la empresa de core.CompanySettings.

Ojo: hrm_open/settings.py no lo registra (usa employees.context_processors.company_context), así que hoy no se ejecuta.
"""
from .models import CompanySettings

def company_settings(request):
    # La configuración es una sola fila (pk=1): se crea vacía la primera vez.
    company, _ = CompanySettings.objects.get_or_create(pk=1)
    return {'company': company}
