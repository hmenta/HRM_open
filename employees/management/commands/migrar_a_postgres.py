"""Pasa TODOS los datos de una base SQLite (el db.sqlite3 del portal) a la base PostgreSQL configurada en DATABASE_URL.

Uso (con el portal detenido; la base PostgreSQL ya creada y migrada con `python manage.py migrate`):

    python manage.py migrar_a_postgres /ruta/al/db.sqlite3
    python manage.py migrar_a_postgres /ruta/al/db.sqlite3 --solo-revisar     # solo controla, no escribe nada
    python manage.py migrar_a_postgres /ruta/al/db.sqlite3 --vaciar           # si la base destino ya tiene datos

Qué hace, en este orden:
  1. Controla que el origen sea una base SQLite sana y que tenga EXACTAMENTE las mismas migraciones aplicadas que el destino
     (si no, aborta: la copia del db.sqlite3 hay que migrarla antes con esta misma versión del código).
  2. Revisa los datos del origen y, si algo no entraría en PostgreSQL, aborta con la lista completa de lo que hay que
     corregir (textos más largos que max_length, caracteres NUL, fechas inválidas, claves foráneas huérfanas, valores
     únicos repetidos...). No corta, redondea ni arregla nada en silencio.
  3. Si el destino ya tiene datos propios (legajos, usuarios, etc.) se niega a seguir, salvo con --vaciar. Las tablas que cargan
     las migraciones (tipos de contenido, permisos, perfiles y sus permisos, motivos de novedad) solo se reemplazan sin --vaciar
     si están exactamente como las dejan las migraciones; si alguien las cambió a mano, también se niega.
  4. En UNA transacción (con las tablas bloqueadas y los controles del punto 3 repetidos adentro): vacía las tablas del destino, copia cada tabla conservando todas las claves primarias, reinicia las
     secuencias (sqlsequencereset) y verifica fila por fila, campo por campo, que lo copiado es igual al origen. Si algo
     difiere, se revierte todo y el comando termina con error.

Qué se copia: todas las tablas de los modelos (usuarios, grupos y permisos, tipos de contenido, historial del admin, tablas
intermedias de las relaciones muchos-a-muchos, y todo RRHH y Reclutamiento). Los tipos de contenido y los permisos que
las migraciones crearon solos en el destino (y los perfiles y motivos de novedad que siembran las migraciones) se
reemplazan por los del origen, para que los id de permisos, grupos y tipos coincidan con los datos copiados.

Qué NO se copia: las sesiones (django_session). Son temporales (la sesión del portal vence a los 10 minutos); al cambiar de
base todas las personas tienen que iniciar sesión de nuevo. La tabla de sesiones del destino se vacía siempre, para que no
queden sesiones válidas de antes. Tampoco se copian los archivos subidos (media/): esos siguen en
disco y hay que dejarlos en MEDIA_ROOT.

Los mensajes con datos personales muestran la tabla, el campo y la clave primaria, nunca el valor.
"""
import datetime
import importlib
import json
import re
import sqlite3
import time
import uuid
from collections import defaultdict
from decimal import Context, Decimal, InvalidOperation
from pathlib import Path

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import DatabaseError, connections, models, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder
from django.utils.dateparse import parse_datetime, parse_time

# Alias con el que se registra en Django la conexión (solo lectura) al SQLite de origen, para leerlo con el ORM.
ALIAS_ORIGEN = 'origen_sqlite'

# Tablas que NO se copian (ver la explicación arriba).
MODELOS_EXCLUIDOS = (Session,)

LIMITE_EJEMPLOS = 5          # cuántas claves se muestran por cada problema
LIMITE_DIFERENCIAS = 20      # cuántas diferencias se muestran por tabla en la verificación
# Filas por lote al copiar y al verificar (equilibrio entre memoria y cantidad de consultas).
TAMANO_LOTE = 1000

# Rangos de los enteros de PostgreSQL (integer = 4 bytes, bigint = 8, smallint = 2; los «positivos» llevan CHECK >= 0).
_RANGOS = {
    'SmallIntegerField': (-2 ** 15, 2 ** 15 - 1), 'IntegerField': (-2 ** 31, 2 ** 31 - 1), 'BigIntegerField': (-2 ** 63, 2 ** 63 - 1),
    'PositiveSmallIntegerField': (0, 2 ** 15 - 1), 'PositiveIntegerField': (0, 2 ** 31 - 1),
    'PositiveBigIntegerField': (0, 2 ** 63 - 1),
    'SmallAutoField': (1, 2 ** 15 - 1), 'AutoField': (1, 2 ** 31 - 1), 'BigAutoField': (1, 2 ** 63 - 1),
}
# SQLite guarda las fechas como texto: tienen que ser aaaa-mm-dd exacto.
_FECHA = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def tablas_sembradas():
    """Nombres de las tablas que una base recién migrada ya trae con filas (permisos, tipos de contenido, perfiles, motivos)."""
    from employees.models import NoveltyReason
    modelos = (ContentType, Permission, Group, Group.permissions.through, NoveltyReason)
    return {m._meta.db_table for m in modelos}


