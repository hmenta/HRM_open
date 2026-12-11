import os
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils import timezone

from .validators import validar_adjunto, validar_foto

# --- MODELOS PARA CAMPOS MAESTROS PARAMETRIZABLES ---

class SocialWork(models.Model):
    """Modelo para parametrizar las Obras Sociales"""
    name = models.CharField(max_length=100, unique=True, verbose_name="Obra Social")

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Obra Social"
        verbose_name_plural = "Obras Sociales"
        ordering = ['name']

class CollectiveAgreement(models.Model):
    """Modelo para parametrizar los Convenios Colectivos"""
    name = models.CharField(max_length=100, unique=True, verbose_name="Convenio")

    def __str__(self):
        return self.name

    class Meta:
            verbose_name = "Convenio Colectivo"
            verbose_name_plural = "Convenios"
            ordering = ['name']

class Area(models.Model):
    """Modelo para parametrizar las Áreas organizacionales"""
    name = models.CharField(max_length=100, unique=True, verbose_name="Área")

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Área"
        verbose_name_plural = "Áreas"
        ordering = ['name']

class Sector(models.Model):
    """Modelo para parametrizar los Sectores dentro de las áreas"""
    name = models.CharField(max_length=100, unique=True, verbose_name="Sector")
    area_rel = models.ForeignKey(Area, on_delete=models.CASCADE, related_name='sectors', verbose_name="Área a la que pertenece", null=True, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Sector"
        verbose_name_plural = "Sectores"
        ordering = ['name']

# --- MODELO CON DEPARTAMENTO UNICO ---
#
#class DepartmentCatalog(models.Model):
#    name = models.CharField(max_length=100, unique=True, verbose_name="Nombre del Departamento")
#
#    def __str__(self):
#        return self.name
#
#    class Meta:
#        verbose_name = "Departamento"
#        verbose_name_plural = "Departamentos"
#        ordering = ['name']


# --- CATALOGO DE MOTIVOS DE FIN DE CONTRATO DE TRABAJO --- 

class TerminationReasonCatalog(models.Model):
    name = models.CharField(max_length=100, unique=True, verbose_name="Motivo de Baja")

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Motivo de Baja"
        verbose_name_plural = "Motivos de Baja"
        ordering = ['name']


#  --- MODELO PRINCIPAL DE LEGAJO EMPLEADO ---

def _subida_foto(instance, filename):
    """La foto va a la carpeta del legajo (legajos/<nro>/foto.<ext>); si ya hay una, el almacenamiento agrega un sufijo."""
    ext = os.path.splitext(filename)[1].lower() or '.jpg'
    return ruta_legajo(instance, f'foto{ext}')


class Employee(models.Model):
    # Identificación: una persona = un legajo; el DNI y el CUIL son únicos.
    # Si alguien vuelve a entrar a la empresa no se crea otro legajo: sus ingresos anteriores quedan en EmploymentPeriod
    # (historial de ingresos), con el número de legajo que tenía en cada uno (ver registrar_reingreso()).
    employee_leg = models.CharField(max_length=50, unique=True, verbose_name="Nro. Legajo", blank=True, null=True)
    dni = models.CharField(max_length=20, unique=True, verbose_name="DNI", blank=True, null=True)
    cuil = models.CharField(max_length=20, unique=True, verbose_name="CUIL / NIF", blank=True, null=True)
    first_name = models.CharField(max_length=100, verbose_name="Nombre")
    last_name = models.CharField(max_length=100, verbose_name="Apellido")
    # Opcional: en el sistema anterior una cuarta parte del personal no tiene correo cargado.
    email = models.EmailField(unique=True, verbose_name="Correo Electrónico", blank=True, null=True)
    phone = models.CharField(max_length=50, verbose_name="Teléfono de Contacto", blank=True, null=True)
    mobile_phone = models.CharField(max_length=50, verbose_name="Celular", blank=True, default='')

    # Datos personales
    SEX_CHOICES = [('F', 'Femenino'), ('M', 'Masculino'), ('X', 'No binario / otro')]
    sex = models.CharField(max_length=1, choices=SEX_CHOICES, blank=True, default='', verbose_name="Sexo")
    birth_date = models.DateField(blank=True, null=True, verbose_name="Fecha de nacimiento")
    birth_country = models.CharField(max_length=80, blank=True, default='', verbose_name="País de nacimiento")
    marital_status = models.CharField(max_length=30, blank=True, default='', verbose_name="Estado civil")
    education_level = models.CharField(max_length=100, blank=True, default='', verbose_name="Último nivel de estudios")
    education_completed = models.BooleanField(null=True, blank=True, verbose_name="Estudios finalizados")
    studying = models.BooleanField(null=True, blank=True, verbose_name="Estudia actualmente")
    driver_license = models.BooleanField(null=True, blank=True, verbose_name="Tiene registro de conducir")
    driver_license_class = models.CharField(max_length=20, blank=True, default='', verbose_name="Clase de registro")
    emergency_contact = models.TextField(blank=True, default='', verbose_name="Contacto de emergencia")
    
    # Domicilio
    street = models.CharField(max_length=150, verbose_name="Calle", blank=True, null=True)
    street_number = models.CharField(max_length=20, verbose_name="Número", blank=True, null=True)
    floor = models.CharField(max_length=10, verbose_name="Piso", blank=True, null=True)
    apartment = models.CharField(max_length=10, verbose_name="Dpto.", blank=True, null=True)
    postal_code = models.CharField(max_length=20, verbose_name="Código Postal", blank=True, null=True)
    city = models.CharField(max_length=100, verbose_name="Localidad", blank=True, null=True)
    state = models.CharField(max_length=100, verbose_name="Provincia / Estado", blank=True, null=True)

    # Laboral
    position = models.CharField(max_length=100, verbose_name="Posición", blank=True, default='')
    area_rel = models.ForeignKey(Area, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Área")
    sector_rel = models.ForeignKey(Sector, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Sector")
    social_work_rel = models.ForeignKey(SocialWork, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Obra Social")
    agreement_rel = models.ForeignKey(CollectiveAgreement, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Convenio")
    
    # --- habilitar solo para modelo de departamento único --- 
    #department_rel = models.ForeignKey(
    #    DepartmentCatalog, 
    #    on_delete=models.SET_NULL, 
    #    null=True, 
    #    blank=True, 
    #    verbose_name="Departamento")
    
    # Opcional en la base (un legajo del sistema anterior no la tiene); el formulario la sigue pidiendo.
    hire_date = models.DateField(verbose_name="Fecha de Ingreso", blank=True, null=True)
    is_active = models.BooleanField(default=True, verbose_name="Activo")
    hiring_type = models.CharField(max_length=50, blank=True, default='', verbose_name="Tipo de contratación")

    # Egreso
    termination_date = models.DateField(verbose_name="Fecha de Egreso", blank=True, null=True)
    termination_reason_rel = models.ForeignKey(
        TerminationReasonCatalog,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Motivo de Baja"
    )
    termination_notes = models.CharField(max_length=200, blank=True, default='', verbose_name="Detalle de la baja")

    # --- Datos sensibles: solo con el permiso «Puede ver sueldo, banco y salud» (employees.view_sensitive) ---
    gross_salary = models.DecimalField(max_digits=14, decimal_places=2, blank=True, null=True, verbose_name="Sueldo bruto")
    bank_name = models.CharField(max_length=100, blank=True, default='', verbose_name="Banco")
    bank_account_type = models.CharField(max_length=50, blank=True, default='', verbose_name="Tipo de cuenta")
    bank_account_number = models.CharField(max_length=50, blank=True, default='', verbose_name="Número de cuenta")
    cbu = models.CharField(max_length=30, blank=True, default='', verbose_name="CBU")
    blood_type = models.CharField(max_length=10, blank=True, default='', verbose_name="Grupo y factor sanguíneo")
    medical_notes = models.TextField(blank=True, default='', verbose_name="Observaciones médicas")
    medical_fit_date = models.DateField(blank=True, null=True, verbose_name="Fecha del apto médico (ART)")
    health_plan = models.CharField(max_length=100, blank=True, default='', verbose_name="Prepaga")
    health_plan_tier = models.CharField(max_length=50, blank=True, default='', verbose_name="Plan de la prepaga")
    # Beneficiario del seguro de vida obligatorio
    beneficiary_name = models.CharField(max_length=120, blank=True, default='', verbose_name="Beneficiario del seguro de vida")
    beneficiary_birth_date = models.DateField(blank=True, null=True, verbose_name="Fecha de nacimiento del beneficiario")
    beneficiary_document = models.CharField(max_length=30, blank=True, default='', verbose_name="Documento del beneficiario")

    # Archivos multimedia (Se mantiene la foto del colaborador)
    photo = models.ImageField(upload_to=_subida_foto, max_length=255, verbose_name="Fotografía", blank=True, null=True,
                              validators=[validar_foto])

    # ⚠️ CAMBIO CLAVE: Se eliminó el campo 'document' individual de aquí.
    # Ahora la documentación se gestiona de forma relacional mediante el modelo 'EmployeeDocument' de abajo.

    # Migración del sistema anterior (SQL Server: bd_RRHH + bd_SyeGral)
    legacy_id = models.CharField(max_length=30, blank=True, default='', db_index=True,
                                 verbose_name="Código en el sistema anterior")
    legacy_data = models.JSONField(default=dict, blank=True, verbose_name="Datos del sistema anterior",
                                   help_text="Columnas del sistema anterior que no tienen un campo propio (se guardan tal cual).")

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.last_name}, {self.first_name}" + (f" ({self.position})" if self.position else "")

    def registrar_reingreso(self, hire_date, employee_leg=None, position=None, notes=''):
        """La persona vuelve a entrar: el período que terminó pasa al historial de ingresos y el legajo queda activo con la
        fecha de ingreso nueva (y, si se indica, con otro número de legajo y otro puesto). Devuelve el período archivado."""
        from django.core.exceptions import ValidationError
        if self.is_active and not self.termination_date:
            raise ValidationError('El legajo está activo: para registrar un reingreso primero tiene que tener la baja.')
        if self.termination_date and hire_date <= self.termination_date:
            raise ValidationError('La fecha del reingreso tiene que ser posterior a la fecha de egreso anterior.')
        periodo = EmploymentPeriod.objects.create(
            employee=self, employee_leg=self.employee_leg or '', hire_date=self.hire_date,
            termination_date=self.termination_date, termination_reason_rel=self.termination_reason_rel,
            termination_notes=self.termination_notes, position=self.position, notes=notes)
        if employee_leg:
            self.employee_leg = employee_leg
        if position is not None:
            self.position = position
        self.hire_date = hire_date
        self.termination_date = None
        self.termination_reason_rel = None
        self.termination_notes = ''
        self.is_active = True
        self.full_clean()
        self.save()
        return periodo

    class Meta:
        verbose_name = "Legajo"
        verbose_name_plural = "Legajos"
        ordering = ['last_name', 'first_name']
        permissions = [
            ('view_sensitive', 'Puede ver sueldo, banco y salud'),
            ('view_payslips', 'Puede ver recibos de sueldo'),
            ('export_data', 'Puede exportar datos a Excel'),
        ]


class EmploymentPeriod(models.Model):
    """Ingreso anterior de la persona (historial de ingresos). El período actual son los datos del propio legajo
    (fecha de ingreso, egreso, motivo); cada reingreso archiva el anterior acá, con el número de legajo que tenía."""
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='employment_history', verbose_name="Persona")
    employee_leg = models.CharField(max_length=50, blank=True, default='', db_index=True,
                                    verbose_name="Nro. de legajo en ese período")
    hire_date = models.DateField(blank=True, null=True, verbose_name="Fecha de ingreso")
    termination_date = models.DateField(blank=True, null=True, verbose_name="Fecha de egreso")
    termination_reason_rel = models.ForeignKey(TerminationReasonCatalog, on_delete=models.SET_NULL, null=True, blank=True,
                                               verbose_name="Motivo de baja")
    termination_notes = models.CharField(max_length=200, blank=True, default='', verbose_name="Detalle de la baja")
    position = models.CharField(max_length=100, blank=True, default='', verbose_name="Puesto")
    notes = models.TextField(blank=True, default='', verbose_name="Observaciones")
    legacy_data = models.JSONField(default=dict, blank=True, verbose_name="Datos del sistema anterior",
                                   help_text="Lo que traía el legajo viejo de ese período y no tiene campo propio.")

    class Meta:
        verbose_name = "Ingreso anterior"
        verbose_name_plural = "Historial de ingresos"
        ordering = ['employee', models.F('hire_date').desc(nulls_last=True)]

    def __str__(self):
        desde = f"{self.hire_date:%d/%m/%Y}" if self.hire_date else "¿?"
        hasta = f"{self.termination_date:%d/%m/%Y}" if self.termination_date else "¿?"
        return f"{desde} al {hasta}" + (f" (legajo {self.employee_leg})" if self.employee_leg else "")

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.hire_date and self.termination_date and self.termination_date < self.hire_date:
            raise ValidationError({'termination_date': 'La fecha de egreso no puede ser anterior a la de ingreso.'})


def ruta_legajo(employee, *partes):
    """Carpeta ordenada de cada legajo dentro de media: legajos/<nro de legajo o id>/<partes...>.

    Todo lo de una persona queda junto: foto, documentos/, recibos/<año>/, novedades/<año>/, licencias/.
    La usan la migración del sistema anterior y las subidas nuevas.
    """
    import re
    respaldo = f"id{employee.pk}" if employee.pk else "sin-numero"
    clave = (employee.employee_leg or respaldo).strip()
    clave = re.sub(r'[^A-Za-z0-9_-]+', '-', clave).strip('-') or respaldo
    return '/'.join(('legajos', clave) + tuple(p.strip('/') for p in partes if p))


def _subida_documento(instance, filename):
    return ruta_legajo(instance.employee, 'documentos', filename)


def _subida_recibo(instance, filename):
    anio = str(instance.period.year) if instance.period else 'sin-fecha'
    return ruta_legajo(instance.employee, 'recibos', anio, filename)


def _subida_novedad(instance, filename):
    return ruta_legajo(instance.employee, 'novedades', str(instance.date.year) if instance.date else 'sin-fecha', filename)


# Ruta de media que solo ve quien tiene employees.view_payslips (la usa media_view).
CARPETA_RECIBOS = 'recibos'


# --- MODELO CONFIGURACIÓN EMPRESA ---
class CompanySettings(models.Model):
    company_name = models.CharField(max_length=100, default="Cronon", verbose_name="Nombre de la Empresa")
    logo = models.ImageField(upload_to='company/', blank=True, null=True, verbose_name="Logo de la Empresa (JPG/PNG)")

    def save(self, *args, **kwargs):
        # Patrón Singleton: Forzamos el ID 1 para que sea un registro único
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, created = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return "Configuración General de la Empresa"



# =========================================================================
# MODELO RELACIONADO PARA SOPORTAR MÚLTIPLES DOCUMENTOS POR LEGAJO
# =========================================================================
class EmployeeDocument(models.Model):
    # Relación ForeignKey: permite asociar múltiples archivos a un mismo empleado
    employee = models.ForeignKey(
        Employee, 
        on_delete=models.CASCADE, 
        related_name='documents', 
        verbose_name="Legajo"
    )
    # Título o etiqueta descriptiva del archivo (Ej: DNI, Examen Médico, Título, etc.)
    title = models.CharField(
        max_length=100, 
        verbose_name="Título (Ej: DNI, Examen Médico, Certificado, etc)"
    )
    # Archivo físico en formato PDF o imagen
    document = models.FileField(
        upload_to=_subida_documento,
        max_length=255,
        verbose_name="Archivo PDF / Imagen",
        validators=[validar_adjunto],
    )
    # Fecha y hora automática de carga
    uploaded_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="Fecha de carga"
    )
    # Tipo de documento (Alta temprana, DNI, CUIL, DDJJ domicilio, Normas de la empresa, ...) y fecha del documento
    doc_type = models.CharField(max_length=60, blank=True, default='', db_index=True, verbose_name="Tipo de documento")
    document_date = models.DateField(blank=True, null=True, verbose_name="Fecha del documento")
    original_name = models.CharField(max_length=150, blank=True, default='', verbose_name="Nombre original")
    legacy_key = models.CharField(max_length=80, blank=True, default='', db_index=True, verbose_name="Clave en el sistema anterior")

    class Meta:
        verbose_name = "Documento del legajo"
        verbose_name_plural = "Documentos del legajo"
        ordering = ['doc_type', models.F('document_date').desc(nulls_last=True), 'title']

    def __str__(self):
        return f"{self.title} - {self.employee}"

    def filename(self):
        return os.path.basename(self.document.name)


# =========================================================================
# FAMILIA, FORMACIÓN E HISTORIAL (del sistema anterior; se pueden seguir cargando desde el admin)
# =========================================================================
class FamilyMember(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='family', verbose_name="Legajo")
    order = models.PositiveIntegerField(default=0, verbose_name="Orden")
    full_name = models.CharField(max_length=100, verbose_name="Apellido y nombre")
    relationship = models.CharField(max_length=30, blank=True, default='', verbose_name="Parentesco")
    birth_date = models.DateField(blank=True, null=True, verbose_name="Fecha de nacimiento")
    document_type = models.CharField(max_length=30, blank=True, default='', verbose_name="Tipo de documento")
    document_number = models.CharField(max_length=20, blank=True, default='', verbose_name="Número de documento")
    alive = models.BooleanField(null=True, blank=True, verbose_name="Vive")
    anses = models.BooleanField(null=True, blank=True, verbose_name="Declarado en ANSES")
    in_health_plan = models.BooleanField(null=True, blank=True, verbose_name="A cargo en la prepaga / obra social")

    class Meta:
        verbose_name = "Familiar"
        verbose_name_plural = "Grupo familiar"
        ordering = ['employee', 'order']

    def __str__(self):
        return f"{self.full_name} ({self.relationship or 'familiar'})"


class EmployeeLanguage(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='languages', verbose_name="Legajo")
    language = models.CharField(max_length=50, verbose_name="Idioma")
    speaks = models.BooleanField(default=False, verbose_name="Habla")
    writes = models.BooleanField(default=False, verbose_name="Escribe")

    class Meta:
        verbose_name = "Idioma"
        verbose_name_plural = "Idiomas"
        ordering = ['employee', 'language']
        constraints = [models.UniqueConstraint(fields=['employee', 'language'], name='idioma_unico_por_legajo')]

    def __str__(self):
        return self.language


class EmployeeDegree(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='degrees', verbose_name="Legajo")
    title = models.CharField(max_length=100, verbose_name="Título")
    institution = models.CharField(max_length=100, blank=True, default='', verbose_name="Institución")

    class Meta:
        verbose_name = "Título"
        verbose_name_plural = "Títulos"
        ordering = ['employee', 'title']

    def __str__(self):
        return self.title


class EmployeeCertification(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='certifications', verbose_name="Legajo")
    name = models.CharField(max_length=100, verbose_name="Certificación")
    date = models.DateField(blank=True, null=True, verbose_name="Fecha")

    class Meta:
        verbose_name = "Certificación"
        verbose_name_plural = "Certificaciones"
        ordering = ['employee', models.F('date').desc(nulls_last=True)]

    def __str__(self):
        return self.name


class PositionHistory(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='position_history', verbose_name="Legajo")
    since = models.DateField(verbose_name="Desde")
    position = models.CharField(max_length=100, verbose_name="Puesto")

    class Meta:
        verbose_name = "Cambio de puesto"
        verbose_name_plural = "Historial de puestos"
        ordering = ['employee', '-since']

    def __str__(self):
        return f"{self.position} desde {self.since:%d/%m/%Y}"


class EmployeeCase(models.Model):
    """Casos o seguimientos abiertos sobre un legajo (con su historial de anotaciones)."""
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='cases', verbose_name="Legajo")
    number = models.PositiveIntegerField(verbose_name="Número")
    title = models.CharField(max_length=200, verbose_name="Caso")
    opened_on = models.DateField(blank=True, null=True, verbose_name="Inicio")
    is_open = models.BooleanField(default=True, verbose_name="Abierto")
    closed_on = models.DateField(blank=True, null=True, verbose_name="Cierre")

    class Meta:
        verbose_name = "Caso"
        verbose_name_plural = "Casos"
        ordering = ['employee', models.F('opened_on').desc(nulls_last=True)]
        constraints = [models.UniqueConstraint(fields=['employee', 'number'], name='caso_unico_por_legajo')]

    def __str__(self):
        return self.title


class CaseEntry(models.Model):
    case = models.ForeignKey(EmployeeCase, on_delete=models.CASCADE, related_name='entries', verbose_name="Caso")
    date = models.DateTimeField(verbose_name="Fecha")
    detail = models.TextField(verbose_name="Detalle")
    user = models.CharField(max_length=50, blank=True, default='', verbose_name="Usuario")

    class Meta:
        verbose_name = "Anotación del caso"
        verbose_name_plural = "Anotaciones del caso"
        ordering = ['case', 'date']


# =========================================================================
# NOVEDADES DE ASISTENCIA (llegadas tarde, vacaciones, enfermedad, remoto, ...)
# =========================================================================
MOTIVOS_AUSENCIA = [
    ('ENFERMEDAD', 'Enfermedad / Licencia Médica'),
    ('FAMILIAR', 'Atención de Familiar'),
    ('ESTUDIO', 'Licencia por Examen / Estudio'),
    ('MUDANZA', 'Mudanza'),
    ('OTRO', 'Otro Motivo'),
]


class LeaveType(models.Model):
    """Tipo de novedad: catálogo del sistema anterior (59 motivos) ampliable desde el admin."""
    code = models.IntegerField(unique=True, null=True, blank=True, verbose_name="Código del sistema anterior")
    name = models.CharField(max_length=100, verbose_name="Tipo de novedad")
    color = models.CharField(max_length=7, blank=True, default='', verbose_name="Color (#rrggbb)")
    active = models.BooleanField(default=True, verbose_name="En uso")
    certificate_reason = models.CharField(
        max_length=50, blank=True, default='', choices=MOTIVOS_AUSENCIA, verbose_name="Es una licencia con certificado (motivo)",
        help_text="Si lo completás, este tipo se carga desde «Certificados de ausencia» (con sus archivos): el certificado "
                  "genera una novedad por cada día hábil y el legajo la muestra agrupada por período.")
    marks_absence = models.BooleanField(default=False, verbose_name="Cuenta como ausencia")
    marks_late = models.BooleanField(default=False, verbose_name="Marca llegada tarde")
    marks_early = models.BooleanField(default=False, verbose_name="Marca retiro antes de hora")

    class Meta:
        verbose_name = "Tipo de novedad"
        verbose_name_plural = "Tipos de novedad"
        ordering = ['name']

    def __str__(self):
        return self.name


class NoveltyReason(models.Model):
    """Motivo de una novedad («Enfermedad», «Mudanza»...): lista administrable. «Otros» pide un detalle escrito."""
    name = models.CharField(max_length=100, unique=True, verbose_name="Motivo")
    active = models.BooleanField(default=True, verbose_name="Activo",
                                 help_text="Los motivos inactivos no se ofrecen para cargas nuevas, pero las novedades viejas los conservan.")
    requires_detail = models.BooleanField(default=False, verbose_name="Pide detalle",
                                          help_text="Por ejemplo «Otros»: obliga a escribir el detalle de la novedad.")

    class Meta:
        verbose_name = "Motivo de novedad"
        verbose_name_plural = "Motivos de novedad"
        ordering = ['name']

    def clean(self):
        # SQLite distingue mayúsculas en el unique: acá se evita «enfermedad» junto a «Enfermedad»
        # (y tampoco ignora los acentos: «TRÁMITE» y «Trámite» se comparan acá, en Python)
        if self.name:
            from .busqueda import sin_tildes
            buscado = sin_tildes(self.name)
            if any(sin_tildes(n) == buscado for n in NoveltyReason.objects.exclude(pk=self.pk).values_list('name', flat=True)):
                raise ValidationError({'name': 'Ya existe un motivo con ese nombre.'})

    def __str__(self):
        return self.name


class AttendanceRecord(models.Model):
    """Una novedad de asistencia de un día (una por persona y día, como en el sistema anterior)."""
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='attendance', verbose_name="Legajo")
    date = models.DateField(verbose_name="Fecha", db_index=True)
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, null=True, blank=True, related_name='records',
                                   verbose_name="Tipo de novedad")
    reason = models.ForeignKey(NoveltyReason, on_delete=models.PROTECT, null=True, blank=True, related_name='records',
                               verbose_name="Motivo")
    reason_detail = models.CharField(max_length=200, blank=True, default='', verbose_name="Detalle del motivo")
    time_in = models.TimeField(blank=True, null=True, verbose_name="Entrada")
    time_out = models.TimeField(blank=True, null=True, verbose_name="Salida")
    hours = models.CharField(max_length=8, blank=True, default='', verbose_name="Horas (hh:mm)")
    late_arrival = models.BooleanField(default=False, verbose_name="Llegó tarde")
    early_departure = models.BooleanField(default=False, verbose_name="Se retiró antes")
    auto_arrival = models.BooleanField(default=False, verbose_name="Entrada automática")
    auto_exit = models.BooleanField(default=False, verbose_name="Salida automática")
    working_day = models.BooleanField(null=True, blank=True, verbose_name="Día laborable")
    absence = models.BooleanField(default=False, verbose_name="Ausencia")
    comments = models.CharField(max_length=200, blank=True, default='', verbose_name="Comentario")
    certificate = models.ForeignKey('AbsenceCertificate', on_delete=models.SET_NULL, null=True, blank=True, related_name='records',
                                    verbose_name="Certificado de ausencia",
                                    help_text="Si la novedad pertenece a un certificado, el certificado la mantiene al día.")
    auto_generated = models.BooleanField(default=False, verbose_name="Generada por un certificado",
                                         help_text="Se borra sola si se borra el certificado o se acorta su período.")

    class Meta:
        verbose_name = "Novedad de asistencia"
        verbose_name_plural = "Novedades de asistencia"
        ordering = ['-date', 'employee']
        constraints = [models.UniqueConstraint(fields=['employee', 'date'], name='novedad_unica_por_dia')]
        indexes = [models.Index(fields=['leave_type', 'date'], name='novedad_tipo_fecha')]

    def clean(self):
        if self.reason_id and self.reason.requires_detail and not (self.reason_detail or '').strip():
            raise ValidationError({'reason_detail': f'El motivo «{self.reason.name}» necesita el detalle.'})

    def __str__(self):
        return f"{self.date:%d/%m/%Y} · {self.leave_type or 'Novedad'}"


