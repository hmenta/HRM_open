"""Filtro de plantillas para mostrar montos en pesos («$ 1.234.567»). Solo se usa en pantallas con ver_compensaciones."""
from django import template

from compensaciones.calculos import formato_pesos

register = template.Library()


@register.filter
def pesos(valor):
    """«$ 1.234.567» sin decimales y con punto de miles; vacío si no hay valor."""
    return formato_pesos(valor)