def _motivos_de_la_migracion():
    """Los motivos de novedad que siembra la migración employees.0024: {(nombre, pide detalle, activo)}."""
    migracion = importlib.import_module('employees.migrations.0024_motivos_novedad')
    return {(nombre, pide_detalle, True) for nombre, pide_detalle in migracion.MOTIVOS}


def sembradas_que_difieren(alias):
    """Tablas sembradas por las migraciones del destino cuyo contenido NO es el que dejan las migraciones (se cargó o cambió algo
    a mano). Se compara el contenido, no la cantidad de filas."""
    from core.perfiles import NOMBRES_PERFILES, permisos_del_perfil
    from employees.models import NoveltyReason
    difieren = []
    modelos_app = [m for config in apps.get_app_configs() for m in config.get_models()]
    tipos = {(m._meta.app_label, m._meta.model_name) for m in modelos_app}
    if tipos != set(ContentType.objects.using(alias).values_list('app_label', 'model')):
        difieren.append(ContentType._meta.db_table)
    permisos = set()
    for m in modelos_app:
        opciones = m._meta
        permisos.update((opciones.app_label, opciones.model_name, f'{accion}_{opciones.model_name}')
                        for accion in opciones.default_permissions)
        permisos.update((opciones.app_label, opciones.model_name, codigo) for codigo, _nombre in opciones.permissions)
    if permisos != set(Permission.objects.using(alias).values_list('content_type__app_label', 'content_type__model', 'codename')):
        difieren.append(Permission._meta.db_table)
    grupos = {g.name: g for g in Group.objects.using(alias).all()}
    if set(grupos) != set(NOMBRES_PERFILES):
        difieren.append(Group._meta.db_table)
    if any({p.pk for p in permisos_del_perfil(nombre, alias)} != set(g.permissions.using(alias).values_list('pk', flat=True))
           for nombre, g in grupos.items() if nombre in NOMBRES_PERFILES):
        difieren.append(Group.permissions.through._meta.db_table)
    if _motivos_de_la_migracion() != set(NoveltyReason.objects.using(alias).values_list('name', 'requires_detail', 'active')):
        difieren.append(NoveltyReason._meta.db_table)
    return difieren


def modelos_a_copiar():
    """Los modelos que se copian, con los «padres» antes que los «hijos» (las claves foráneas quedan ordenadas)."""
    modelos = [m for m in apps.get_models(include_auto_created=True)
               if m._meta.managed and not m._meta.proxy and not m._meta.swapped and m not in MODELOS_EXCLUIDOS]
    modelos.sort(key=lambda m: m._meta.label_lower)
    conjunto, listos, orden = set(modelos), set(), []
    pendientes = list(modelos)
    while pendientes:
        progreso = False
        for m in list(pendientes):
            padres = {f.related_model for f in m._meta.concrete_fields if f.remote_field} & conjunto
            if padres <= listos | {m}:
                orden.append(m)
                listos.add(m)
                pendientes.remove(m)
                progreso = True
        if not progreso:                      # ciclo de claves foráneas: las restricciones son diferibles, el orden da igual
            orden.extend(pendientes)
            break
    return orden


def _campo_base(campo):
    """El campo «de verdad» detrás de una clave foránea (la columna a la que apunta)."""
    while campo.remote_field is not None:
        campo = campo.target_field
    return campo


# ===================================================================================================
# 1. Revisión de los datos del origen
# ===================================================================================================
class Revision:
    """Junta los problemas del origen, agrupados por (tabla, campo, motivo), con unas pocas claves de ejemplo."""

    def __init__(self):
        self.grupos = {}

    def agregar(self, tabla, campo, motivo, pk=None):
        grupo = self.grupos.setdefault((tabla, campo, motivo), {'n': 0, 'ejemplos': []})
        grupo['n'] += 1
        if pk is not None and len(grupo['ejemplos']) < LIMITE_EJEMPLOS:
            grupo['ejemplos'].append(pk)

    def __bool__(self):
        """True si hay problemas (permite `if revision:`)."""
        return bool(self.grupos)

    def total(self):
        """Cantidad total de filas con problemas."""
        return sum(g['n'] for g in self.grupos.values())

    def lineas(self):
        """Genera una línea de texto por grupo de problemas, ordenados por tabla y campo."""
        for (tabla, campo, motivo), g in sorted(self.grupos.items(), key=lambda kv: (kv[0][0], kv[0][1] or '', kv[0][2])):
            donde = f'{tabla}.{campo}' if campo else tabla
            filas = 'fila' if g['n'] == 1 else 'filas'
            texto = f'  - {donde}: {g["n"]} {filas}: {motivo}'
            if g['ejemplos']:
                mas = ', ...' if g['n'] > len(g['ejemplos']) else ''
                texto += f' (clave primaria: {", ".join(str(p) for p in g["ejemplos"])}{mas})'
            yield texto


