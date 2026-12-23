"""Modelos de datos de Chronon RH (app «employees»).

Es el corazón del sistema: todo lo demás (vistas, formularios, importadores, admin) lee y escribe estas tablas.
Se agrupan así:

- Catálogos parametrizables: obra social, convenio, área, sector, motivo de baja.
- Legajo (Employee) y lo que cuelga de él: historial de ingresos, documentos, familia, idiomas, títulos,
  certificaciones, historial de puestos y casos.
- Novedades de asistencia (tipos, motivos, registros diarios y sus comprobantes) y certificados de ausencia,
  que generan novedades día por día (ver certificados.py).
- Recibos de sueldo y las tandas de carga masiva.
- Viáticos, feriados e importaciones desde CSV (migración desde el sistema anterior).

Los archivos subidos se guardan ordenados por legajo (ver ruta_legajo). Los datos sensibles (sueldo, banco, salud)
y los recibos se protegen con permisos propios definidos en Employee.Meta.permissions.
"""
import os
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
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
    """Catálogo de motivos de baja (renuncia, despido, fin de contrato...) que se elige al dar de baja un legajo."""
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
    """Legajo de una persona: datos personales, domicilio, laborales, de egreso y sensibles.

    Casi todo es opcional en la base porque los legajos migrados del sistema anterior vienen incompletos; los
    formularios (ver forms.py) son los que exigen lo indispensable al cargar uno nuevo.
    """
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

    # Laboral (área, sector, obra social y convenio salen de los catálogos de arriba; si se borra uno queda en blanco)
    # Texto del puesto. Es una copia del nombre del puesto asignado (puestos.PuestoAsignado): la escribe puestos/asignacion.py.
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
    # is_active = False significa que el legajo está dado de baja (junto con termination_date).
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

    # Foto del colaborador (se valida tipo y tamaño con validar_foto)
    photo = models.ImageField(upload_to=_subida_foto, max_length=255, verbose_name="Fotografía", blank=True, null=True,
                              validators=[validar_foto])
    # Miniatura cuadrada (320 px) centrada en la cara y el encuadre con que se hizo; los genera fotos.py al guardar.
    # El nombre (foto_miniatura_<hex>.jpg, único por escritura) no cumple la regex del importador del sistema anterior
    # (foto(-N).ext) a propósito.
    photo_thumb = models.ImageField(max_length=255, blank=True, null=True, editable=False,
                                    verbose_name="Miniatura de la foto")
    # {"x", "y", "lado", "origen": "cara" | "sin_cara" | "manual"}: ver fotos.py.
    photo_frame = models.JSONField(blank=True, null=True, editable=False, verbose_name="Encuadre de la foto")

    # Los documentos no son un campo del legajo: son varios por persona y viven en el modelo EmployeeDocument.

    # Migración del sistema anterior (SQL Server: bd_RRHH + bd_SyeGral).
    # legacy_id permite reconocer el legajo si se vuelve a correr la importación.
    legacy_id = models.CharField(max_length=30, blank=True, default='', db_index=True,
                                 verbose_name="Código en el sistema anterior")
    legacy_data = models.JSONField(default=dict, blank=True, verbose_name="Datos del sistema anterior",
                                   help_text="Columnas del sistema anterior que no tienen un campo propio (se guardan tal cual).")

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.last_name}, {self.first_name}" + (f" ({self.position})" if self.position else "")

    # Encuadre que el formulario pidió para el próximo save(): None, 'auto' o un dict {"x", "y", "lado"} (manual).
    _encuadre_pedido = None
    _foto_cargada = ''

    @classmethod
    def from_db(cls, db, field_names, values):
        """Recuerda con qué foto vino de la base, para saber en save() si cambió."""
        instancia = super().from_db(db, field_names, values)
        # Si la consulta no trajo la foto (only/defer) no se la pide a la base: no hay nada que comparar y save() no
        # regenera nada por su cuenta.
        if 'photo' in instancia.__dict__:
            instancia._foto_cargada = getattr(instancia.photo, 'name', '') or ''
        return instancia

    def refresh_from_db(self, *args, **kwargs):
        """Al releer de la base, la foto releída pasa a ser «la que vino de la base» (si no, un save() posterior creería que
        cambió y pisaría un encuadre manual con el automático)."""
        super().refresh_from_db(*args, **kwargs)
        if 'photo' in self.__dict__:
            self._foto_cargada = getattr(self.photo, 'name', '') or ''

    @property
    def foto_url(self):
        """Dirección de la foto para mostrar: la miniatura si existe, si no la original, y '' si no hay foto."""
        if not (self.photo and self.photo.name):
            return ''
        if self.photo_thumb and self.photo_thumb.name:
            return self.photo_thumb.url
        return self.photo.url

    def save(self, *args, **kwargs):
        """Guarda y, aparte del guardado, mantiene la miniatura de la foto. Si la miniatura falla el legajo igual queda guardado.
        El trabajo con archivos va en transaction.on_commit: si la transacción se deshace (formulario inválido, importador en
        simulación) no queda nada escrito ni borrado; fuera de una transacción corre en el acto."""
        campos = kwargs.get('update_fields')
        super().save(*args, **kwargs)
        pedido, self._encuadre_pedido = self._encuadre_pedido, None
        if campos is not None and 'photo' not in campos:
            return
        # Si la foto no vino de la base (only/defer) no se regenera nada, salvo que el formulario lo haya pedido.
        if 'photo' not in self.__dict__ and pedido is None:
            return
        transaction.on_commit(lambda: self._trabajar_miniatura(pedido), robust=True)

    def _trabajar_miniatura(self, pedido):
        """Genera, regenera o borra la miniatura según la foto y el encuadre pedido. Nunca lanza."""
        try:
            from . import fotos
            nombre = (self.photo.name if self.photo else '') or ''
            cambio = nombre != self._foto_cargada
            # Una miniatura que ya no está en disco (la borró otro guardado con datos más nuevos) cuenta como que no hay.
            hay_miniatura = bool(self.photo_thumb and self.photo_thumb.name
                                 and self.photo_thumb.storage.exists(self.photo_thumb.name))
            if not nombre:
                if self.photo_thumb:
                    fotos.borrar_miniatura(self)
            elif cambio:
                fotos.actualizar_miniatura(self, foto_nueva=True)
            elif isinstance(pedido, dict):
                # Va antes que «no hay miniatura»: un ajuste a mano sobre un legajo que todavía no la tenía no se pierde.
                fotos.actualizar_miniatura(self, pedido)
            elif not hay_miniatura or pedido == 'auto':
                fotos.actualizar_miniatura(self)
            self._foto_cargada = nombre
        except Exception:
            import logging
            logging.getLogger(__name__).warning('Falló la miniatura de la foto del legajo %s', self.pk, exc_info=True)

    def registrar_reingreso(self, hire_date, employee_leg=None, position=None, notes=''):
        """La persona vuelve a entrar: el período que terminó pasa al historial de ingresos y el legajo queda activo con la
        fecha de ingreso nueva (y, si se indica, con otro número de legajo y otro puesto). Devuelve el período archivado."""
        from django.core.exceptions import ValidationError
        # Solo se puede reingresar a alguien que tenga la baja cargada.
        if self.is_active and not self.termination_date:
            raise ValidationError('El legajo está activo: para registrar un reingreso primero tiene que tener la baja.')
        if self.termination_date and hire_date <= self.termination_date:
            raise ValidationError('La fecha del reingreso tiene que ser posterior a la fecha de egreso anterior.')
        # 1) Se archiva el ingreso que terminó, con el número de legajo y el puesto que tenía.
        periodo = EmploymentPeriod.objects.create(
            employee=self, employee_leg=self.employee_leg or '', hire_date=self.hire_date,
            termination_date=self.termination_date, termination_reason_rel=self.termination_reason_rel,
            termination_notes=self.termination_notes, position=self.position, notes=notes)
        # 2) El legajo pasa a ser el del ingreso nuevo: se limpian los datos de la baja y se reactiva.
        if employee_leg:
            self.employee_leg = employee_leg
        if position is not None:
            self.position = position
        self.hire_date = hire_date
        self.termination_date = None
        self.termination_reason_rel = None
        self.termination_notes = ''
        self.is_active = True
        # full_clean valida unicidades (p. ej. que el legajo nuevo no lo use otra persona) antes de guardar.
        self.full_clean()
        self.save()
        return periodo

    class Meta:
        verbose_name = "Legajo"
        verbose_name_plural = "Legajos"
        ordering = ['last_name', 'first_name']
        # Permisos propios: los chequean las vistas y las plantillas para ocultar sueldo/banco/salud, recibos y exportaciones.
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
        """El egreso no puede ser anterior al ingreso."""
        from django.core.exceptions import ValidationError
        if self.hire_date and self.termination_date and self.termination_date < self.hire_date:
            raise ValidationError({'termination_date': 'La fecha de egreso no puede ser anterior a la de ingreso.'})


