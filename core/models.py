"""Modelos de `core`: datos de la empresa y el permiso de reportes (sin tabla)."""
from django.db import models

class CompanySettings(models.Model):
    """Datos básicos de la empresa (nombre, CUIT, domicilio). Se usa como una sola fila."""
    name = models.CharField(max_length=150, default="Empresa Demostración S.A.")
    tax_id = models.CharField(max_length=50, blank=True, null=True)
    address = models.TextField(blank=True, null=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Configuración de Empresa"
        verbose_name_plural = "Configuraciones de Empresa"


class Reportes(models.Model):
    """Modelo SIN tabla: existe solo para dar un lugar al permiso `core.view_reports` («Puede ver reportes»)."""

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [('view_reports', 'Puede ver reportes')]
        verbose_name = 'Reportes'
        verbose_name_plural = 'Reportes'
