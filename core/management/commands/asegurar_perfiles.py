from django.core.management.base import BaseCommand

from core.perfiles import asegurar_perfiles


class Command(BaseCommand):
    help = ('Crea (o vuelve a sincronizar) los perfiles de permisos «RRHH · Administración / Operación / Reclutamiento / Consulta». '
            'No toca usuarios ni otros grupos. Por defecto solo agrega permisos que falten; con --exacto también quita los que sobren.')

    def add_arguments(self, parser):
        parser.add_argument('--exacto', action='store_true',
                            help='Deja cada perfil idéntico a su definición (quita los permisos que RRHH le hubiera agregado a mano).')

    def handle(self, *args, **opts):
        for nombre, (creado, agregados, quitados) in asegurar_perfiles(exacto=opts['exacto']).items():
            self.stdout.write(f'{nombre}: {"creado" if creado else "ya existía"}, {agregados} permiso(s) agregado(s), {quitados} quitado(s)')