def _tiene_nul(valor):
    """True si algún texto (en cualquier nivel de un JSON ya leído) lleva un NUL: PostgreSQL no lo admite."""
    if isinstance(valor, str):
        return '\x00' in valor
    if isinstance(valor, dict):
        return any(_tiene_nul(k) or _tiene_nul(v) for k, v in valor.items())
    if isinstance(valor, list):
        return any(_tiene_nul(v) for v in valor)
    return False


def _validador_de(campo):
    """Función valor -> lista de motivos por los que ese valor del SQLite no entraría en PostgreSQL ([] si está bien)."""
    base = _campo_base(campo)
    interno = base.get_internal_type()

    # Cada bloque devuelve una función que mira el valor crudo que dejó SQLite y lista por qué PostgreSQL lo rechazaría.
    # SQLite acepta casi cualquier cosa en cualquier columna, por eso se controla el tipo además del contenido.
    if isinstance(base, (models.CharField, models.TextField, models.FileField)):
        maximo = getattr(base, 'max_length', None)

        def texto(v):
            if not isinstance(v, str):
                return [f'no es un texto (es {type(v).__name__})']
            motivos = []
            if maximo and len(v) > maximo:
                motivos.append(f'texto de más de {maximo} caracteres (PostgreSQL no lo admite; en SQLite no se controlaba)')
            if '\x00' in v:
                motivos.append('contiene el carácter NUL (\\x00), que PostgreSQL no admite en un texto')
            try:
                v.encode('utf-8')
            except UnicodeEncodeError:
                motivos.append('no es UTF-8 válido')
            return motivos
        return texto

    if isinstance(base, models.BooleanField):
        return lambda v: [] if (isinstance(v, int) and v in (0, 1)) else ['no es un booleano (0 o 1)']

    if isinstance(base, models.DateTimeField):
        def fecha_hora(v):
            if not isinstance(v, str):
                return [f'no es una fecha y hora (es {type(v).__name__})']
            try:
                valor = parse_datetime(v)
            except ValueError:
                valor = None
            return [] if valor is not None else ['fecha y hora inválida']
        return fecha_hora

    if isinstance(base, models.DateField):
        def fecha(v):
            if not isinstance(v, str) or not _FECHA.match(v):
                return ['fecha inválida']
            try:
                datetime.date(int(v[:4]), int(v[5:7]), int(v[8:10]))
            except ValueError:
                return ['fecha inexistente']
            return []
        return fecha

    if isinstance(base, models.TimeField):
        def hora(v):
            if not isinstance(v, str):
                return [f'no es una hora (es {type(v).__name__})']
            try:
                valor = parse_time(v)
            except ValueError:
                valor = None
            return [] if valor is not None else ['hora inválida']
        return hora

    if isinstance(base, models.DecimalField):
        lugares, digitos = base.decimal_places, base.max_digits
        contexto = Context(prec=15)

        def decimal(v):
            try:
                d = Decimal(str(v)) if isinstance(v, (int, float, str)) and not isinstance(v, bool) else None
            except InvalidOperation:
                d = None
            if d is None or not d.is_finite():
                return ['no es un número válido']
            d = contexto.create_decimal(d)
            # Cantidad de dígitos de la parte entera; numeric(p,s) admite p-s.
            enteros = d.adjusted() + 1 if d != 0 else 1
            if enteros > digitos - lugares:
                return [f'no entra en numeric({digitos},{lugares})']
            if d != d.quantize(Decimal(1).scaleb(-lugares), context=contexto):
                return [f'tiene más de {lugares} decimales']
            return []
        return decimal

    if isinstance(base, models.UUIDField):
        def identificador(v):
            if not isinstance(v, str):
                return ['no es un UUID']
            try:
                uuid.UUID(v)
            except ValueError:
                return ['UUID inválido']
            return []
        return identificador

    if isinstance(base, models.JSONField):
        def documento(v):
            if not isinstance(v, str):
                return ['no es un JSON (no es texto)']
            try:
                valor = json.loads(v)
            except ValueError:
                return ['JSON inválido']
            motivos = []
            if _tiene_nul(valor):
                motivos.append('el JSON contiene el carácter NUL (\\u0000), que PostgreSQL no admite')
            try:
                json.dumps(valor, allow_nan=False)
            except ValueError:
                motivos.append('el JSON tiene NaN o Infinity, que PostgreSQL no admite')
            if valor is None and not campo.null:
                motivos.append('JSON «null» en una columna obligatoria')
            return motivos
        return documento

    if isinstance(base, models.FloatField):
        return lambda v: [] if isinstance(v, (int, float)) and not isinstance(v, bool) else ['no es un número']

    if isinstance(base, models.IntegerField):         # incluye los AutoField y los Positive*
        minimo, maximo = _RANGOS.get(interno, _RANGOS['IntegerField'])

        def entero(v):
            if not isinstance(v, int) or isinstance(v, bool):
                return [f'no es un número entero (es {type(v).__name__})']
            if v < minimo or v > maximo:
                return [f'entero fuera del rango admitido ({minimo} a {maximo})']
            return []
        return entero

    return lambda v: []        # tipo que no se conoce: lo revisa igual la verificación final


