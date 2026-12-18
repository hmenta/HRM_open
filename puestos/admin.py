"""Administrador de Django para Puestos.

Se registran SOLO los modelos que no tienen datos confidenciales. A propósito NO se registran `Factor` ni `FactorNivel` (guardan
ponderaciones y puntos) ni nada de `compensaciones`: eso se ve y se edita únicamente desde Compensaciones con sus permisos propios.
En el puesto se oculta `puntos_referencia` (los puntos del ranking) y ningún listado muestra puntos, grados ni montos.
"""
from django.contrib import admin

from .models import Competencia, EvaluacionCompetencia, Puesto, PuestoAsignado, PuestoCompetencia, PuestoFuncion


class PuestoFuncionInline(admin.TabularInline):
    model = PuestoFuncion
    extra = 0


class PuestoCompetenciaInline(admin.TabularInline):
    model = PuestoCompetencia
    extra = 0


@admin.register(Puesto)
class PuestoAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'area', 'departamento', 'categoria_convenio', 'estado', 'fecha_relevamiento')
    list_filter = ('estado', 'area')
    search_fields = ('nombre', 'area', 'departamento')
    inlines = (PuestoFuncionInline, PuestoCompetenciaInline)
    exclude = ('puntos_referencia',)      # confidencial: solo con ver_compensaciones, desde las pantallas de Puestos


@admin.register(Competencia)
class CompetenciaAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'grupo', 'orden')
    list_filter = ('grupo',)
    search_fields = ('nombre', 'definicion')


@admin.register(PuestoAsignado)
class PuestoAsignadoAdmin(admin.ModelAdmin):
    list_display = ('employee', 'puesto', 'desde', 'actualizado')
    search_fields = ('employee__last_name', 'employee__first_name', 'puesto__nombre')
    autocomplete_fields = ('employee',)
    raw_id_fields = ('puesto',)


@admin.register(EvaluacionCompetencia)
class EvaluacionCompetenciaAdmin(admin.ModelAdmin):
    list_display = ('employee', 'puesto', 'factor', 'competencia', 'estado', 'actualizado')
    list_filter = ('estado',)
    raw_id_fields = ('employee', 'puesto')
