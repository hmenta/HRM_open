"""Administrador de Django para Puestos.

Se registran SOLO los modelos que no tienen datos confidenciales. A propósito NO se registran `Factor` ni `FactorNivel` (guardan
ponderaciones y puntos) ni nada de `compensaciones`: eso se ve y se edita únicamente desde Compensaciones con sus permisos propios.
En el puesto se oculta `puntos_referencia` (los puntos del ranking) y ningún listado muestra puntos, grados ni montos.
"""
from django.contrib import admin

from .asignacion import asignar, borrar_puesto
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

    def delete_model(self, request, obj):
        borrar_puesto(obj, request.user)

    def delete_queryset(self, request, queryset):
        for puesto in queryset:
            borrar_puesto(puesto, request.user)


@admin.register(Competencia)
class CompetenciaAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'grupo', 'orden')
    list_filter = ('grupo',)
    search_fields = ('nombre', 'definicion')


@admin.register(PuestoAsignado)
class PuestoAsignadoAdmin(admin.ModelAdmin):
    """Guarda y borra con `asignar`, así lo que se haga acá también queda en el historial del legajo."""
    list_display = ('employee', 'puesto', 'desde', 'actualizado')
    search_fields = ('employee__last_name', 'employee__first_name', 'puesto__nombre')
    autocomplete_fields = ('employee',)
    raw_id_fields = ('puesto',)
    readonly_fields = ('actualizado_por',)

    def get_readonly_fields(self, request, obj=None):
        return ('employee', *self.readonly_fields) if obj else self.readonly_fields      # no se pasa un puesto de una persona a otra

    def save_model(self, request, obj, form, change):
        asignar(obj.employee, obj.puesto, obj.desde, request.user, 'Administración')
        obj.pk = obj.employee.puesto_asignado.pk

    def delete_model(self, request, obj):
        asignar(obj.employee, None, usuario=request.user, origen='Administración')

    def delete_queryset(self, request, queryset):
        for asignado in queryset.select_related('employee'):
            self.delete_model(request, asignado)


@admin.register(EvaluacionCompetencia)
class EvaluacionCompetenciaAdmin(admin.ModelAdmin):
    list_display = ('employee', 'puesto', 'factor', 'competencia', 'estado', 'actualizado')
    list_filter = ('estado',)
    raw_id_fields = ('employee', 'puesto')