def revisar_origen(origen, modelos, revision=None):
    """Revisa los datos de la base SQLite `origen` (una conexión sqlite3) y devuelve la Revision con lo que no entraría."""
    revision = revision or Revision()
    existentes = {f for (f,) in origen.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for modelo in modelos:
        tabla = modelo._meta.db_table
        if tabla not in existentes:
            revision.agregar(tabla, None, 'la tabla no existe en el origen')
            continue
        campos = list(modelo._meta.concrete_fields)
        columnas_origen = {c[1] for c in origen.execute(f'PRAGMA table_info("{tabla}")')}
        faltan = [f.column for f in campos if f.column not in columnas_origen]
        for columna in faltan:
            revision.agregar(tabla, columna, 'la columna no existe en el origen')
        if faltan:
            continue
        validadores = [(f, _validador_de(f)) for f in campos]
        pk = modelo._meta.pk
        indice_pk = campos.index(pk)
        sql = 'SELECT ' + ', '.join(f'"{f.column}"' for f in campos) + f' FROM "{tabla}"'
        for fila in origen.execute(sql):
            clave = fila[indice_pk]
            for (campo, validar), valor in zip(validadores, fila):
                if valor is None:
                    if not campo.null:
                        revision.agregar(tabla, campo.column, 'valor vacío (NULL) en una columna obligatoria', clave)
                    continue
                for motivo in validar(valor):
                    revision.agregar(tabla, campo.column, motivo, clave)
        _revisar_huerfanas(origen, modelo, revision)
        _revisar_unicos(origen, modelo, revision)
    return revision


def _revisar_huerfanas(origen, modelo, revision):
    """Claves foráneas que apuntan a una fila que no existe (PostgreSQL las rechaza; SQLite no las controla por defecto)."""
    tabla = modelo._meta.db_table
    pk = modelo._meta.pk.column
    for campo in modelo._meta.concrete_fields:
        if not campo.remote_field:
            continue
        padre = campo.related_model._meta.db_table
        destino = campo.target_field.column
        sql = (f'SELECT c."{pk}" FROM "{tabla}" c LEFT JOIN "{padre}" p ON c."{campo.column}" = p."{destino}" '
               f'WHERE c."{campo.column}" IS NOT NULL AND p."{destino}" IS NULL')
        try:
            filas = origen.execute(sql).fetchall()
        except sqlite3.OperationalError:          # falta la tabla padre: ya se informó aparte
            continue
        for (clave,) in filas:
            revision.agregar(tabla, campo.column, f'apunta a una fila que no existe en {padre}', clave)


def _grupos_unicos(modelo):
    """Listas de columnas que tienen que ser únicas (unique=True, unique_together y UniqueConstraint sin condición)."""
    grupos = [[f.column] for f in modelo._meta.concrete_fields if f.unique and not f.primary_key]
    grupos += [[modelo._meta.get_field(n).column for n in conjunto] for conjunto in modelo._meta.unique_together]
    for c in modelo._meta.constraints:
        if isinstance(c, models.UniqueConstraint) and not c.condition and not c.expressions:
            grupos.append([modelo._meta.get_field(n).column for n in c.fields])
    return grupos


def _revisar_unicos(origen, modelo, revision):
    """Valores repetidos en campos únicos (SQLite no siempre los hizo cumplir; PostgreSQL sí). Los NULL no cuentan como repetidos."""
    tabla = modelo._meta.db_table
    for columnas in _grupos_unicos(modelo):
        lista = ', '.join(f'"{c}"' for c in columnas)
        no_nulos = ' AND '.join(f'"{c}" IS NOT NULL' for c in columnas)
        sql = f'SELECT COUNT(*) FROM (SELECT 1 FROM "{tabla}" WHERE {no_nulos} GROUP BY {lista} HAVING COUNT(*) > 1)'
        repetidos = origen.execute(sql).fetchone()[0]
        for _ in range(repetidos):
            revision.agregar(tabla, ' + '.join(columnas), 'valores repetidos en un campo que tiene que ser único')


# ===================================================================================================
# 2. Copia y verificación
# ===================================================================================================
def registrar_conexion_sqlite(alias, nombre):
    """Da de alta en Django una conexión extra a un SQLite (con los valores por defecto que Django completa al arrancar solo
    para las bases de settings.DATABASES). `nombre` es la ruta o una URI de SQLite."""
    connections.settings[alias] = {
        'ENGINE': 'django.db.backends.sqlite3', 'NAME': nombre, 'ATOMIC_REQUESTS': False, 'AUTOCOMMIT': True,
        'CONN_MAX_AGE': 0, 'CONN_HEALTH_CHECKS': False, 'OPTIONS': {}, 'TIME_ZONE': None, 'USER': '', 'PASSWORD': '',
        'HOST': '', 'PORT': '',
        'TEST': {'CHARSET': None, 'COLLATION': None, 'MIGRATE': True, 'MIRROR': None, 'NAME': None},
    }


def quitar_conexion(alias):
    """Cierra y olvida una conexión dada de alta con registrar_conexion_sqlite."""
    if alias in connections.settings:
        try:
            connections[alias].close()
        finally:
            if hasattr(connections._connections, alias):
                delattr(connections._connections, alias)
            del connections.settings[alias]


def _describir(error):
    """Qué rechazó PostgreSQL, sin los valores (el detalle de PostgreSQL suele traer datos de la fila)."""
    diag = getattr(error.__cause__, 'diag', None)
    partes = [type(error).__name__]
    for atributo in ('message_primary', 'table_name', 'column_name', 'constraint_name'):
        valor = getattr(diag, atributo, None)
        if valor and atributo == 'message_primary':
            valor = re.sub(r'"[^"]*"', '"..."', valor)          # los mensajes tipo «valor fuera de rango: "2020-13-45"» traen el dato
        if valor:
            partes.append(f'{atributo}={valor}')
    return ', '.join(partes)


def _nombre(conexion, tabla):
    """Nombre de tabla o columna entre comillas según el motor (para armar SQL a mano)."""
    return conexion.ops.quote_name(tabla)


def _columna_pk(modelo):
    """Atributo de la clave primaria del modelo (para una FK-pk es el *_id)."""
    return modelo._meta.pk.attname


def copiar_modelo(modelo, alias_origen, destino):
    """Copia todas las filas de un modelo con sus claves primarias. Devuelve la cantidad de filas copiadas.

    Se lee con el ORM (así cada valor llega ya convertido: fechas, decimales, JSON, UUID) y se escribe con SQL directo: con
    bulk_create los campos auto_now / auto_now_add volverían a poner la fecha de hoy y la copia no sería fiel.
    """
    from psycopg2.extras import execute_values
    campos = list(modelo._meta.concrete_fields)
    atributos = [f.attname for f in campos]
    sql = (f'INSERT INTO {_nombre(destino, modelo._meta.db_table)} (' + ', '.join(_nombre(destino, f.column) for f in campos)
           + ') VALUES %s')
    consulta = modelo._base_manager.using(alias_origen).order_by('pk').values_list(*atributos)
    total = 0
    lote = []
    with destino.cursor() as cursor:
        for fila in consulta.iterator(chunk_size=2000):
            lote.append(tuple(f.get_db_prep_save(v, connection=destino) for f, v in zip(campos, fila)))
            if len(lote) >= TAMANO_LOTE:
                execute_values(cursor.cursor, sql, lote, page_size=TAMANO_LOTE)
                total += len(lote)
                lote = []
        if lote:
            execute_values(cursor.cursor, sql, lote, page_size=TAMANO_LOTE)
            total += len(lote)
    return total


def verificar_modelo(modelo, alias_origen, alias_destino):
    """Compara fila por fila y campo por campo origen y destino. Devuelve (filas en el origen, filas en el destino, diferencias)."""
    atributos = [f.attname for f in modelo._meta.concrete_fields]
    indice_pk = atributos.index(_columna_pk(modelo))
    en_origen = modelo._base_manager.using(alias_origen).count()
    en_destino = modelo._base_manager.using(alias_destino).count()
    diferencias = []
    if en_origen != en_destino:
        diferencias.append(f'la cantidad de filas no coincide: origen {en_origen}, destino {en_destino}')
    origen = modelo._base_manager.using(alias_origen).order_by('pk').values_list(*atributos).iterator(chunk_size=1000)
    lote = []

    def comparar(lote):
        claves = [fila[indice_pk] for fila in lote]
        copiadas = {fila[indice_pk]: fila for fila in
                    modelo._base_manager.using(alias_destino).filter(pk__in=claves).values_list(*atributos)}
        for fila in lote:
            clave = fila[indice_pk]
            otra = copiadas.get(clave)
            if otra is None:
                diferencias.append(f'pk={clave}: la fila no está en el destino')
            elif otra != fila:
                campos = [a for a, x, y in zip(atributos, fila, otra) if x != y]
                diferencias.append(f'pk={clave}: difieren los campos {", ".join(campos)}')

    for fila in origen:
        lote.append(fila)
        if len(lote) >= TAMANO_LOTE:
            comparar(lote)
            lote = []
    if lote:
        comparar(lote)
    return en_origen, en_destino, diferencias


class Command(BaseCommand):
    help = ('Copia todos los datos de una base SQLite (db.sqlite3) a la base PostgreSQL configurada (DATABASE_URL), conservando '
            'todas las claves primarias, y verifica que la copia sea idéntica. Ver el texto de employees/management/commands/'
            'migrar_a_postgres.py.')

    def add_arguments(self, parser):
        parser.add_argument('sqlite', metavar='ruta_sqlite', help='Ruta del db.sqlite3 de origen (solo se lee, no se modifica).')
        parser.add_argument('--vaciar', action='store_true',
                            help='Si la base destino ya tiene datos, los borra antes de copiar (todas las tablas copiadas).')
        parser.add_argument('--solo-revisar', action='store_true',
                            help='Hace todos los controles previos (migraciones, datos del origen, destino vacío) y termina sin escribir nada.')

    # ------------------------------------------------------------------------------------------ flujo principal
    def handle(self, *args, **opciones):
        destino = connections['default']
        if destino.vendor != 'postgresql':
            raise CommandError('La base de destino (DATABASE_URL) no es PostgreSQL: este comando solo copia de SQLite a PostgreSQL.')
        ruta = Path(opciones['sqlite'])
        if not ruta.is_file():
            raise CommandError(f'No existe el archivo de origen: {ruta}')
        ruta = ruta.resolve()
        inicio = time.monotonic()
        modelos = modelos_a_copiar()

        origen = self._abrir_origen(ruta)
        try:
            self._controlar_origen(origen)
            self._controlar_migraciones(origen, destino)
            self._controlar_tablas(modelos, destino)
            self._avisar_tablas_sin_copiar(origen, modelos)
            self.stdout.write('Revisando los datos del origen...')
            revision = revisar_origen(origen, modelos)
            if revision:
                self.stderr.write(self.style.ERROR(
                    f'Hay {revision.total()} problema(s) en los datos del origen que impiden copiarlos a PostgreSQL. '
                    'No se copió nada. Corregilos (en el sistema o en la copia del db.sqlite3) y volvé a correr el comando:'))
                for linea in revision.lineas():
                    self.stderr.write(linea)
                raise CommandError('Los datos del origen no entran en PostgreSQL (ver la lista de arriba).')
            self.stdout.write(self.style.SUCCESS('  Los datos del origen entran en PostgreSQL.'))
            if not opciones['vaciar']:
                self._controlar_destino_vacio(modelos, destino)
                self._controlar_sembradas(destino)
            if opciones['solo_revisar']:
                self.stdout.write(self.style.SUCCESS('Controles previos correctos. No se escribió nada (--solo-revisar).'))
                return
        finally:
            origen.close()

        # Fin de los controles: desde acá se escribe en el destino.
        self._registrar_alias_origen(ruta)
        try:
            resultados = self._copiar(modelos, destino, vaciar=opciones['vaciar'])
        finally:
            quitar_conexion(ALIAS_ORIGEN)
        ContentType.objects.clear_cache()

        with destino.cursor() as cursor:
            cursor.execute('ANALYZE')          # estadísticas para el planificador de consultas (no puede ir dentro de la transacción)
        self.stdout.write(self.style.SUCCESS(
            f'Listo: {sum(r[1] for r in resultados)} filas en {len(resultados)} tablas copiadas y verificadas en '
            f'{time.monotonic() - inicio:.1f} s. Las sesiones no se copian: todas las personas tienen que iniciar sesión de nuevo.'))

    # ------------------------------------------------------------------------------------------ controles
    def _abrir_origen(self, ruta):
        """Abre el SQLite en solo lectura. Los textos mal codificados no cortan la lectura: se informan en la revisión."""
        try:
            origen = sqlite3.connect(f'{ruta.as_uri()}?mode=ro', uri=True)
            origen.text_factory = lambda b: b.decode('utf-8', errors='surrogateescape')    # un texto roto se informa, no corta
            origen.execute('SELECT 1 FROM sqlite_master LIMIT 1')
        except sqlite3.DatabaseError as error:
            raise CommandError(f'El archivo de origen no es una base SQLite que se pueda leer: {error}')
        return origen

    def _controlar_origen(self, origen):
        """Chequeo de integridad de SQLite; si el archivo está dañado no se sigue."""
        resultado = [f for (f,) in origen.execute('PRAGMA quick_check')]
        if resultado != ['ok']:
            raise CommandError('La base de origen está dañada (PRAGMA quick_check): ' + '; '.join(resultado[:5]))

    def _controlar_migraciones(self, origen, destino):
        """El origen y el destino tienen que tener aplicadas exactamente las mismas migraciones, y todas las del código."""
        try:
            en_origen = set(origen.execute('SELECT app, name FROM django_migrations'))
        except sqlite3.OperationalError:
            raise CommandError('El origen no tiene la tabla django_migrations: no parece una base de este sistema.')
        en_destino = set(MigrationRecorder(destino).applied_migrations())
        ejecutor = MigrationExecutor(destino)
        pendientes = ejecutor.migration_plan(ejecutor.loader.graph.leaf_nodes())
        if pendientes:
            raise CommandError('La base PostgreSQL de destino no está migrada del todo (faltan: '
                               + ', '.join(f'{m.app_label}.{m.name}' for m, _ in pendientes[:5])
                               + '). Corré primero: python manage.py migrate')
        if en_origen != en_destino:
            solo_origen = sorted(f'{a}.{n}' for a, n in en_origen - en_destino)
            solo_destino = sorted(f'{a}.{n}' for a, n in en_destino - en_origen)
            lineas = ['Las migraciones aplicadas en el origen y en el destino no coinciden.']
            if solo_origen:
                lineas.append('  Solo en el origen: ' + ', '.join(solo_origen))
            if solo_destino:
                lineas.append('  Solo en el destino: ' + ', '.join(solo_destino))
                lineas.append('  El db.sqlite3 está desactualizado: hacé una COPIA y migrala con esta misma versión del sistema '
                              '(python manage.py migrate, con DATABASE_URL apuntando a la copia) antes de pasarla a PostgreSQL.')
            raise CommandError('\n'.join(lineas))
        self.stdout.write(f'Migraciones: origen y destino coinciden ({len(en_destino)} aplicadas).')

    def _controlar_tablas(self, modelos, destino):
        """Que el destino tenga todas las tablas (es decir, que se haya corrido `migrate`)."""
        existentes = set(destino.introspection.table_names())
        faltan = sorted(m._meta.db_table for m in modelos if m._meta.db_table not in existentes)
        if faltan:
            raise CommandError('Faltan tablas en la base PostgreSQL de destino: ' + ', '.join(faltan))

    def _avisar_tablas_sin_copiar(self, origen, modelos):
        """Tablas del origen que este comando no copia (además de las sesiones y los datos internos de SQLite y de Django)."""
        conocidas = {m._meta.db_table for m in modelos} | {m._meta.db_table for m in MODELOS_EXCLUIDOS} | {
            'django_migrations', 'sqlite_sequence'}
        otras = sorted(t for (t,) in origen.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                       if t not in conocidas and not t.startswith('sqlite_'))
        if otras:
            self.stdout.write(self.style.WARNING('Aviso: estas tablas del origen no corresponden a ningún modelo y no se copian: '
                                                 + ', '.join(otras)))

    def _controlar_sembradas(self, destino):
        """Sin --vaciar, se niega si las tablas que cargan las migraciones fueron tocadas a mano (se perderían al reemplazarlas)."""
        difieren = sembradas_que_difieren(destino.alias)
        if difieren:
            raise CommandError(
                'En la base PostgreSQL de destino estas tablas, que cargan las migraciones, tienen un contenido distinto del que dejan '
                'las migraciones (alguien cargó o cambió algo a mano): ' + ', '.join(sorted(difieren))
                + '. No se copió nada, para no perderlo sin aviso. Si querés reemplazarlas por las del origen, corré el comando de nuevo '
                'con --vaciar.')

    def _controlar_destino_vacio(self, modelos, destino):
        """Sin --vaciar, se niega si alguna tabla del destino (salvo las sembradas por las migraciones) ya tiene filas."""
        sembradas = tablas_sembradas()
        con_datos = []
        with destino.cursor() as cursor:
            for m in modelos:
                tabla = m._meta.db_table
                if tabla in sembradas:
                    continue
                cursor.execute(f'SELECT EXISTS (SELECT 1 FROM {_nombre(destino, tabla)})')
                if cursor.fetchone()[0]:
                    con_datos.append(tabla)
        if con_datos:
            raise CommandError(
                'La base PostgreSQL de destino ya tiene datos (tablas: ' + ', '.join(con_datos[:8])
                + (', ...' if len(con_datos) > 8 else '')
                + '). No se copió nada. Si querés reemplazarlos por los del origen, corré el comando de nuevo con --vaciar '
                '(borra todo lo que hay en esas tablas).')

    # ------------------------------------------------------------------------------------------ copia
    def _registrar_alias_origen(self, ruta):
        """Da de alta una conexión de Django al SQLite de origen (solo lectura) para leerlo con el ORM."""
        registrar_conexion_sqlite(ALIAS_ORIGEN, f'{ruta.as_uri()}?mode=ro')

    def _copiar(self, modelos, destino, vaciar):
        """Corre la copia y traduce un rechazo de PostgreSQL a un error legible (sin valores); la transacción ya se revirtió."""
        try:
            return self._copiar_en_una_transaccion(modelos, destino, vaciar)
        except DatabaseError as error:
            raise CommandError(f'PostgreSQL rechazó los datos y se revirtió todo, no se copió nada: {_describir(error)}')

    def _copiar_en_una_transaccion(self, modelos, destino, vaciar):
        """Todo o nada: bloquea las tablas, las vacía, copia, reinicia secuencias y verifica, dentro de una sola transacción.

        Si la verificación encuentra diferencias se lanza un error y se revierte todo. Devuelve [(tabla, filas origen, filas destino, diferencias)].
        """
        resultados = []
        diferencias_total = 0
        with transaction.atomic(using=destino.alias):
            tablas = [m._meta.db_table for m in modelos] + [Session._meta.db_table]     # las sesiones se vacían, no se copian
            with destino.cursor() as cursor:
                # Nadie puede escribir mientras dura la copia, y los controles de «destino sin datos» se repiten con todo bloqueado.
                cursor.execute('LOCK TABLE ' + ', '.join(_nombre(destino, t) for t in tablas) + ' IN ACCESS EXCLUSIVE MODE')
            if not vaciar:
                self._controlar_destino_vacio(modelos, destino)
                self._controlar_sembradas(destino)
                self.stdout.write('Tablas que cargan las migraciones y se reemplazan por las del origen (estaban como las dejan las '
                                  'migraciones): ' + ', '.join(sorted(tablas_sembradas())))
            self.stdout.write(f'{"Vaciando" if vaciar else "Reemplazando"} {len(tablas)} tablas del destino (incluida la de sesiones)...')
            with destino.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')      # TRUNCATE no se puede con controles de claves pendientes
                for sql in destino.ops.sql_flush(no_style(), tablas, reset_sequences=True):
                    cursor.execute(sql)
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
            self.stdout.write('Copiando...')
            for modelo in modelos:
                t0 = time.monotonic()
                n = copiar_modelo(modelo, ALIAS_ORIGEN, destino)
                self.stdout.write(f'  {modelo._meta.db_table}: {n} filas ({time.monotonic() - t0:.1f} s)')
            self._reiniciar_secuencias(modelos, destino)
            with destino.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')      # controla ahora las claves foráneas, no recién al confirmar
                cursor.execute('SET CONSTRAINTS ALL DEFERRED')
            self.stdout.write('Verificando fila por fila...')
            for modelo in modelos:
                en_origen, en_destino, diferencias = verificar_modelo(modelo, ALIAS_ORIGEN, destino.alias)
                resultados.append((modelo._meta.db_table, en_origen, en_destino, diferencias))
                diferencias_total += len(diferencias)
            self._imprimir_resumen(resultados)
            if diferencias_total:
                raise CommandError(f'La verificación encontró {diferencias_total} diferencia(s): se revirtió todo, no se copió nada.')
        return resultados

    def _reiniciar_secuencias(self, modelos, destino):
        """Equivalente a `sqlsequencereset`: que el próximo id que se asigne sea mayor que el mayor copiado."""
        with destino.cursor() as cursor:
            for sql in destino.ops.sequence_reset_sql(no_style(), modelos):
                cursor.execute(sql)

    def _imprimir_resumen(self, resultados):
        """Tabla final con filas de origen y destino por tabla y el detalle (acotado) de las diferencias."""
        ancho = max(len(r[0]) for r in resultados)
        self.stdout.write('')
        self.stdout.write(f'{"Tabla".ljust(ancho)}  {"Origen":>8}  {"Destino":>8}  Verificación')
        for tabla, en_origen, en_destino, diferencias in resultados:
            estado = 'OK' if not diferencias else f'{len(diferencias)} diferencia(s)'
            linea = f'{tabla.ljust(ancho)}  {en_origen:>8}  {en_destino:>8}  {estado}'
            self.stdout.write(linea if not diferencias else self.style.ERROR(linea))
        self.stdout.write(f'{"TOTAL".ljust(ancho)}  {sum(r[1] for r in resultados):>8}  {sum(r[2] for r in resultados):>8}')
        for tabla, _o, _d, diferencias in resultados:
            for texto in diferencias[:LIMITE_DIFERENCIAS]:
                self.stderr.write(f'  {tabla}: {texto}')
            if len(diferencias) > LIMITE_DIFERENCIAS:
                self.stderr.write(f'  {tabla}: ... y {len(diferencias) - LIMITE_DIFERENCIAS} más')
