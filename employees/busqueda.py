"""Búsqueda que no distingue mayúsculas ni tildes: «martin» encuentra a «Martín», «munoz» a «Muñoz».

SQLite solo ignora las mayúsculas de las letras ASCII (LIKE), así que «Martín» no coincidía con «martin». Acá se define
una función SIN_TILDES en la base y la transformación `__sin_tildes` de Django, para usarla así:

    Employee.objects.filter(first_name__sin_tildes__contains=sin_tildes('martin'))

El texto buscado y el de la base pasan por la misma función, de modo que se comparan «martin» con «martin».

La función existe en las dos bases con el mismo resultado que `sin_tildes()` de Python:
  * SQLite: se registra en cada conexión nueva (señal connection_created, ver `registrar_en_sqlite`).
  * PostgreSQL: la crea la migración `employees.0025_sin_tildes_postgresql` (usa `normalize(..., NFKD)`, que viene con
    PostgreSQL 13 o más y exige que la base sea UTF8). Si esa migración no se aplicó, la búsqueda falla con un error claro
    («function sin_tildes does not exist») en lugar de devolver resultados distintos sin avisar.

Diferencia conocida entre la función SQL de PostgreSQL y la de Python: para unos 1 200 puntos de código el resultado no
coincide, ninguno latino ni griego (marcas combinables de hebreo, árabe, devanagari, tailandés, U+3099 y U+FF9E; algunas
letras del cheroqui y del cirílico extendido, donde glibc y Python no pasan igual a minúscula). No afecta a nombres y apellidos.
"""
import re
import unicodedata

from django.db.models import CharField, Func, TextField, Transform

_ESPACIOS = re.compile(r'\s+')


def sin_tildes(texto):
    """Minúsculas y sin tildes ni diéresis: 'Núñez' -> 'nunez' (la ñ pasa a n). None queda como None."""
    if texto is None:
        return None
    descompuesto = unicodedata.normalize('NFKD', str(texto))
    sin_marcas = ''.join(c for c in descompuesto if not unicodedata.combining(c))
    return _ESPACIOS.sub(' ', sin_marcas.casefold()).strip()


def palabras_de_busqueda(texto):
    """Las palabras de lo que se escribió en un buscador, ya normalizadas. Las comas y los puntos y coma cuentan como
    espacio (así «Pérez, Ana» se busca como «perez ana»)."""
    # PostgreSQL no admite el carácter NUL en un texto (SQLite sí): se descarta, como cualquier otro carácter de control.
    palabras = (sin_tildes(p) for p in re.split(r'[\s,;]+', (texto or '').replace('\x00', '')))
    return [p for p in palabras if p]


class SinTildes(Transform):
    """Transformación `__sin_tildes`: aplica la función SQL SIN_TILDES a la columna antes de comparar."""
    lookup_name = 'sin_tildes'
    function = 'SIN_TILDES'


class SinTildesOrden(SinTildes):
    """Para ordenar: lo mismo que SinTildes, pero en PostgreSQL compara byte a byte (COLLATE "C") como SQLite.

    Sin esto PostgreSQL ordenaría según el idioma de la base (en_US ignora espacios y signos al comparar: «De la Cruz»
    quedaría después de «Delgado»), y el listado de legajos saldría en otro orden que con SQLite.
    """

    def as_postgresql(self, compiler, connection, **extra):
        sql, params = super().as_sql(compiler, connection, **extra)
        return f'({sql} COLLATE "C")', params


class Binario(Func):
    """Para ordenar un texto tal cual, byte a byte, en las dos bases (en PostgreSQL agrega COLLATE "C"; ver SinTildesOrden)."""
    template = '%(expressions)s'
    output_field = CharField()

    def as_postgresql(self, compiler, connection, **extra):
        sql, params = super().as_sql(compiler, connection, **extra)
        return f'({sql} COLLATE "C")', params


CharField.register_lookup(SinTildes)
TextField.register_lookup(SinTildes)


def registrar_en_sqlite(sender=None, connection=None, **kwargs):
    """Cada conexión nueva a SQLite conoce la función SIN_TILDES (señal connection_created)."""
    if connection is not None and connection.vendor == 'sqlite':
        connection.connection.create_function('SIN_TILDES', 1, sin_tildes, deterministic=True)
