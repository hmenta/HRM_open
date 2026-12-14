"""Pasa las novedades de tipos heredados al tipo vigente + motivo y deja cada ausencia en su certificado (criterio de RRHH).

Sin --de-verdad solo cuenta (no guarda nada). Se puede repetir. Nunca toca lo anterior a 07/2025 (histórico).
Ejemplos:
    manage.py unificar_ausentismo --desde 2026-02-01            # ensayo
    manage.py unificar_ausentismo --desde 2026-02-01 --de-verdad
La lógica está en employees.ausentismo (unificar y consolidar); el comando solo muestra el resultado.
"""
import datetime

from django.core.management.base import BaseCommand, CommandError

from employees import ausentismo


def _fecha(texto):
    try:
        return datetime.date.fromisoformat(texto)
    except ValueError:
        raise CommandError(f'Fecha no válida: «{texto}» (usá AAAA-MM-DD).')


class Command(BaseCommand):
    help = 'Unifica tipos heredados y arma los certificados de ausentismo desde 07/2025 (simulación salvo --de-verdad).'

    def add_arguments(self, parser):
        parser.add_argument('--desde', type=_fecha, default=ausentismo.CORTE, help='Primer día (AAAA-MM-DD); mínimo 2025-07-01.')
        parser.add_argument('--hasta', type=_fecha, default=None, help='Último día (AAAA-MM-DD); por defecto sin límite.')
        parser.add_argument('--de-verdad', action='store_true', help='Guarda los cambios (por defecto solo cuenta).')

    def handle(self, *args, **o):
        aplicar = o['de_verdad']
        r = ausentismo.unificar(o['desde'], o['hasta'], aplicar=aplicar)
        self.stdout.write(('GUARDADO' if aplicar else 'SIMULACIÓN (no se guardó nada)') +
                          f" — desde {max(o['desde'], ausentismo.CORTE):%d/%m/%Y}" +
                          (f" hasta {o['hasta']:%d/%m/%Y}" if o['hasta'] else '') + ':')
        for k in ('novedades_unificadas', 'certificados_creados', 'creados_total', 'creados_parcial', 'certificados_corregidos',
                  'certificados_unidos', 'novedades_enlazadas', 'archivos_al_certificado'):
            self.stdout.write(f'  {k.replace("_", " ")}: {r.get(k, 0)}')
        cambios = sorted((k, n) for k, n in r.items() if ' -> ' in k)
        if cambios:
            self.stdout.write('  tipos unificados:')
            for k, n in cambios:
                self.stdout.write(f'    {n:5}  {k}')
