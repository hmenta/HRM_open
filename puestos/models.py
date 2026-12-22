"""Modelos de Puestos: descripción de puestos, su valuación por factores, el diccionario de competencias y la evaluación de
competencias de cada colaborador.

Qué es cada cosa:
  * Factor / FactorNivel: la matriz de valuación (los 13 factores con sus niveles). CONFIDENCIAL: guarda ponderaciones y puntos.
    Se cargan solo desde los Excel (`manage.py importar_puestos`) y se editan desde Compensaciones; no se registran en /admin/.
  * Competencia: el diccionario (habilidades blandas por grupo y las de Calidad / Medio ambiente).
  * Puesto y sus hijos (funciones, factores marcados, competencias requeridas).
  * PuestoAsignado / EvaluacionCompetencia: qué puesto tiene cada colaborador y cómo cumple cada factor o competencia.
  * CambioPuesto: el registro de cada cambio de puesto. Se asigna siempre con `puestos/asignacion.py`, que además lo anota.

Los puntos NO se guardan en el puesto: se calculan al vuelo (ver puestos/valuacion.py) a partir de los niveles marcados, así que si
Compensaciones cambia la matriz, todos los puestos quedan al día. La única excepción es `Puesto.puntos_referencia`, que es el dato del
ranking para puestos que todavía no tienen valuación propia.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Factor(models.Model):
    """Un factor de valuación (educación, idioma, ..., complejidad). Hay uno por cada (sub)factor de la planilla.

    CONFIDENCIAL (ponderación y puntos). Sin permisos propios de Django (`default_permissions = ()`): se muestran y editan solo con
    los permisos de Compensaciones, no con los permisos estándar de modelo.
    """
    codigo = models.SlugField('Código', max_length=40, unique=True)
    nombre = models.CharField('Nombre', max_length=150)
    grupo = models.CharField('Grupo', max_length=100, blank=True, help_text='Por ejemplo «Liderazgo de personal» para sus tres subfactores.')
    orden = models.PositiveSmallIntegerField('Orden', default=0)
    cantidad_niveles = models.PositiveSmallIntegerField('Cantidad de niveles', default=5)
    ponderacion = models.DecimalField('Ponderación', max_digits=6, decimal_places=4, default=Decimal('0'),
                                      help_text='0,10 = 10 % de los puntos totales.')
    nivel_1_puntua = models.BooleanField('El nivel 1 suma puntos', default=False)
    es_competencias = models.BooleanField('Se valúa por competencias', default=False,
                                          help_text='Habilidades blandas: no se marca un nivel, suman las competencias elegidas.')

    class Meta:
        verbose_name = 'factor de valuación'
        verbose_name_plural = 'factores de valuación'
        ordering = ('orden', 'id')
        default_permissions = ()

    def __str__(self):
        return self.nombre


class FactorNivel(models.Model):
    """Un nivel de un factor: su texto y los puntos que suma. CONFIDENCIAL (puntos), sin permisos propios como `Factor`."""
    factor = models.ForeignKey(Factor, verbose_name='Factor', on_delete=models.CASCADE, related_name='niveles')
    numero = models.PositiveSmallIntegerField('Nivel')
    descripcion = models.TextField('Descripción', blank=True)
    ejemplo = models.TextField('Ejemplos', blank=True, help_text='Las líneas «Ej.: ...» que siguen al nivel en la planilla.')
    puntos = models.DecimalField('Puntos', max_digits=8, decimal_places=3, default=Decimal('0'))

    class Meta:
        verbose_name = 'nivel de factor'
        verbose_name_plural = 'niveles de factores'
        ordering = ('factor__orden', 'numero')
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=('factor', 'numero'), name='puestos_factornivel_unico')]

    def __str__(self):
        # Nunca incluye los puntos: este texto aparece en listas desplegables y en el admin.
        return f'{self.factor.nombre} - nivel {self.numero}'


class Competencia(models.Model):
    """Una competencia del diccionario (habilidades blandas y de Calidad / Medio ambiente)."""
    class Grupo(models.TextChoices):
        TODOS = 'todos', 'Aplican a todos los colaboradores'
        LIDERAZGO = 'liderazgo', 'Aplican a posiciones que implican liderazgo de equipos'
        CALIDAD = 'calidad', 'Calidad / Medio ambiente'

    # Qué significa cada nivel requerido en las competencias de Calidad / Medio ambiente (criterio de RRHH).
    NIVELES_CALIDAD = {1: 'A desarrollar', 2: 'Básico', 3: 'Necesario', 4: 'Indispensable', 5: 'Crítico'}

    nombre = models.CharField('Nombre', max_length=150, unique=True)
    definicion = models.TextField('Definición', blank=True)
    grupo = models.CharField('Grupo', max_length=12, choices=Grupo.choices, default=Grupo.TODOS)
    orden = models.PositiveSmallIntegerField('Orden', default=0)

    class Meta:
        verbose_name = 'competencia'
        verbose_name_plural = 'competencias'
        ordering = ('grupo', 'orden', 'nombre')

    def __str__(self):
        return self.nombre


class Puesto(models.Model):
    """Descripción de un puesto de trabajo (la hoja «Descripción del Puesto» del modelo) más su valuación."""
    class Estado(models.TextChoices):
        VIGENTE = 'vigente', 'Descripto'
        PENDIENTE = 'pendiente', 'Pendiente de descripción'

    nombre = models.CharField('Puesto', max_length=200)
    area = models.CharField('Área', max_length=100, blank=True)
    departamento = models.CharField('Departamento', max_length=100, blank=True)
    codigo = models.CharField('Código', max_length=40, blank=True)
    categoria_convenio = models.CharField('Categoría de convenio', max_length=100, blank=True)
    fecha_relevamiento = models.DateField('Fecha de relevamiento', null=True, blank=True)
    realizada_por = models.CharField('Descripción realizada por', max_length=200, blank=True)
    resumen = models.TextField('Resumen general de la posición', blank=True)
    objetivo = models.TextField('Objetivo del puesto', blank=True)
    supervisor_inmediato = models.CharField('Supervisor inmediato', max_length=200, blank=True)
    asistente = models.CharField('Asistente', max_length=200, blank=True)
    subordinados = models.CharField('Subordinados', max_length=300, blank=True)
    estado = models.CharField('Estado', max_length=10, choices=Estado.choices, default=Estado.VIGENTE)
    # CONFIDENCIAL: puntos del ranking de los puestos que todavía no tienen valuación propia. Solo con ver_compensaciones.
    puntos_referencia = models.DecimalField('Puntos de referencia (ranking)', max_digits=8, decimal_places=3, null=True, blank=True)
    archivo_origen = models.CharField('Archivo de origen', max_length=255, blank=True)
    creado = models.DateTimeField(auto_now_add=True)
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'puesto'
        verbose_name_plural = 'puestos'
        ordering = ('area', 'departamento', 'nombre')

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        """Al cambiar el nombre, actualiza el texto del puesto en los legajos que lo tienen (`Employee.position`)."""
        super().save(*args, **kwargs)
        from employees.models import Employee
        texto = self.nombre[:Employee._meta.get_field('position').max_length]
        Employee.objects.filter(puesto_asignado__puesto=self).exclude(position=texto).update(position=texto)


class PuestoFuncion(models.Model):
    """Una función o responsabilidad del puesto (punto 3 de la descripción)."""
    puesto = models.ForeignKey(Puesto, verbose_name='Puesto', on_delete=models.CASCADE, related_name='funciones')
    orden = models.PositiveSmallIntegerField('Orden', default=0)
    texto = models.TextField('Función')

    class Meta:
        verbose_name = 'función del puesto'
        verbose_name_plural = 'funciones del puesto'
        ordering = ('puesto', 'orden', 'id')

    def __str__(self):
        return self.texto[:60]


class PuestoFactor(models.Model):
    """El nivel marcado de un factor para un puesto (null = sin marcar: la valuación queda incompleta)."""
    puesto = models.ForeignKey(Puesto, verbose_name='Puesto', on_delete=models.CASCADE, related_name='factores')
    factor = models.ForeignKey(Factor, verbose_name='Factor', on_delete=models.CASCADE, related_name='marcas')
    nivel = models.ForeignKey(FactorNivel, verbose_name='Nivel', on_delete=models.SET_NULL, null=True, blank=True, related_name='marcas')
    especificacion = models.TextField('Especialidad / Especificación', blank=True)

    class Meta:
        verbose_name = 'factor del puesto'
        verbose_name_plural = 'factores del puesto'
        ordering = ('puesto', 'factor__orden')
        constraints = [models.UniqueConstraint(fields=('puesto', 'factor'), name='puestos_puestofactor_unico')]

    def __str__(self):
        return f'{self.puesto} - {self.factor}'


class PuestoCompetencia(models.Model):
    """Una competencia requerida por el puesto, con su nivel (1 a 5). Las blandas y las de Calidad se distinguen por `competencia.grupo`."""
    puesto = models.ForeignKey(Puesto, verbose_name='Puesto', on_delete=models.CASCADE, related_name='competencias')
    competencia = models.ForeignKey(Competencia, verbose_name='Competencia', on_delete=models.CASCADE, related_name='puestos')
    nivel_requerido = models.PositiveSmallIntegerField('Nivel requerido', choices=[(n, str(n)) for n in range(1, 6)])
    orden = models.PositiveSmallIntegerField('Orden', default=0)

    class Meta:
        verbose_name = 'competencia del puesto'
        verbose_name_plural = 'competencias del puesto'
        ordering = ('puesto', 'orden', 'id')
        constraints = [models.UniqueConstraint(fields=('puesto', 'competencia'), name='puestos_puestocompetencia_unico')]

    def __str__(self):
        return f'{self.puesto} - {self.competencia} ({self.nivel_requerido})'


class PuestoAsignado(models.Model):
    """El puesto que ocupa un colaborador (uno solo por legajo).

    No se crea ni se modifica a mano: `asignacion.asignar` lo cambia, lo registra en `CambioPuesto` y copia el nombre al legajo.
    El borrado de un puesto arrastra estas asignaciones (CASCADE): la pantalla de borrado muestra antes cuántos legajos tiene
    asignados y pide confirmación (y `asignacion.borrar_puesto` deja registrado que quedaron sin puesto).
    """
    employee = models.OneToOneField('employees.Employee', verbose_name='Colaborador', on_delete=models.CASCADE, related_name='puesto_asignado')
    puesto = models.ForeignKey(Puesto, verbose_name='Puesto', on_delete=models.CASCADE, related_name='asignaciones')
    desde = models.DateField('Desde', null=True, blank=True)
    actualizado = models.DateTimeField(auto_now=True)
    actualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='Actualizado por', on_delete=models.SET_NULL,
                                        null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = 'puesto asignado'
        verbose_name_plural = 'puestos asignados'
        ordering = ('puesto', 'employee__last_name', 'employee__first_name')

    def __str__(self):
        return f'{self.employee} - {self.puesto}'


class CambioPuesto(models.Model):
    """Registro de los cambios de puesto de un colaborador: qué cambió, desde cuándo rige, quién lo cargó y cuándo.

    Lo escribe solo `asignacion.asignar`; no se edita desde ninguna pantalla. Guarda también los nombres como texto, para que se siga
    entendiendo si después se renombra o se borra el puesto (o el usuario).
    """
    class Tipo(models.TextChoices):
        ALTA = 'alta', 'Puesto asignado'
        CAMBIO = 'cambio', 'Cambio de puesto'
        FECHA = 'fecha', 'Cambio de fecha'
        QUITA = 'quita', 'Sin puesto'

    employee = models.ForeignKey('employees.Employee', verbose_name='Colaborador', on_delete=models.CASCADE, related_name='cambios_puesto')
    tipo = models.CharField('Qué cambió', max_length=10, choices=Tipo.choices)
    anterior = models.ForeignKey(Puesto, verbose_name='Puesto anterior', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    anterior_nombre = models.CharField('Puesto anterior (texto)', max_length=200, blank=True)
    desde_anterior = models.DateField('Desde (anterior)', null=True, blank=True)
    nuevo = models.ForeignKey(Puesto, verbose_name='Puesto nuevo', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    nuevo_nombre = models.CharField('Puesto nuevo (texto)', max_length=200, blank=True)
    desde = models.DateField('Desde', null=True, blank=True)
    origen = models.CharField('Dónde se cargó', max_length=60, blank=True)
    registrado = models.DateTimeField('Registrado', default=timezone.now)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='Usuario', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='+')
    usuario_nombre = models.CharField('Usuario (texto)', max_length=150, blank=True)

    class Meta:
        verbose_name = 'cambio de puesto registrado'
        verbose_name_plural = 'cambios de puesto registrados'
        ordering = ('-registrado', '-id')
        default_permissions = ()

    def __str__(self):
        return f'{self.employee}: {self.anterior_nombre or "sin puesto"} → {self.nuevo_nombre or "sin puesto"}'


class EvaluacionCompetencia(models.Model):
    """Cómo cumple un colaborador un factor O una competencia del puesto que tiene asignado.

    Exactamente uno de `factor` y `competencia` está cargado (restricción de la base). Sin fila, o con `estado` vacío, = sin evaluar.
    Si el colaborador cambia de puesto las filas del puesto anterior quedan guardadas (por eso se guarda también `puesto`).
    """
    class Estado(models.TextChoices):
        CUMPLE = 'cumple', 'Cumple'
        EN_PROCESO = 'en_proceso', 'En proceso'
        NO_CUMPLE = 'no_cumple', 'No cumple'
        NO_REQUIERE = 'no_requiere', 'No requiere'

    employee = models.ForeignKey('employees.Employee', verbose_name='Colaborador', on_delete=models.CASCADE, related_name='evaluaciones_competencias')
    puesto = models.ForeignKey(Puesto, verbose_name='Puesto', on_delete=models.CASCADE, related_name='evaluaciones')
    # PROTECT: borrar un factor o una competencia del diccionario (por ejemplo desde /admin/ al limpiar duplicados) NO puede llevarse
    # puestas las evaluaciones ya cargadas de los colaboradores; primero hay que decidir qué hacer con ellas.
    factor = models.ForeignKey(Factor, verbose_name='Factor', on_delete=models.PROTECT, null=True, blank=True, related_name='evaluaciones')
    competencia = models.ForeignKey(Competencia, verbose_name='Competencia', on_delete=models.PROTECT, null=True, blank=True, related_name='evaluaciones')
    estado = models.CharField('Estado', max_length=12, choices=Estado.choices, blank=True, default='')
    observacion = models.TextField('Observación', blank=True)
    actualizado = models.DateTimeField(auto_now=True)
    actualizado_por = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='Actualizado por', on_delete=models.SET_NULL,
                                        null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = 'evaluación de competencia'
        verbose_name_plural = 'evaluaciones de competencias'
        ordering = ('employee', 'puesto', 'id')
        constraints = [
            models.CheckConstraint(
                check=(Q(factor__isnull=False, competencia__isnull=True) | Q(factor__isnull=True, competencia__isnull=False)),
                name='puestos_evaluacion_factor_o_competencia'),
            models.UniqueConstraint(fields=('employee', 'puesto', 'factor'), condition=Q(factor__isnull=False),
                                    name='puestos_evaluacion_unica_factor'),
            models.UniqueConstraint(fields=('employee', 'puesto', 'competencia'), condition=Q(competencia__isnull=False),
                                    name='puestos_evaluacion_unica_competencia'),
        ]

    def __str__(self):
        return f'{self.employee} - {self.factor or self.competencia}: {self.get_estado_display() or "sin evaluar"}'
