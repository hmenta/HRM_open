"""Administrador de Django (/admin) para los modelos de «employees».

Es la vía para tareas que no tienen pantalla propia: mantener catálogos (áreas, sectores, obras sociales, tipos y motivos de
novedad, feriados), corregir datos sueltos y consultar el registro de importaciones. El uso diario (legajos, novedades,
certificados) se hace desde las pantallas del sistema, no desde acá.

Dos cuidados de seguridad que se repiten:
  * Los datos reservados (sueldo, banco, salud) y las columnas del sistema anterior solo se muestran con el permiso
    employees.view_sensitive.
  * Los recibos de sueldo solo se ven con employees.view_payslips, además del permiso normal del admin.
"""
import re

from django.contrib import admin, messages
from django.db.models import Count
from django.utils.html import format_html

from . import certificados
from .forms import CAMPOS_SENSIBLES, PERMISO_SENSIBLES
from .models import (AbsenceCertificate, AbsenceCertificateDocument, Area, AttendanceDocument, AttendanceRecord,
                     CaseEntry, CollectiveAgreement, CompanySettings, Employee, EmployeeCase, EmployeeCertification,
                     EmployeeDegree, EmployeeDocument, EmployeeLanguage, EmploymentPeriod, ExpenseBatch, ExpenseReport, FamilyMember,
                     Holiday, ImportJob, LeaveType, NoveltyReason, PaySlip, PositionHistory, Sector, SocialWork, TerminationReasonCatalog)

# Permiso que además del normal de Django hace falta para ver o tocar recibos en el admin.
PERMISO_RECIBOS = 'employees.view_payslips'


# =========================================================================
# LEGAJO (con su familia, formación e historial como filas dentro del mismo legajo)
# =========================================================================
# Los «Inline» muestran los modelos relacionados como filas dentro de la pantalla del legajo (extra = 0: sin filas vacías de más).
class FamilyMemberInline(admin.TabularInline):
    model = FamilyMember
    extra = 0
    verbose_name_plural = 'Grupo familiar'


class EmployeeLanguageInline(admin.TabularInline):
    model = EmployeeLanguage
    extra = 0


class EmployeeDegreeInline(admin.TabularInline):
    model = EmployeeDegree
    extra = 0


class EmployeeCertificationInline(admin.TabularInline):
    model = EmployeeCertification
    extra = 0


class PositionHistoryInline(admin.TabularInline):
    model = PositionHistory
    extra = 0


class EmploymentPeriodInline(admin.TabularInline):
    model = EmploymentPeriod
    extra = 0
    fields = ('employee_leg', 'hire_date', 'termination_date', 'termination_reason_rel', 'termination_notes', 'position', 'notes')
    verbose_name_plural = 'Historial de ingresos (ingresos anteriores de la persona)'


class EmployeeDocumentInline(admin.TabularInline):
    model = EmployeeDocument
    extra = 0
    fields = ('doc_type', 'title', 'document_date', 'document', 'original_name')
    show_change_link = True


