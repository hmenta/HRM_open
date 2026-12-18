"""Modelos de Compensaciones: parámetros de la matriz salarial, grados y bitácora de cambios. TODO CONFIDENCIAL.

Los números reales no están en el código ni en las migraciones: se cargan con `manage.py importar_puestos --matriz ...` o se
escriben desde la pantalla de Compensaciones. Sin permisos estándar de modelo (`default_permissions = ()`): el acceso lo definen
solo `ver_compensaciones` y `editar_compensaciones` (ver compensaciones/permisos.py). Ningún modelo de esta app va al /admin/.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models


class ParametrosCompensacion(models.Model):
    """Parámetros generales de la matriz (una sola fila: usá `ParametrosCompensacion.actual()`).

    Acá viven los dos permisos propios del módulo (cuelgan de este modelo porque Django los asocia a un modelo).
    """
    amplitud = models.DecimalField('Amplitud', max_digits=6, decimal_places=4, default=Decimal('0'),
                                   help_text='0,30 = el máximo de un grado es 30 % mayor que su mínimo.')
    progresion = models.DecimalField('Progresión', max_digits=6, decimal_places=4, default=Decimal('0'),
                                     help_text='0,22 = el máximo de cada grado es 22 % mayor que el del grado anterior.')
    vigencia = models.DateField('Vigencia', null=True, blank=True)
    puntos_totales = models.DecimalField('Puntos totales de la matriz', max_digits=8, decimal_places=2, default=Decimal('0'))

    class Meta:
        verbose_name = 'parámetros de compensación'
        verbose_name_plural = 'parámetros de compensación'
        default_permissions = ()
        permissions = [
            ('ver_compensaciones', 'Puede ver compensaciones (puntos, grados y valores salariales)'),
            ('editar_compensaciones', 'Puede editar compensaciones (puntos, grados y valores salariales)'),
        ]

    def __str__(self):
        return 'Parámetros de compensación'

    @classmethod
    def actual(cls):
        """La única fila de parámetros (se crea vacía si todavía no existe)."""
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class GradoSalarial(models.Model):
    """Un grado de la matriz salarial: rango de puntos, categorías, flujo de carrera y valores (mínimo, percentiles y máximo)."""
    numero = models.PositiveSmallIntegerField('Grado', unique=True)
    puntos_min = models.DecimalField('Puntos desde', max_digits=8, decimal_places=2, default=Decimal('0'))
    puntos_max = models.DecimalField('Puntos hasta', max_digits=8, decimal_places=2, default=Decimal('0'))
    categorias = models.CharField('Categorías', max_length=200, blank=True)
    flujo_carrera = models.CharField('Flujo de carrera', max_length=250, blank=True)
    minimo = models.DecimalField('Mínimo', max_digits=14, decimal_places=2, default=Decimal('0'))
    p25 = models.DecimalField('Percentil 25', max_digits=14, decimal_places=2, default=Decimal('0'))
    p50 = models.DecimalField('Percentil 50', max_digits=14, decimal_places=2, default=Decimal('0'))
    p75 = models.DecimalField('Percentil 75', max_digits=14, decimal_places=2, default=Decimal('0'))
    maximo = models.DecimalField('Máximo', max_digits=14, decimal_places=2, default=Decimal('0'))

    class Meta:
        verbose_name = 'grado salarial'
        verbose_name_plural = 'grados salariales'
        ordering = ('numero',)
        default_permissions = ()

    def __str__(self):
        return f'Grado {self.numero}'


class CambioCompensacion(models.Model):
    """Bitácora: una fila por cada edición de compensaciones o de la matriz de factores (qué cambió, con viejo → nuevo)."""
    fecha = models.DateTimeField('Fecha', auto_now_add=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='Usuario', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')
    descripcion = models.TextField('Descripción')

    class Meta:
        verbose_name = 'cambio de compensación'
        verbose_name_plural = 'cambios de compensación'
        ordering = ('-fecha', '-id')
        default_permissions = ()

    def __str__(self):
        return f'{self.fecha:%d/%m/%Y %H:%M} - {self.descripcion[:60]}'