class AttendanceDocument(models.Model):
    """Comprobante de una novedad (certificado médico, constancia, ...). Algunos del sistema anterior no tienen novedad."""
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='attendance_documents', verbose_name="Legajo")
    record = models.ForeignKey(AttendanceRecord, on_delete=models.SET_NULL, null=True, blank=True, related_name='documents',
                               verbose_name="Novedad")
    date = models.DateField(verbose_name="Fecha")
    order = models.PositiveIntegerField(default=0, verbose_name="Orden")
    file = models.FileField(upload_to=_subida_novedad, max_length=255, verbose_name="Archivo", validators=[validar_adjunto])
    original_name = models.CharField(max_length=150, blank=True, default='', verbose_name="Nombre original")

    class Meta:
        verbose_name = "Comprobante de novedad"
        verbose_name_plural = "Comprobantes de novedades"
        ordering = ['-date', 'order']

    def filename(self):
        return self.original_name or os.path.basename(self.file.name)


# =========================================================================
# RECIBOS DE SUELDO (solo con el permiso employees.view_payslips)
# =========================================================================
class PaySlip(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='payslips', verbose_name="Legajo")
    label = models.CharField(max_length=150, verbose_name="Liquidación")
    period = models.DateField(blank=True, null=True, db_index=True, verbose_name="Período (mes)",
                              help_text="Primer día del mes liquidado; vacío si no se pudo deducir del nombre.")
    file = models.FileField(upload_to=_subida_recibo, max_length=255, verbose_name="Recibo", validators=[validar_adjunto])
    uploaded_at = models.DateTimeField(default=timezone.now, verbose_name="Fecha de carga")
    # Solo los recibos cargados desde la pantalla de carga masiva los traen; los migrados quedan vacíos.
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name='+', verbose_name="Cargado por")
    original_name = models.CharField(max_length=150, blank=True, default='', verbose_name="Nombre del archivo original")

    class Meta:
        verbose_name = "Recibo de sueldo"
        verbose_name_plural = "Recibos de sueldo"
        ordering = ['employee', models.F('period').desc(nulls_last=True), 'label']
        constraints = [models.UniqueConstraint(fields=['employee', 'label'], name='recibo_unico_por_liquidacion')]

    def __str__(self):
        return f"{self.label} - {self.employee}"