class AnoIngresoFilter(admin.SimpleListFilter):
    """Filtro lateral por año de ingreso: ofrece solo los años en que hubo ingresos."""
    title = 'año de ingreso'
    parameter_name = 'ingreso'

    def lookups(self, request, model_admin):
        anios = model_admin.model.objects.dates('hire_date', 'year', order='DESC')
        return [(a.year, str(a.year)) for a in anios]

    def queryset(self, request, queryset):
        if self.value() and self.value().isdigit():
            return queryset.filter(hire_date__year=int(self.value()))
        return queryset


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    """Legajos con todo lo que cuelga de ellos como filas internas; los campos se agrupan en secciones."""
    list_display = ('employee_leg', 'last_name', 'first_name', 'dni', 'position', 'area_rel', 'sector_rel', 'hire_date', 'is_active')
    list_display_links = ('employee_leg', 'last_name')
    list_filter = ('is_active', 'area_rel', 'sector_rel', 'termination_reason_rel', AnoIngresoFilter)
    search_fields = ('employee_leg', 'last_name', 'first_name', 'dni', 'cuil', 'email', 'position')
    list_select_related = ('area_rel', 'sector_rel')
    ordering = ('last_name', 'first_name')
    readonly_fields = ('created_at', 'position')      # el puesto se elige en «Editar legajo» (queda registrado)
    inlines = [EmploymentPeriodInline, FamilyMemberInline, EmployeeLanguageInline, EmployeeDegreeInline,
               EmployeeCertificationInline, PositionHistoryInline, EmployeeDocumentInline]
    fieldsets = (
        ('Identificación', {'fields': ('employee_leg', ('last_name', 'first_name'), ('dni', 'cuil'), 'photo')}),
        ('Contacto', {'fields': ('email', ('phone', 'mobile_phone'))}),
        ('Datos personales', {'fields': (('sex', 'birth_date'), ('birth_country', 'marital_status'),
                                         ('driver_license', 'driver_license_class'), 'emergency_contact')}),
        ('Domicilio', {'fields': (('street', 'street_number', 'floor', 'apartment'), ('postal_code', 'city', 'state'))}),
        ('Datos laborales', {'fields': ('is_active', 'hire_date', 'position', ('area_rel', 'sector_rel'),
                                        ('social_work_rel', 'agreement_rel'), 'hiring_type')}),
        ('Egreso', {'fields': ('termination_date', 'termination_reason_rel', 'termination_notes')}),
        ('Estudios', {'fields': ('education_level', ('education_completed', 'studying'))}),
        ('Datos reservados (sueldo, banco, salud, beneficiario)', {
            'fields': (*CAMPOS_SENSIBLES,), 'classes': ('collapse',),
            'description': 'Solo los ve quien tiene el permiso «Puede ver sueldo, banco y salud».'}),
        ('Sistema anterior', {'fields': ('legacy_id', 'legacy_data', 'created_at'), 'classes': ('collapse',)}),
    )

    def get_fieldsets(self, request, obj=None):
        """Sin el permiso de datos reservados no se muestran (ni se envían a la pantalla) ni los campos sensibles
        ni las columnas del sistema anterior, que pueden traer sueldo, banco o salud."""
        conjuntos = super().get_fieldsets(request, obj)
        if request.user.has_perm(PERMISO_SENSIBLES):
            return conjuntos
        return [(titulo, opciones) for titulo, opciones in conjuntos
                if not titulo.startswith('Datos reservados') and titulo != 'Sistema anterior']


@admin.register(EmployeeCase)
class EmployeeCaseAdmin(admin.ModelAdmin):
    """Casos o seguimientos de un legajo, con sus anotaciones."""
    # Las anotaciones del caso se editan dentro del propio caso.
    class EntradaInline(admin.StackedInline):
        model = CaseEntry
        extra = 0

    list_display = ('number', 'title', 'employee', 'opened_on', 'is_open', 'closed_on')
    list_filter = ('is_open',)
    search_fields = ('title', 'employee__last_name', 'employee__first_name', 'employee__employee_leg')
    autocomplete_fields = ('employee',)
    inlines = [EntradaInline]


@admin.register(EmployeeDocument)
class EmployeeDocumentAdmin(admin.ModelAdmin):
    """Documentos de legajos vistos en una sola lista (útil para buscar por tipo o por persona)."""
    list_display = ('employee', 'doc_type', 'title', 'document_date', 'uploaded_at')
    list_filter = ('doc_type',)
    search_fields = ('title', 'original_name', 'employee__last_name', 'employee__first_name', 'employee__employee_leg')
    autocomplete_fields = ('employee',)
    list_select_related = ('employee',)
    date_hierarchy = 'document_date'


# =========================================================================
# NOVEDADES DE ASISTENCIA
# =========================================================================
@admin.register(Holiday)
class HolidayAdmin(admin.ModelAdmin):
    """Feriados: los certificados nuevos o editados no generan novedad en los activos. Cargarlos no cambia nada de lo ya guardado.
    Para cargar un año entero: `python manage.py cargar_feriados feriados.csv` (fecha;nombre)."""
    list_display = ('date', 'name', 'active')
    list_editable = ('active',)
    list_filter = ('active',)
    search_fields = ('name',)
    date_hierarchy = 'date'
    ordering = ('date',)


@admin.register(LeaveType)
class LeaveTypeAdmin(admin.ModelAdmin):
    """Catálogo de tipos de novedad: se pueden agregar, renombrar, recolorear y dar de baja."""
    list_display = ('name', 'code', 'muestra_color', 'color', 'active', 'absence_kind', 'certificate_reason', 'marks_absence',
                    'marks_late', 'marks_early', 'replaced_by', 'replaced_reason', 'cantidad')
    list_editable = ('color', 'active', 'absence_kind', 'certificate_reason', 'marks_absence', 'marks_late', 'marks_early')
    list_filter = ('active', 'absence_kind', 'certificate_reason')
    search_fields = ('name',)
    ordering = ('name',)

    @admin.display(description='Color')
    def muestra_color(self, obj):
        """Puntito del color del tipo en la lista; solo si es un #rrggbb válido (el valor se inserta en HTML)."""
        if obj.color and re.match(r'^#[0-9a-fA-F]{6}$', obj.color):
            return format_html('<span style="display:inline-block;width:18px;height:18px;border-radius:50%;background:{}"></span>', obj.color)
        return '—'

    @admin.display(description='Novedades')
    def cantidad(self, obj):
        """Cuántas novedades usan este tipo."""
        return obj.records.count()