def ruta_legajo(employee, *partes):
    """Carpeta ordenada de cada legajo dentro de media: legajos/<nro de legajo o id>/<partes...>.

    Todo lo de una persona queda junto: foto, documentos/, recibos/<año>/, novedades/<año>/, licencias/.
    La usan la migración del sistema anterior y las subidas nuevas.
    """
    import re
    # Si todavía no hay número de legajo se usa el id (o «sin-numero» si el legajo ni se guardó).
    # Se dejan solo letras, números, guion y guion bajo para que sea un nombre de carpeta seguro.
    respaldo = f"id{employee.pk}" if employee.pk else "sin-numero"
    clave = (employee.employee_leg or respaldo).strip()
    clave = re.sub(r'[^A-Za-z0-9_-]+', '-', clave).strip('-') or respaldo
    return '/'.join(('legajos', clave) + tuple(p.strip('/') for p in partes if p))


def _subida_documento(instance, filename):
    """upload_to de EmployeeDocument: legajos/<nro>/documentos/<archivo>."""
    return ruta_legajo(instance.employee, 'documentos', filename)


def _subida_recibo(instance, filename):
    """upload_to de PaySlip: legajos/<nro>/recibos/<año>/<archivo> (el año sale del mes liquidado)."""
    anio = str(instance.period.year) if instance.period else 'sin-fecha'
    return ruta_legajo(instance.employee, 'recibos', anio, filename)


