"""Perfiles de permisos: grupos de Django con permisos REALES (la fuente de verdad siguen siendo los permisos de Django).

Un perfil es solo un paquete de permisos que se le asigna a un usuario desde /admin/ (Usuarios -> Grupos). No hay una segunda lógica de
"roles": las vistas siguen preguntando `user.has_perm(...)`. Nunca se consultan los grupos por nombre.

¿Por qué un `post_migrate` y no una migración de datos (RunPython)?
  * Una migración de datos corre con el estado histórico de las apps en ESE punto del plan: los permisos de `employees`/`recruitment`
    (incluidos los de migraciones que se agreguen después) todavía pueden no existir, porque Django los crea recién al terminar `migrate`.
  * El `post_migrate` corre cuando ya están todas las tablas y todos los modelos finales; antes de armar los grupos se llama a
    `create_permissions` para cada app, así que funciona aunque los permisos todavía no estén creados (base nueva, pruebas, etc.).
  * Es idempotente: se corre en cada despliegue (el contenedor hace `migrate` al arrancar).

Reglas de seguridad de la sincronización automática:
  * No toca usuarios, ni permisos directos de usuarios, ni ningún grupo que no sea uno de estos cinco.
  * En `migrate` solo CREA los perfiles que faltan. Si RRHH ajustó un perfil desde /admin/, no se le pisa.
  * `manage.py asegurar_perfiles` agrega los permisos que falten a los perfiles existentes (nunca saca); con `--exacto` deja cada perfil
    idéntico a esta definición.
Ningún perfil incluye permisos de `auth` (usuarios/grupos) ni `is_staff`/`is_superuser`: dar acceso a /admin/ sigue siendo una decisión aparte.
"""
from django.apps import apps as global_apps
from django.contrib.auth.management import create_permissions
from django.db import connections, router

PERFIL_ADMINISTRACION = 'RRHH · Administración'
PERFIL_OPERACION = 'RRHH · Operación'
PERFIL_RECLUTAMIENTO = 'RRHH · Reclutamiento'
PERFIL_CONSULTA = 'RRHH · Consulta'
# Perfil aparte para la información CONFIDENCIAL de compensaciones (puntos, grados y valores salariales). No lo incluye ningún otro perfil.
PERFIL_COMPENSACIONES = 'RRHH · Compensaciones'
NOMBRES_PERFILES = (PERFIL_ADMINISTRACION, PERFIL_OPERACION, PERFIL_RECLUTAMIENTO, PERFIL_CONSULTA, PERFIL_COMPENSACIONES)

# Apps que reparten los perfiles de RRHH. `puestos` entra en Administración (todo) y en Operación/Consulta (solo ver).
APPS_RRHH = ('core', 'employees', 'recruitment', 'puestos')
# `compensaciones` NO está en APPS_RRHH a propósito: solo la lleva el perfil «RRHH · Compensaciones».
APPS_COMPENSACIONES = ('compensaciones',)
# Modelos de puestos que guardan puntos/ponderaciones: ni Operación ni Consulta reciben permisos sobre ellos (de todos modos no
# tienen permisos estándar de Django; es una doble garantía por si algún día se les agregan).
PUESTOS_CONFIDENCIALES = {'factor', 'factornivel'}

# Permisos que NO tienen Operación ni Consulta (datos reservados, recibos, exportación masiva).
RESERVADOS = {'employees.view_sensitive', 'employees.view_payslips', 'employees.export_data'}
# Modelos de employees que no se ven/cargan fuera de Administración: los recibos tienen su permiso propio (view_payslips) y
# las importaciones guardan filas del CSV.
SIN_RECIBOS = {'payslip'}
# Operación: legajos y todo lo que cuelga de ellos (ver, cargar y corregir; no borrar).
OPERACION_CARGA = {
    'employee', 'employmentperiod', 'employeedocument', 'familymember', 'employeelanguage', 'employeedegree',
    'employeecertification', 'positionhistory', 'employeecase', 'caseentry', 'attendancerecord', 'attendancedocument',
    'absencecertificate', 'absencecertificatedocument', 'expensebatch', 'expensereport', 'importjob',
}
# Consulta: solo ver; sin recibos ni importaciones.
CONSULTA_SIN_VER = SIN_RECIBOS | {'importjob'}


# Reglas de qué permisos entra en cada perfil (se aplican en `permisos_del_perfil`):
#   Administración = todos los de core, employees, recruitment y puestos (NO los de compensaciones).
#   Operación = ve todo lo de employees (menos lo reservado y recibos) y carga/corrige legajos y lo que cuelga de ellos; ve reportes.
#   Reclutamiento = ver, agregar y modificar en recruitment.
#   Consulta = solo ver en employees, recruitment y puestos (menos lo reservado, recibos e importaciones).
#   Compensaciones = todos los permisos de la app compensaciones (ver y editar puntos, grados y valores salariales).
#   Operación también ve (solo ver) los puestos.