@admin.register(NoveltyReason)
class NoveltyReasonAdmin(admin.ModelAdmin):
    """Lista de motivos de novedad. «Otros» (pide detalle) sirve para los casos excepcionales. Uno en uso no se puede borrar:
    se lo da de baja (desmarcar «Activo»)."""
    list_display = ('name', 'active', 'requires_detail', 'requires_document', 'cantidad')
    list_editable = ('active', 'requires_detail', 'requires_document')
    search_fields = ('name',)
    ordering = ('name',)

    def get_queryset(self, request):
        # La cantidad de novedades se calcula en la misma consulta (evita una consulta por fila) y permite ordenar por ella.
        return super().get_queryset(request).annotate(_cantidad=Count('records'))

    @admin.display(description='Novedades', ordering='_cantidad')
    def cantidad(self, obj):
        return obj._cantidad


class AnoNovedadFilter(admin.SimpleListFilter):
    """Filtro lateral por año de la novedad."""
    title = 'año'
    parameter_name = 'anio'

    def lookups(self, request, model_admin):
        return [(a.year, str(a.year)) for a in AttendanceRecord.objects.dates('date', 'year', order='DESC')]

    def queryset(self, request, queryset):
        if self.value() and self.value().isdigit():
            return queryset.filter(date__year=int(self.value()))
        return queryset


@admin.register(AttendanceRecord)
class AttendanceRecordAdmin(admin.ModelAdmin):
    """Novedades de asistencia. Son decenas de miles: listas paginadas, con búsqueda por persona y sin contar el total."""
    list_display = ('date', 'employee', 'leave_type', 'reason', 'time_in', 'time_out', 'hours', 'late_arrival', 'absence', 'comments')
    list_filter = ('leave_type', 'reason', AnoNovedadFilter, 'absence', 'late_arrival', 'early_departure', 'auto_generated')
    raw_id_fields = ('certificate',)
    search_fields = ('employee__last_name', 'employee__first_name', 'employee__employee_leg', 'employee__dni', 'comments', 'reason_detail')
    autocomplete_fields = ('employee',)
    list_select_related = ('employee', 'leave_type', 'reason')
    date_hierarchy = 'date'
    list_per_page = 50
    show_full_result_count = False        # contar 20 000 filas en cada página hace lenta la lista


@admin.register(AttendanceDocument)
class AttendanceDocumentAdmin(admin.ModelAdmin):
    """Comprobantes de novedades (algunos del sistema anterior no están enlazados a ninguna novedad)."""
    list_display = ('date', 'employee', 'record', 'original_name')
    list_filter = ('date',)
    search_fields = ('original_name', 'employee__last_name', 'employee__first_name', 'employee__employee_leg')
    autocomplete_fields = ('employee',)
    raw_id_fields = ('record',)
    list_select_related = ('employee', 'record')
    date_hierarchy = 'date'
    show_full_result_count = False


# =========================================================================
# RECIBOS DE SUELDO (solo con el permiso de recibos, además del permiso normal del admin)
# =========================================================================
class AnoRecibo(admin.SimpleListFilter):
    """Filtro lateral por año del período del recibo."""
    title = 'año del recibo'
    parameter_name = 'anio'

    def lookups(self, request, model_admin):
        return [(a.year, str(a.year)) for a in PaySlip.objects.dates('period', 'year', order='DESC')]

    def queryset(self, request, queryset):
        if self.value() and self.value().isdigit():
            return queryset.filter(period__year=int(self.value()))
        return queryset


