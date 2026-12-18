"""Comando `manage.py importar_puestos`: carga puestos, factores, competencias y la matriz salarial desde los Excel de RRHH.

    importar_puestos --modelo <modelo.xlsx> [--matriz <matriz.xlsx>] [--descripciones <carpeta o xlsx> ...] [--alias <json>] [--dry-run]

  --modelo         planilla «Modelo de descripción y valuación de puestos»: de ahí salen los factores, sus niveles (con texto) y,
                   si no se pasa la matriz, las ponderaciones y los puntos (hoja «Factores y Puntos») y el diccionario.
  --matriz         planilla CONFIDENCIAL «Matriz de Grados y Puntos - Ranking de Puestos»: ponderaciones, puntos, grados, parámetros,
                   diccionario y ranking. Los puestos del ranking que no se describieron quedan como «Pendiente de descripción».
  --descripciones  carpetas o archivos .xlsx con las descripciones de cada puesto (la planilla «Modelo» se ignora sola).
  --alias          JSON {"nombre en el ranking": "nombre del puesto descripto"} para los que se llaman distinto en cada planilla.
                   Guardalo FUERA del repositorio (es un dato de la empresa).
  --dry-run        hace todo adentro de una transacción que se revierte: muestra el resumen sin guardar nada.

Es idempotente: volver a correrlo actualiza, no duplica. Los datos confidenciales (ponderaciones, puntos, grados, valores) nunca se
escriben en pantalla: el resumen solo muestra cantidades.
"""
import json
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from puestos import importacion, importar_excel as xl


class Command(BaseCommand):
    help = 'Importa puestos, factores, competencias, grados y ranking desde los Excel de RRHH (idempotente; con --dry-run no guarda).'

    def add_arguments(self, parser):
        parser.add_argument('--modelo', required=True, help='Excel «Modelo de descripción y valuación de puestos».')
        parser.add_argument('--matriz', help='Excel (confidencial) de la matriz de grados y puntos con el ranking de puestos.')
        parser.add_argument('--descripciones', nargs='*', default=[], help='Carpetas o archivos .xlsx con descripciones de puestos.')
        parser.add_argument('--alias', help='JSON {nombre en el ranking: nombre del puesto descripto}.')
        parser.add_argument('--dry-run', action='store_true', help='No guarda nada: corre todo en una transacción que se revierte.')

    def handle(self, *args, **opts):
        for clave in ('modelo', 'matriz'):
            if opts[clave] and not os.path.isfile(opts[clave]):
                raise CommandError(f'No existe el archivo --{clave}: {opts[clave]}')
        alias = {}
        if opts['alias']:
            try:
                with open(opts['alias'], encoding='utf-8') as f:
                    alias = json.load(f)
                if not isinstance(alias, dict):
                    raise ValueError('tiene que ser un objeto {nombre: nombre}')
            except (OSError, ValueError) as exc:
                raise CommandError(f'No se pudo leer el alias: {exc}')
        informe = importacion.Informe()
        try:
            with transaction.atomic():
                self._importar(opts, alias, informe)
                if opts['dry_run']:
                    transaction.set_rollback(True)
        except xl.ImportacionError as exc:
            raise CommandError(str(exc))
        self._resumen(informe, opts['dry_run'])

    def _importar(self, opts, alias, informe):
        ctx = importacion.Contexto()
        modelo, matriz = opts['modelo'], opts['matriz']
        factores, adv = xl.leer_factores_modelo(modelo)
        for a in adv:
            informe.advertir(a, 'Modelo')
        # Ponderaciones y puntos: de la matriz si se pasó; si no, de la hoja «Factores y Puntos» del propio modelo.
        fuente = matriz or modelo
        puntos_totales, ponderaciones, adv = xl.leer_ponderaciones(fuente)
        for a in adv:
            informe.advertir(a, 'Factores y puntos')
        importacion.guardar_factores(factores, ponderaciones, puntos_totales, informe, ctx)
        competencias, adv = xl.leer_diccionario(matriz or modelo)
        for a in adv:
            informe.advertir(a, 'Diccionario')
        importacion.guardar_diccionario(competencias, informe, ctx)
        if matriz:
            parametros, grados, adv = xl.leer_grados(matriz)
            for a in adv:
                informe.advertir(a, 'Grados')
            importacion.guardar_grados(parametros, grados, informe)
        # Áreas: primero se registran todas las escrituras (también las del ranking) para unificar tildes.
        leidos = []
        for ruta in xl.listar_descripciones(opts['descripciones']):
            try:
                puesto, adv = xl.leer_descripcion(ruta)
            except xl.ImportacionError as exc:
                informe.advertir(str(exc), os.path.basename(ruta))
                informe.sumar('archivos con error')
                continue
            for a in adv:
                informe.advertir(a, os.path.basename(ruta))
            leidos.append(puesto)
        filas = []
        if matriz:
            filas, adv = xl.leer_ranking(matriz)
            for f in filas:
                ctx.registrar_area(f.area, f.departamento)
        for p in leidos:
            ctx.registrar_area(p.area, p.departamento)
        for puesto in leidos:
            importacion.guardar_puesto(puesto, informe, ctx)
        if filas:
            importacion.guardar_ranking(filas, alias, informe, ctx)

    def _resumen(self, informe, dry_run):
        self.stdout.write(self.style.WARNING('SIMULACIÓN (--dry-run): no se guardó nada.') if dry_run else self.style.SUCCESS('Importación terminada.'))
        for clave in sorted(informe.cuentas):
            self.stdout.write(f'  {clave}: {informe.cuentas[clave]}')
        if informe.advertencias:
            self.stdout.write(self.style.WARNING(f'{len(informe.advertencias)} advertencia(s):'))
            for a in informe.advertencias:
                self.stdout.write(f'  - {a}')
