"""Importa el sistema de RRHH anterior (exportación de SQL Server: bd_RRHH + bd_SyeGral) al RRHH nuevo.

    python manage.py importar_sistema_anterior <carpeta_legado> [--convertidos <carpeta>] [--simular] [--sin-archivos]

En el servidor (dentro del contenedor):
    docker exec portal-rrhh python manage.py importar_sistema_anterior /data/legado --convertidos /data/convertidos

- Se puede correr varias veces: no duplica (actualiza lo que cambió y deja igual lo demás).
- --simular hace todo dentro de una transacción que se deshace al final y no escribe archivos.
- Al final muestra el informe por tabla de origen y lo guarda como JSON en <DATA_DIR>/informes/.
"""
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from employees.legado.fuente import ErrorLegado
from employees.legado.importador import Importador


def _tamano(n):
    for unidad in ('B', 'KB', 'MB', 'GB'):
        if n < 1024 or unidad == 'GB':
            return f'{n:.1f} {unidad}' if unidad != 'B' else f'{n} B'
        n /= 1024
    return f'{n:.1f} GB'


class Command(BaseCommand):
    help = 'Importa el sistema de RRHH anterior desde la exportación (legado.sqlite3 + archivos).'

    def add_arguments(self, parser):
        parser.add_argument('carpeta', help='Carpeta de la exportación (la que tiene legado.sqlite3).')
        parser.add_argument('--convertidos', help='Carpeta con los TIFF pasados a PDF (salida de deploy/preparar_legado.py).')
        parser.add_argument('--simular', action='store_true', help='Hace todo y lo deshace al final (no escribe archivos).')
        parser.add_argument('--sin-archivos', action='store_true',
                            help='No copia archivos: sin fotos, documentos, recibos ni comprobantes (solo datos).')
        parser.add_argument('--informe', help='Dónde guardar el informe JSON (por defecto <DATA_DIR>/informes/).')

    def handle(self, *args, **opciones):
        carpeta = Path(opciones['carpeta'])
        if not (carpeta / 'legado.sqlite3').is_file():
            raise CommandError(f'No encuentro {carpeta / "legado.sqlite3"}.')
        convertidos = opciones.get('convertidos')
        if convertidos and not (Path(convertidos) / 'conversiones.json').is_file():
            raise CommandError(f'No encuentro {Path(convertidos) / "conversiones.json"} (lo genera deploy/preparar_legado.py).')
        simular = opciones['simular']
        modo = 'SIMULACIÓN (no queda nada guardado)' if simular else 'IMPORTACIÓN'
        self.stdout.write(f'{modo} desde {carpeta.resolve()}')
        self.stdout.write(f'Destino: base {settings.DATABASES["default"]["NAME"]}  ·  archivos {settings.MEDIA_ROOT}')
        t0 = time.time()
        importador = Importador(carpeta, convertidos=convertidos, simular=simular,
                                sin_archivos=opciones['sin_archivos'], log=self.stdout.write)
        try:
            informe = importador.correr()
        except (ErrorLegado, FileNotFoundError) as e:
            raise CommandError(str(e))

        self.stdout.write('')
        self.stdout.write(informe.texto())
        self.stdout.write('')
        a = informe.extra.get('archivos', {})
        self.stdout.write('Archivos: ' + ', '.join(f'{k}: {_tamano(v) if k == "bytes nuevos" else v}'
                                                    for k, v in a.items() if k != 'por tipo' and v))
        if a.get('por tipo'):
            self.stdout.write('  por tipo: ' + ', '.join(f'{k} {v}' for k, v in a['por tipo'].items()))
        grupos = informe.extra.get('reingresos_unificados') or []
        if grupos:
            self.stdout.write('Reingresos unificados: ' + ', '.join(
                f"{g['legajo_actual']}←{'+'.join(g['anteriores'])}" for g in grupos))
        rp = informe.extra.get('recibos_periodo')
        if rp:
            self.stdout.write('Recibos: ' + ', '.join(f'{k}: {v}' for k, v in rp.items()))
        dudosos = informe.extra.get('motivos_de_baja_dudosos (quedan como Otro)')
        if dudosos:
            self.stdout.write(f'Motivos de baja dudosos (quedaron como «Otro», el texto original en el detalle): {sum(dudosos.values())}')

        if opciones.get('informe'):
            ruta = Path(opciones['informe'])
        else:
            sello = informe.inicio.strftime('%Y%m%d-%H%M%S')
            ruta = Path(settings.MEDIA_ROOT).parent / 'informes' / \
                f'sistema-anterior-{sello}{"-simulacion" if simular else ""}.json'
        informe.guardar(ruta)
        no_cuadran = [n for n, t in informe.tablas.items() if not t.cuadra]
        self.stdout.write(f'Informe guardado en {ruta}')
        self.stdout.write(f'Tiempo: {time.time() - t0:.1f} s')
        if no_cuadran:
            self.stdout.write(self.style.WARNING(f'Ojo: no cuadran las cuentas de {", ".join(no_cuadran)}'))
        self.stdout.write(self.style.SUCCESS('Simulación terminada: se deshizo todo.' if simular else 'Importación terminada.'))