@admin.register(PaySlip)
class PaySlipAdmin(admin.ModelAdmin):
    """Recibos de sueldo: toda la pantalla queda bloqueada si el usuario no tiene employees.view_payslips."""
    list_display = ('employee', 'label', 'period', 'uploaded_at', 'uploaded_by')
    list_filter = (AnoRecibo,)
    readonly_fields = ('uploaded_by', 'original_name')
    search_fields = ('label', 'employee__last_name', 'employee__first_name', 'employee__employee_leg')
    autocomplete_fields = ('employee',)
    list_select_related = ('employee',)
    show_full_result_count = False

    def _puede(self, request):
        """True si el usuario tiene el permiso de recibos."""
        return request.user.has_perm(PERMISO_RECIBOS)

    # Quien no tiene el permiso de recibos no ve ni el módulo en el índice ni ninguna pantalla de recibos.
    def has_module_permission(self, request):
        return self._puede(request) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return self._puede(request) and super().has_view_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return self._puede(request) and super().has_change_permission(request, obj)

    def has_add_permission(self, request):
        return self._puede(request) and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return self._puede(request) and super().has_delete_permission(request, obj)


# =========================================================================
# VIÁTICOS
# =========================================================================
class ExpenseReportInline(admin.TabularInline):
    """Rendiciones por persona, dentro de su lote."""
    model = ExpenseReport
    extra = 0
    autocomplete_fields = ('employee',)
    fields = ('employee', 'date_from', 'date_to', 'amount', 'detail')


@admin.register(ExpenseBatch)
class ExpenseBatchAdmin(admin.ModelAdmin):
    """Lotes de viáticos con lo rendido por cada persona."""
    list_display = ('number', 'date', 'detail', 'item_count', 'total')
    search_fields = ('detail', 'number', 'items__employee__last_name', 'items__employee__employee_leg')
    date_hierarchy = 'date'
    inlines = [ExpenseReportInline]


# =========================================================================
# CATÁLOGOS
# =========================================================================
@admin.register(Area)
class AreaAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')
    search_fields = ('name',)


@admin.register(Sector)
class SectorAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'area_rel')
    list_filter = ('area_rel',)
    search_fields = ('name',)


@admin.register(SocialWork)
class SocialWorkAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')
    search_fields = ('name',)


@admin.register(CollectiveAgreement)
class CollectiveAgreementAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')
    search_fields = ('name',)


@admin.register(TerminationReasonCatalog)
class TerminationReasonAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')
    search_fields = ('name',)


# --- ADMINISTRACION DE LA COMPAÑÍA ---
@admin.register(CompanySettings)
class CompanySettingsAdmin(admin.ModelAdmin):
    """Nombre y logo de la empresa: es un registro único, así que una vez creado no se permite agregar otro."""

    def has_add_permission(self, request):
        # Evita que creen más de un registro de configuración
        if self.model.objects.exists():
            return False
        return super().has_add_permission(request)


# --- REGISTRO EN DJANGO DEL PANEL DE CERTIFICADOS DE AUSENCIA ---
class AbsenceCertificateDocumentInline(admin.TabularInline):
    """Archivos adjuntos del certificado, como filas dentro de él."""
    model = AbsenceCertificateDocument
    extra = 1


@admin.register(ImportJob)
class ImportJobAdmin(admin.ModelAdmin):
    """Registro de importaciones (solo lectura): quién importó qué y cuándo."""
    list_display = ('created_at', 'kind', 'filename', 'status', 'row_count', 'created_by')
    list_filter = ('kind', 'status')
    readonly_fields = [f.name for f in ImportJob._meta.fields if f.name != 'content']
    # El contenido del CSV (datos personales) no se muestra; el resto de los campos son de solo lectura.
    exclude = ('content',)

    def has_add_permission(self, request):
        return False


@admin.register(AbsenceCertificate)
class AbsenceCertificateAdmin(admin.ModelAdmin):
    """Certificados de ausencia; al guardar mantienen las novedades del legajo igual que las pantallas del sistema."""
    list_display = ('id', 'employee', 'leave_type', 'motivo', 'reason', 'start_date', 'end_date', 'created_at')
    list_filter = ('leave_type', 'motivo', 'reason')
    search_fields = ('employee__first_name', 'employee__last_name', 'employee__employee_leg', 'employee__dni')
    autocomplete_fields = ('employee',)
    inlines = [AbsenceCertificateDocumentInline]

    def get_readonly_fields(self, request, obj=None):
        # la persona de un certificado ya cargado no se cambia: las novedades que generó quedarían en el legajo equivocado
        return ('employee',) if obj else ()

    def save_related(self, request, form, formsets, change):
        """Con tipo de licencia, el certificado mantiene las novedades del legajo (igual que desde la pantalla de Certificados)."""
        super().save_related(request, form, formsets, change)
        cert = form.instance
        if cert.leave_type_id:
            try:
                certificados.sincronizar(cert)
            except ValueError as error:
                messages.warning(request, f'Las novedades del legajo no se actualizaron: {error}')