class PayslipBatch(models.Model):
    """Una tanda de carga de recibos mientras se revisa: los archivos subidos esperan en una carpeta temporal
    (DATA_DIR/subidas/recibos/<id>/, fuera de media) y `items` guarda a quién se asigna cada uno. Al aplicar o cancelar
    la carpeta se borra; queda el registro de quién cargó qué y cuándo."""
    STATUS_CHOICES = [('uploaded', 'En revisión'), ('applied', 'Aplicada'), ('cancelled', 'Cancelada')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    period = models.DateField(verbose_name="Período (mes)", help_text="Primer día del mes liquidado.")
    label = models.CharField(max_length=150, verbose_name="Liquidación")
    replace = models.BooleanField(default=False, verbose_name="Reemplazar recibos existentes")
    items = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='uploaded')
    summary = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+', verbose_name="Cargada por")
    created_at = models.DateTimeField(default=timezone.now)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Tanda de recibos"
        verbose_name_plural = "Tandas de recibos"
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.label} ({self.get_status_display()})"


# =========================================================================
# VIÁTICOS (lotes de rendición y lo rendido por cada persona)
# =========================================================================
class ExpenseBatch(models.Model):
    number = models.PositiveIntegerField(unique=True, verbose_name="Nro. de lote")
    date = models.DateField(blank=True, null=True, verbose_name="Fecha")
    detail = models.CharField(max_length=100, blank=True, default='', verbose_name="Detalle")
    item_count = models.PositiveIntegerField(blank=True, null=True, verbose_name="Cantidad de rendiciones")
    total = models.DecimalField(max_digits=14, decimal_places=2, blank=True, null=True, verbose_name="Total rendido")

    class Meta:
        verbose_name = "Lote de viáticos"
        verbose_name_plural = "Lotes de viáticos"
        ordering = [models.F('date').desc(nulls_last=True), '-number']

    def __str__(self):
        return f"Lote {self.number}" + (f" · {self.detail}" if self.detail else "")


