from django.db import migrations

# Misma cuenta que employees.busqueda.sin_tildes() de Python (NFKD, sacar las marcas de acento, pasar a minúsculas con
# las mismas excepciones que casefold, juntar los espacios y recortar). Se usa normalize() de PostgreSQL (13 o más) y no la
# extensión unaccent: unaccent también «traduce» letras que no se descomponen (đ, ø, ł...) y entonces el texto de la
# base y el que se escribe en el buscador (que pasa por Python) dejarían de coincidir.
#   * [̀-ͯ ...]: los bloques de marcas combinables (acentos, diéresis, tilde de la ñ, etc.).
#   * ß -> ss y ς -> σ: lo único que casefold() hace distinto de lower() en letras de nombres propios.
#   * Espacios: \s de PostgreSQL más los controles \x1c-\x1f y \x85, que Python también toma como espacio.
#
# Diferencia conocida con la función de Python: barriendo todos los puntos de código, unos 1 200 dan distinto, ninguno latino
# ni griego. Son marcas combinables de escrituras no latinas (hebreo, árabe, devanagari, tailandés, U+3099 y U+FF9E, que
# Python quita y esta función no), algunas letras del cheroqui y del cirílico extendido (la mayúscula/minúscula de glibc
# difiere de la de Python). Es irrelevante para nombres y apellidos de acá; los textos latinos y griegos coinciden.
CREAR_FUNCION = r"""
CREATE OR REPLACE FUNCTION sin_tildes(texto text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$
    SELECT btrim(
        regexp_replace(
            replace(
                translate(
                    lower(regexp_replace(normalize(texto, NFKD),
                                         '[̀-ͯ᪰-᫿᷀-᷿⃐-⃿︠-︯]', '', 'g')),
                    'ς', 'σ'),
                'ß', 'ss'),
            '[\s\x1c-\x1f\u0085]+', ' ', 'g'),
        ' ')
$$;
"""

BORRAR_FUNCION = "DROP FUNCTION IF EXISTS sin_tildes(text);"


def crear(apps, schema_editor):
    """Solo en PostgreSQL: en SQLite la función SIN_TILDES se registra en cada conexión (employees/busqueda.py)."""
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(CREAR_FUNCION, params=None)


def borrar(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute(BORRAR_FUNCION, params=None)


class Migration(migrations.Migration):
    """Crea en PostgreSQL la función sin_tildes() que usa el buscador (búsqueda sin tildes ni mayúsculas)."""

    dependencies = [
        ('employees', '0024_motivos_novedad'),
    ]

    operations = [
        migrations.RunPython(crear, borrar),
    ]
