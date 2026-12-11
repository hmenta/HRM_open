"""Configuración de la app `core`: reportes de RRHH y perfiles de permisos (ver core/perfiles.py)."""
from django.apps import AppConfig
from django.db.models.signals import post_migrate


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'core'
    verbose_name = 'Núcleo'

    def ready(self):
        """Engancha la creación automática de perfiles al final de cada `migrate` (solo para esta app, sin duplicar el aviso)."""
        post_migrate.connect(_al_migrar, sender=self, dispatch_uid='core.perfiles_al_migrar')


def _al_migrar(sender, using='default', **kwargs):
    """Después de cada `migrate` (ya con todas las tablas y los modelos finales de todas las apps) crea los perfiles de permisos que
    todavía no existan. Ver core/perfiles.py: por qué acá y no en una migración de datos."""
    from .perfiles import asegurar_perfiles, tablas_listas
    if tablas_listas(using):
        asegurar_perfiles(using=using, solo_nuevos=True)