class ExpenseReport(models.Model):
    batch = models.ForeignKey(ExpenseBatch, on_delete=models.CASCADE, related_name='items', verbose_name="Lote")
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='expense_reports', verbose_name="Legajo")
    date_from = models.DateField(blank=True, null=True, verbose_name="Desde")
    date_to = models.DateField(blank=True, null=True, verbose_name="Hasta")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="Monto")
    detail = models.CharField(max_length=200, blank=True, default='', verbose_name="Detalle")

    class Meta:
        verbose_name = "Rendición de viáticos"
        verbose_name_plural = "Rendiciones de viáticos"
        ordering = [models.F('date_from').desc(nulls_last=True)]
        constraints = [models.UniqueConstraint(fields=['batch', 'employee'], name='rendicion_unica_por_lote')]

# --- MODULO PARA GESTIONAR CERTIFICADOS DE AUSENCIAS ---

def absence_document_path(instance, filename):
    # En la carpeta del legajo: media/legajos/<nro>/licencias/<filename> (antes: absence_certificates/legajo_<id>/).
    # El nombre de la función se conserva porque lo nombra la migración 0013.
    return ruta_legajo(instance.certificate.employee, 'licencias', filename)

class AbsenceCertificate(models.Model):
    """Modelo principal de Certificado de Ausencia"""
    REASON_CHOICES = MOTIVOS_AUSENCIA

    employee = models.ForeignKey(
        'Employee',
        on_delete=models.CASCADE,
        related_name='absence_certificates',
        verbose_name="Empleado"
    )
    reason = models.CharField(max_length=50, choices=REASON_CHOICES, verbose_name="Motivo de Ausencia")
    leave_type = models.ForeignKey(
        LeaveType, on_delete=models.PROTECT, null=True, blank=True, related_name='certificates',
        verbose_name="Tipo de licencia",
        help_text="Es el tipo de novedad que el certificado genera en el legajo (un día por cada día hábil del período).")
    start_date = models.DateField(verbose_name="Fecha de Inicio")
    end_date = models.DateField(verbose_name="Fecha de Fin")
    observations = models.TextField(blank=True, null=True, verbose_name="Observaciones")
    created_at = models.DateTimeField(default=timezone.now, verbose_name="Fecha/Hora de Carga")

    class Meta:
        verbose_name = "Certificado de Ausencia"
        verbose_name_plural = "Certificados de Ausencia"
        ordering = ['-start_date', '-created_at']

    def clean(self):
        # La fecha de fin no puede ser anterior a la de inicio
        if self.start_date and self.end_date and self.end_date < self.start_date:
            from django.core.exceptions import ValidationError
            raise ValidationError({'end_date': 'La fecha de fin no puede ser anterior a la de inicio.'})

    def __str__(self):
        return f"Ausencia: {self.employee.last_name}, {self.employee.first_name} ({self.start_date} al {self.end_date})"


