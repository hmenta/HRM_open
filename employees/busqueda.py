"""Búsqueda que no distingue mayúsculas ni tildes: «martin» encuentra a «Martín», «munoz» a «Muñoz».

SQLite solo ignora las mayúsculas de las letras ASCII (LIKE), así que «Martín» no coincidía con «martin». Acá se registra
en SQLite una función SIN_TILDES y la transformación `__sin_tildes` de Django, para usarla así:

    Employee.objects.filter(first_name__sin_tildes__contains=sin_tildes('martin'))

El texto buscado y el de la base pasan por la misma función, de modo que se comparan «martin» con «martin».
En otra base de datos (PostgreSQL) la transformación queda en LOWER(): ignora mayúsculas pero no tildes.
"""
import re
import unicodedata

from django.db.models import CharField, TextField, Transform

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
    palabras = (sin_tildes(p) for p in re.split(r'[\s,;]+', texto or ''))
    return [p for p in palabras if p]


class SinTildes(Transform):
    lookup_name = 'sin_tildes'
    function = 'SIN_TILDES'

    def as_sql(self, compiler, connection):
        if connection.vendor == 'sqlite':
            return super().as_sql(compiler, connection)
        sql, params = compiler.compile(self.lhs)       # otras bases: al menos ignora las mayúsculas
        return f'LOWER({sql})', params


CharField.register_lookup(SinTildes)
TextField.register_lookup(SinTildes)


def registrar_en_sqlite(sender=None, connection=None, **kwargs):
    """Cada conexión nueva a SQLite conoce la función SIN_TILDES (señal connection_created)."""
    if connection is not None and connection.vendor == 'sqlite':
        connection.connection.create_function('SIN_TILDES', 1, sin_tildes, deterministic=True)