def _subida_novedad(instance, filename):
    """upload_to de AttendanceDocument: legajos/<nro>/novedades/<año>/<archivo>."""
    return ruta_legajo(instance.employee, 'novedades', str(instance.date.year) if instance.date else 'sin-fecha', filename)


# Primera carpeta (dentro de la ruta del legajo) que solo ve quien tiene employees.view_payslips: la usa media_view
# para negar el acceso a los recibos aunque alguien conozca la URL.
CARPETA_RECIBOS = 'recibos'


# --- MODELO CONFIGURACIÓN EMPRESA ---
class CompanySettings(models.Model):
    """Configuración general de la empresa (nombre y logo). Es un registro único: siempre se usa el de id 1."""
    company_name = models.CharField(max_length=100, default="Cronon", verbose_name="Nombre de la Empresa")
    logo = models.ImageField(upload_to='company/', blank=True, null=True, verbose_name="Logo de la Empresa (JPG/PNG)")

    def save(self, *args, **kwargs):
        # Patrón Singleton: Forzamos el ID 1 para que sea un registro único
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        """Devuelve la configuración única, creándola con los valores por defecto si todavía no existe."""
        obj, created = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return "Configuración General de la Empresa"



# =========================================================================
# MODELO RELACIONADO PARA SOPORTAR MÚLTIPLES DOCUMENTOS POR LEGAJO
# =========================================================================
class EmployeeDocument(models.Model):
    """Documento (PDF o imagen) de un legajo: DNI, alta temprana, título, etc. Cada persona puede tener varios."""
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
    # Tipo de documento (Alta temprana, DNI, CUIL, DDJJ domicilio, Normas de la empresa, ...) y fecha del documento.
    # original_name y legacy_key vienen de la migración (nombre del archivo viejo y su clave, para no duplicar al reimportar).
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
        """Solo el nombre del archivo, sin la carpeta (para mostrar en pantalla)."""
        return os.path.basename(self.document.name)