class AbsenceCertificateDocument(models.Model):
    """Modelo adjunto para soportar múltiples archivos (PDF, JPG, PNG) por certificado"""
    certificate = models.ForeignKey(
        AbsenceCertificate, 
        on_delete=models.CASCADE, 
        related_name='documents', 
        verbose_name="Certificado"
    )
    file = models.FileField(upload_to=absence_document_path, max_length=255, verbose_name="Archivo (PDF / Imagen)",
                            validators=[validar_adjunto])
    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de Subida")

    class Meta:
        verbose_name = "Documento Adjunto de Ausencia"
        verbose_name_plural = "Documentos Adjuntos de Ausencia"

    def filename(self):
        return os.path.basename(self.file.name)


@receiver(pre_delete, sender=AbsenceCertificate)
def _limpiar_novedades_del_certificado(sender, instance, **kwargs):
    """Al borrar un certificado (desde la pantalla o desde el administrador) se van las novedades que él mismo generó;
    las que ya existían del sistema anterior quedan como estaban, sin certificado."""
    AttendanceRecord.objects.filter(certificate_id=instance.pk, auto_generated=True).delete()
    AttendanceRecord.objects.filter(certificate_id=instance.pk).update(certificate=None)


# =========================================================================
# IMPORTACIÓN DE DATOS DESDE CSV (migración desde el sistema anterior)
# =========================================================================
class ImportJob(models.Model):
    """Una importación: el archivo subido, cómo se asignaron las columnas y qué resultó.

    El contenido del CSV se guarda solo mientras se revisa; al importar (o cancelar) se borra,
    para no conservar datos personales de más. Queda el registro de quién importó qué y cuándo.
    """
    KIND_EMPLOYEES = 'employees'
    KIND_ABSENCES = 'absences'
    KIND_NOVELTIES = 'novelties'
    KIND_CHOICES = [
        (KIND_EMPLOYEES, 'Legajos'),
        (KIND_ABSENCES, 'Certificados de ausencia'),
        (KIND_NOVELTIES, 'Novedades de asistencia'),
    ]
    STATUS_CHOICES = [
        ('uploaded', 'En revisión'),
        ('applied', 'Importado'),
        ('cancelled', 'Cancelado'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, verbose_name="Tipo de datos")
    filename = models.CharField(max_length=255, verbose_name="Archivo")
    encoding = models.CharField(max_length=20, default='utf-8')
    delimiter = models.CharField(max_length=2, default=';')
    content = models.TextField(blank=True, default='')
    headers = models.JSONField(default=list)
    row_count = models.PositiveIntegerField(default=0, verbose_name="Filas")
    mapping = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='uploaded')
    summary = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='+', verbose_name="Cargado por")
    created_at = models.DateTimeField(default=timezone.now)
    applied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Importación"
        verbose_name_plural = "Importaciones"
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.get_kind_display()} · {self.filename} ({self.get_status_display()})"


# =========================================================================
# FERIADOS (días no laborables: un certificado no genera novedad en ellos)
# =========================================================================
class Holiday(models.Model):
    """Feriado o día no laborable. Se carga desde el administrador o con `manage.py cargar_feriados <csv>`.
    Cargarlos NO cambia nada de lo ya guardado: solo se tienen en cuenta cuando se carga o se edita un certificado
    (ver certificados.dias_del_periodo y certificados.sincronizar)."""
    date = models.DateField(unique=True, verbose_name="Fecha")
    name = models.CharField(max_length=100, verbose_name="Nombre")
    active = models.BooleanField(default=True, verbose_name="Activo",
                                 help_text="Desmarcalo para que deje de contar como no laborable en los certificados nuevos o editados.")

    class Meta:
        verbose_name = "Feriado"
        verbose_name_plural = "Feriados"
        ordering = ['date']

    def __str__(self):
        return f"{self.date:%d/%m/%Y} · {self.name}"
