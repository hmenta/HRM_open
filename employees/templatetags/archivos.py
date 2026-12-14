"""Filtros para mostrar nombres de archivo en lugar chico (las píldoras de comprobantes de las tablas)."""
from pathlib import PurePath

from django import template

register = template.Library()


@register.filter
def nombre_corto(nombre, largo=17):
    """Acorta un nombre de archivo por el medio, sin la extensión: «419_A…026_11_20_A».

    Se corta por el medio y no por el final porque los escaneos suelen empezar igual (legajo y apellido)
    y lo que los distingue (la fecha, la hoja A o B) está al final. El nombre completo va en el title.
    """
    base = PurePath(str(nombre or '')).stem or str(nombre or '')
    largo = int(largo)
    if len(base) <= largo:
        return base
    cabeza = max(largo // 3, 1)
    return f'{base[:cabeza]}…{base[-(largo - cabeza - 1):]}'