# =========================================================================
# FAMILIA, FORMACIÓN E HISTORIAL (del sistema anterior; se pueden seguir cargando desde el admin)
# =========================================================================
class FamilyMember(models.Model):
    """Integrante del grupo familiar de un legajo (hijos, cónyuge...). `order` conserva el orden del sistema anterior."""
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
    """Idioma que maneja la persona y si lo habla y/o lo escribe. Un idioma por legajo (no se repite)."""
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
    """Título de estudio de la persona y la institución que lo otorgó."""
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
    """Certificación o curso que tiene la persona (no confundir con AbsenceCertificate, que es de ausencias)."""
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
    """Cambio de puesto que vino del sistema anterior: desde qué fecha la persona ocupó ese puesto (texto). Los cambios nuevos se
    registran en puestos.CambioPuesto."""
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
    # `number` es correlativo dentro de cada legajo (el par legajo + número no se repite).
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
    """Anotación dentro de un caso; `user` es el nombre de quien la escribió, como texto (viene del sistema anterior)."""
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
# Motivos fijos de un certificado de ausencia. Los usan AbsenceCertificate.reason y LeaveType.certificate_reason.
MOTIVOS_AUSENCIA = [
    ('ENFERMEDAD', 'Enfermedad / Licencia Médica'),
    ('FAMILIAR', 'Atención de Familiar'),
    ('ESTUDIO', 'Licencia por Examen / Estudio'),
    ('MUDANZA', 'Mudanza'),
    ('OTRO', 'Otro Motivo'),
]

# Cuánto faltó la persona con un tipo de novedad. Toda ausencia (total o parcial) queda como certificado en el módulo
# Certificados, tenga comprobante o no (criterio de RRHH, 12/2026). Ver ausentismo.py.
CLASES_AUSENTISMO = [
    ('', 'No es ausentismo'),
    ('TOTAL', 'Ausencia total (día completo)'),
    ('PARCIAL', 'Ausencia parcial'),
]