def tablas_listas(using='default'):
    """True si ya existen las tablas de auth (por ejemplo `migrate core 0001` en una base vacía todavía no las tiene)."""
    try:
        tablas = set(connections[using].introspection.table_names())
    except Exception:       # base inaccesible: el propio migrate fallará antes
        return False
    return {'auth_group', 'auth_permission', 'auth_group_permissions', 'django_content_type'} <= tablas


def crear_permisos(using='default'):
    """Crea (si faltan) los permisos de las apps de RRHH y de compensaciones. Es lo mismo que hace auth en su post_migrate, pero acá no se depende del orden."""
    for etiqueta in APPS_RRHH + APPS_COMPENSACIONES:
        config = global_apps.get_app_config(etiqueta)
        create_permissions(config, verbosity=0, interactive=False, using=using)


def _todos(using):
    """Todos los permisos de las apps de RRHH (y de compensaciones) que hoy existen en la base."""
    from django.contrib.auth.models import Permission
    return (Permission.objects.using(using).filter(content_type__app_label__in=APPS_RRHH + APPS_COMPENSACIONES)
            .select_related('content_type'))


def _clave(p):
    """Nombre completo del permiso, como lo pregunta `has_perm`: «app.codename»."""
    return f'{p.content_type.app_label}.{p.codename}'


def permisos_del_perfil(nombre, using='default'):
    """Lista de Permission que le corresponden al perfil, según los permisos que existen ahora."""
    todos = list(_todos(using))
    # Administración se lleva todo lo de RRHH (menos compensaciones); Compensaciones, solo lo suyo; los demás se arman filtrando.
    if nombre == PERFIL_ADMINISTRACION:
        return [p for p in todos if p.content_type.app_label in APPS_RRHH]
    if nombre == PERFIL_COMPENSACIONES:
        return [p for p in todos if p.content_type.app_label in APPS_COMPENSACIONES]
    elegidos = []
    for p in todos:
        app, modelo, accion = p.content_type.app_label, p.content_type.model, p.codename.split('_', 1)[0]
        clave = _clave(p)
        # `accion` es el prefijo del codename (view, add, change, delete); `es_modelo` descarta permisos especiales como view_reports.
        es_modelo = p.codename == f'{accion}_{modelo}'            # permiso estándar view/add/change/delete del modelo
        if nombre == PERFIL_OPERACION:
            if clave in RESERVADOS or modelo in SIN_RECIBOS:
                continue
            if clave == 'core.view_reports':
                elegidos.append(p)
            elif app == 'employees' and es_modelo and (accion == 'view' or (accion in ('add', 'change') and modelo in OPERACION_CARGA)):
                elegidos.append(p)
            elif app == 'puestos' and es_modelo and accion == 'view' and modelo not in PUESTOS_CONFIDENCIALES:
                elegidos.append(p)
        elif nombre == PERFIL_RECLUTAMIENTO:
            if app == 'recruitment' and es_modelo and accion in ('view', 'add', 'change'):
                elegidos.append(p)
        elif nombre == PERFIL_CONSULTA:
            if clave in RESERVADOS or modelo in CONSULTA_SIN_VER:
                continue
            if app in ('employees', 'recruitment', 'puestos') and es_modelo and accion == 'view' and modelo not in PUESTOS_CONFIDENCIALES:
                elegidos.append(p)
    return elegidos


def asegurar_perfiles(using='default', solo_nuevos=False, exacto=False):
    """Crea los perfiles y les asigna sus permisos. Devuelve {nombre: (creado, agregados, quitados)}.

    Es idempotente: se puede correr todas las veces que haga falta.

    solo_nuevos: a los perfiles que ya existían no se les toca nada (lo que usa `migrate`).
    exacto: además de agregar lo que falta, quita los permisos que el perfil no debería tener."""
    from django.contrib.auth.models import Group
    crear_permisos(using)
    resultado = {}
    for nombre in NOMBRES_PERFILES:
        grupo, creado = Group.objects.using(using).get_or_create(name=nombre)
        if not creado and solo_nuevos:
            resultado[nombre] = (False, 0, 0)
            continue
        # deben = lo que el perfil tiene que tener; tiene = lo que tiene hoy en la base.
        deben = {p.pk: p for p in permisos_del_perfil(nombre, using)}
        tiene = set(grupo.permissions.using(using).values_list('pk', flat=True))
        faltan = [p for pk, p in deben.items() if pk not in tiene]
        sobran = [pk for pk in tiene if pk not in deben] if exacto else []
        if faltan:
            grupo.permissions.add(*faltan)
        if sobran:
            grupo.permissions.remove(*sobran)
        resultado[nombre] = (creado, len(faltan), len(sobran))
    return resultado
