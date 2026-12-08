from django.contrib import admin
from .models import (
    Employee, 
    TerminationReasonCatalog, 
    Area, 
    Sector, 
    SocialWork, 
    CollectiveAgreement, 
    AbsenceCertificate, 
    AbsenceCertificateDocument, 
    Payslip,
    Holiday
    )

# Registramos los modelos / campos en el admin de Django

@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ('id', 'last_name', 'first_name', 'position', 'area_rel', 'sector_rel', 'is_active', 'user')
    search_fields = ('last_name', 'first_name', 'dni', 'employee_leg', 'email')
    raw_id_fields = ('user',)

@admin.register(Area)
class AreaAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')

@admin.register(Sector)
class SectorAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'area_rel')

@admin.register(SocialWork)
class SocialWorkAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')

@admin.register(CollectiveAgreement)
class CollectiveAgreementAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')

@admin.register(TerminationReasonCatalog)
class TerminationReasonAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')

@admin.register(Holiday)
class HolidayAdmin(admin.ModelAdmin):
    list_display = ("date", "name")
    list_filter = ("date",)
    search_fields = ("name",)
    ordering = ("date",)


# --- ADMINISTRACION DE LA COMPAÑÍA ---
from .models import CompanySettings

@admin.register(CompanySettings)
class CompanySettingsAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        # Evita que creen más de un registro de configuración
        if self.model.objects.exists():
            return False
        return super().has_add_permission(request)

# --- REGISTRO EN DJANGO DEL PANEL DE CERTIFICADOS DE AUSENCIA ---
class AbsenceCertificateDocumentInline(admin.TabularInline):
    model = AbsenceCertificateDocument
    extra = 1

@admin.register(AbsenceCertificate)
class AbsenceCertificateAdmin(admin.ModelAdmin):
    list_display = ('id', 'employee', 'reason', 'start_date', 'end_date', 'created_at')
    search_fields = ('employee__first_name', 'employee__last_name', 'employee__id')
    inlines = [AbsenceCertificateDocumentInline]


@admin.register(Payslip)
class PayslipAdmin(admin.ModelAdmin):
    list_display = ('id', 'employee', 'year', 'month', 'uploaded_by', 'created_at')
    list_filter = ('year', 'month')
    search_fields = ('employee__last_name', 'employee__first_name', 'employee__dni', 'original_filename')