class LeaveType(models.Model):
    """Tipo de novedad: catálogo del sistema anterior (59 motivos) ampliable desde el admin."""
    code = models.IntegerField(unique=True, null=True, blank=True, verbose_name="Código del sistema anterior")
    # Los tres «marks_*» indican cómo cuenta el tipo en los reportes (ausencia, llegada tarde, retiro anticipado).
    name = models.CharField(max_length=100, verbose_name="Tipo de novedad")
    color = models.CharField(max_length=7, blank=True, default='', verbose_name="Color (#rrggbb)")
    active = models.BooleanField(default=True, verbose_name="En uso")
    certificate_reason = models.CharField(
        max_length=50, blank=True, default='', choices=MOTIVOS_AUSENCIA, verbose_name="Es una licencia con certificado (motivo)",
        help_text="Si lo completás, este tipo se carga como una ausencia con certificado (con sus archivos): el certificado "
                  "genera una novedad por cada día hábil y el legajo la muestra agrupada por período.")
    marks_absence = models.BooleanField(default=False, verbose_name="Cuenta como ausencia")
    marks_late = models.BooleanField(default=False, verbose_name="Marca llegada tarde")
    marks_early = models.BooleanField(default=False, verbose_name="Marca retiro antes de hora")
    absence_kind = models.CharField(
        max_length=8, blank=True, default='', choices=CLASES_AUSENTISMO, verbose_name="Ausentismo",
        help_text="Total o parcial: cada novedad de este tipo queda con su certificado en «Novedades y certificados» (con o sin "
                  "comprobante). Las totales de días seguidos se agrupan en un solo certificado; las parciales van una por día.")
    # Unificación de tipos: un tipo heredado (o repetido) se carga como el tipo vigente, con este motivo si la fila no trae otro.
    replaced_by = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                    verbose_name="Se carga como",
                                    help_text="Tipo vigente que lo reemplaza (las importaciones y la unificación usan ese).")
    replaced_reason = models.ForeignKey('NoveltyReason', on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
                                        verbose_name="Con el motivo",
                                        help_text="Motivo que se pone al reemplazarlo, si la novedad no tiene uno.")

    class Meta:
        verbose_name = "Tipo de novedad"
        verbose_name_plural = "Tipos de novedad"
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def clase_ausentismo(self):
        """'TOTAL', 'PARCIAL' o '' (no es ausentismo). Un tipo que es licencia con certificado y no se clasificó es total."""
        return self.absence_kind or ('TOTAL' if self.certificate_reason else '')


class NoveltyReason(models.Model):
    """Motivo de una novedad («Enfermedad», «Mudanza»...): lista administrable. «Otros» pide un detalle escrito."""
    name = models.CharField(max_length=100, unique=True, verbose_name="Motivo")
    active = models.BooleanField(default=True, verbose_name="Activo",
                                 help_text="Los motivos inactivos no se ofrecen para cargas nuevas, pero las novedades viejas los conservan.")
    requires_detail = models.BooleanField(default=False, verbose_name="Pide detalle",
                                          help_text="Por ejemplo «Otros»: obliga a escribir el detalle de la novedad.")
    requires_document = models.BooleanField(default=False, verbose_name="Lleva comprobante",
                                            help_text="Si una ausencia con este motivo no tiene archivo, figura como «pendiente de "
                                                      "certificado» en «Certificados de ausencia».")

    class Meta:
        verbose_name = "Motivo de novedad"
        verbose_name_plural = "Motivos de novedad"
        ordering = ['name']

    def clean(self):
        """Impide nombres repetidos ignorando mayúsculas y tildes (el unique de la base no alcanza)."""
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
    # Horarios y marcas: los completa la carga manual, la importación o un proceso automático; auto_* indica que el sistema los puso solo.
    time_in = models.TimeField(blank=True, null=True, verbose_name="Entrada")
    time_out = models.TimeField(blank=True, null=True, verbose_name="Salida")
    hours = models.CharField(max_length=8, blank=True, default='', verbose_name="Horas (hh:mm)")
    late_arrival = models.BooleanField(default=False, verbose_name="Llegó tarde")
    early_departure = models.BooleanField(default=False, verbose_name="Se retiró antes")
    auto_arrival = models.BooleanField(default=False, verbose_name="Entrada automática")
    auto_exit = models.BooleanField(default=False, verbose_name="Salida automática")
    # null = no se sabe si era día laborable (datos migrados).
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
        """Si el motivo exige detalle («Otros»), el detalle no puede quedar vacío."""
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
        """Nombre para mostrar: el original si se conoce, si no el del archivo guardado."""
        return self.original_name or os.path.basename(self.file.name)


