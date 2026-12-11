"""Carga feriados desde un CSV de dos columnas: fecha;nombre (por ejemplo `25/05/2026;Día de la Revolución de Mayo`).

Se puede repetir sin duplicar: la fecha es única; si ya existe se le actualiza el nombre. No desactiva ni borra ninguno.
Si alguna línea está mal no se guarda nada (se listan todas las líneas con problemas). Cargar feriados no modifica
certificados ni novedades ya guardados: solo cuentan al cargar o editar un certificado.
"""
import csv
import io

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from employees.importer import parsear_fecha
from employees.models import Holiday


def _leer(ruta):
    """Lee el CSV y devuelve la lista de filas (cada una, lista de celdas).

    Acepta UTF-8 (con o sin BOM) o cp1252 (Excel en castellano), y detecta el separador (; , o tab) mirando el principio del archivo.
    """
    with open(ruta, 'rb') as f:
        # Se lee un byte de más para detectar archivos de más de 5 MB sin cargarlos enteros.
        crudo = f.read(5 * 1024 * 1024 + 1)
    if len(crudo) > 5 * 1024 * 1024:
        raise CommandError('El archivo es demasiado grande para ser una lista de feriados.')
    try:
        texto = crudo.decode('utf-8-sig')
    except UnicodeDecodeError:
        texto = crudo.decode('cp1252')            # Excel en castellano
    muestra = texto[:2000]
    separador = max(';,\t', key=muestra.count) if any(c in muestra for c in ';,\t') else ';'
    return list(csv.reader(io.StringIO(texto), delimiter=separador))


class Command(BaseCommand):
    """Carga o actualiza feriados desde un CSV. Todo o nada: si una línea está mal no se guarda ninguno."""
    help = 'Carga feriados desde un CSV (fecha;nombre). Idempotente. Con --simular no guarda nada.'

    def add_arguments(self, parser):
        parser.add_argument('archivo', metavar='csv', help='Archivo CSV con las columnas fecha y nombre (la primera fila puede ser el encabezado).')
        parser.add_argument('--simular', action='store_true', help='Muestra qué haría sin guardar nada.')

    def handle(self, *args, archivo, simular=False, **opciones):
        """Valida todas las líneas primero (fecha, nombre, largo, fechas repetidas) y recién después guarda, en una transacción."""
        try:
            filas = _leer(archivo)
        except OSError as e:
            raise CommandError(f'No se pudo leer {archivo}: {e.strerror or e}')
        nuevos, actualizados, iguales, problemas, vistos = [], [], 0, [], {}
        # Primera pasada: solo validar y juntar {fecha: nombre}; todavía no se toca la base.
        for nro, fila in enumerate(filas, 1):
            celdas = [c.strip() for c in fila]
            if not any(celdas):
                continue
            try:
                fecha = parsear_fecha(celdas[0])
            except ValueError:
                if nro == 1:
                    continue                          # encabezado («Fecha;Nombre»)
                problemas.append(f'línea {nro}: la fecha «{celdas[0][:30]}» no se entiende (usá día/mes/año).')
                continue
            nombre = celdas[1] if len(celdas) > 1 else ''
            if not nombre:
                problemas.append(f'línea {nro}: falta el nombre del feriado.')
                continue
            if len(nombre) > 100:
                problemas.append(f'línea {nro}: el nombre pasa de 100 caracteres.')
                continue
            if fecha in vistos and vistos[fecha] != nombre:
                problemas.append(f'línea {nro}: la fecha {fecha:%d/%m/%Y} está repetida con otro nombre.')
                continue
            vistos[fecha] = nombre
        if problemas:
            raise CommandError('No se guardó nada. Corregí estas líneas:\n  ' + '\n  '.join(problemas[:50]) +
                               (f'\n  ... y {len(problemas) - 50} más.' if len(problemas) > 50 else ''))
        # Segunda pasada: crear los nuevos, actualizar el nombre de los que cambiaron y contar los iguales.
        with transaction.atomic():
            existentes = {h.date: h for h in Holiday.objects.filter(date__in=list(vistos))}
            for fecha, nombre in sorted(vistos.items()):
                h = existentes.get(fecha)
                if h is None:
                    Holiday.objects.create(date=fecha, name=nombre)
                    nuevos.append(fecha)
                elif h.name != nombre:
                    h.name = nombre
                    h.save(update_fields=['name'])
                    actualizados.append(fecha)
                else:
                    iguales += 1
            if simular:
                # Simulación: se hace todo y se deshace al final, así los conteos son los reales.
                transaction.set_rollback(True)
        self.stdout.write(('SIMULACIÓN (no se guardó nada): ' if simular else 'Listo: ') +
                          f'{len(nuevos)} nuevos, {len(actualizados)} con el nombre actualizado, {iguales} sin cambios.')