# =========================================================================
# RECIBOS DE SUELDO (solo con el permiso employees.view_payslips)
# =========================================================================
class PaySlip(models.Model):
    """Recibo de sueldo de una persona en una liquidación. Solo lo ve quien tiene el permiso employees.view_payslips.

    No puede haber dos recibos con la misma liquidación (label) para el mismo legajo.
    """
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
    # Un elemento por archivo subido: a qué legajo se asigna y si tuvo algún error (lo arma recibos_carga.py).
    items = models.JSONField(default=list, blank=True)
    # uploaded -> (applied | cancelled). Una vez aplicada o cancelada ya no se toca.
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='uploaded')
    # Resultado de aplicar la tanda (cuántos recibos se crearon, reemplazaron, etc.).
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
    """Lote de rendición de viáticos (viene del sistema anterior); agrupa las ExpenseReport de cada persona."""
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
    """Lo rendido por una persona en un lote de viáticos: período, monto y detalle. Una por persona y lote."""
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
    """Certificado de ausencia: período en que la persona faltó, con su motivo y sus archivos adjuntos.

    Al guardarlo se generan las novedades de asistencia de cada día hábil del período (ver certificados.sincronizar).
    """
    REASON_CHOICES = MOTIVOS_AUSENCIA

    employee = models.ForeignKey(
        'Employee',
        on_delete=models.CASCADE,
        related_name='absence_certificates',
        verbose_name="Empleado"
    )
    # Motivo de la lista fija vieja (se conserva en los certificados del historial); los nuevos llevan además `motivo`.
    reason = models.CharField(max_length=50, choices=REASON_CHOICES, blank=True, default='', verbose_name="Motivo (lista vieja)")
    motivo = models.ForeignKey('NoveltyReason', on_delete=models.PROTECT, null=True, blank=True, related_name='certificates',
                               verbose_name="Motivo",
                               help_text="El motivo de la novedad (Enfermedad, Cita Médica, Sin justificar...).")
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
        """Valida que el período tenga sentido (fin no anterior al inicio)."""
        # La fecha de fin no puede ser anterior a la de inicio
        if self.start_date and self.end_date and self.end_date < self.start_date:
            from django.core.exceptions import ValidationError
            raise ValidationError({'end_date': 'La fecha de fin no puede ser anterior a la de inicio.'})

    def __str__(self):
        return f"Ausencia: {self.employee.last_name}, {self.employee.first_name} ({self.start_date} al {self.end_date})"

    def motivo_texto(self):
        """El motivo para mostrar: el de la lista de motivos o, en los certificados viejos, el de la lista fija."""
        if self.motivo_id:
            return self.motivo.name
        return self.get_reason_display() if self.reason else ''

    def pendiente(self):
        """True si le falta el comprobante: no tiene archivos (ni propios ni en sus novedades) y su motivo lo lleva.
        Usa `documents.all()` (conviene traerlo con prefetch_related)."""
        return (not self.documents.all() and self.lleva_comprobante()
                and not AttendanceDocument.objects.filter(record__certificate=self).exists())

    def lleva_comprobante(self):
        """True si el motivo lleva comprobante (sin motivo: si es una ausencia total)."""
        if self.motivo_id:
            return self.motivo.requires_document
        return bool(self.leave_type_id and self.leave_type.clase_ausentismo == 'TOTAL')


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
        """Solo el nombre del archivo, sin la carpeta."""
        return os.path.basename(self.file.name)


@receiver(pre_delete, sender=AbsenceCertificate)
def _limpiar_novedades_del_certificado(sender, instance, **kwargs):
    """Al borrar un certificado (desde la pantalla o desde el administrador) se van las novedades que él mismo generó;
    las que ya existían del sistema anterior quedan como estaban, sin certificado."""
    # Se hace en pre_delete (y no con el CASCADE) porque las novedades apuntan al certificado con SET_NULL.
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
    # Texto completo del CSV mientras la importación está en revisión (se vacía al aplicar o cancelar).
    content = models.TextField(blank=True, default='')
    headers = models.JSONField(default=list)
    row_count = models.PositiveIntegerField(default=0, verbose_name="Filas")
    # mapping: qué columna del CSV va a qué campo; options: opciones elegidas en la pantalla de importación.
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
