"""Pantallas de «Importar datos»: subir CSV o Excel -> asignar columnas -> revisar -> importar -> resultado.

Cada paso es una vista y todos giran en torno a un `ImportJob` (el trabajo de importación), que guarda el archivo ya
convertido a texto, las columnas elegidas, las opciones y el estado:

  * `uploaded`  : subido y en revisión (todavía no se escribió nada en los legajos);
  * `applied`   : ya importado (queda el resumen; el texto del archivo se descarta);
  * `cancelled` : descartado.

Recorrido:
  1. `importar_inicio`    elige el tipo de datos (legajos, ausencias, novedades) y sube el archivo.
  2. `importar_subir`     valida el archivo, lo lee (`importer.leer_archivo`) y crea el `ImportJob`.
  3. `importar_columnas`  la persona asigna qué columna va a cada campo y marca las opciones.
  4. `importar_revisar`   simulación: muestra qué pasaría con cada fila sin guardar nada.
  5. `importar_aplicar`   importa de verdad.
  6. `importar_resultado` resumen y descarga de las filas con errores (`importar_errores_csv`).

La lógica de lectura, validación y guardado está en `importer.py`; acá solo se arma la pantalla.
Para usar cualquiera de estas vistas hace falta el permiso `employees.add_employee`.
"""
import logging
import os

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.paginator import Paginator
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import importer, novedades_excel
from .models import ImportJob

log = logging.getLogger(__name__)
TIPO_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

# Quien tiene permiso para dar de alta legajos puede importar (el superusuario siempre).
def _puede_importar(vista):
    """Decorador de todas las vistas: exige sesión iniciada y el permiso `employees.add_employee` (sin él, 403)."""
    return login_required(permission_required('employees.add_employee', raise_exception=True)(vista))


# Opciones que se ofrecen en el paso de columnas, por tipo de importación. Cada una es
# (clave, título, explicación, valor inicial). Las claves las lee `importer.planear_*` / `importer.aplicar`.
OPCIONES = {
    'employees': [
        ('actualizar', 'Actualizar los legajos que ya existen', 'Si la persona ya está cargada (mismo legajo, DNI, CUIL o correo), '
         'se completan sus datos con los del archivo. Los datos vacíos del archivo no borran nada. Si no lo activás, las personas '
         'que ya existen se saltean.', False),
        ('crear_catalogos', 'Crear áreas, sectores, obras sociales, convenios y motivos que falten',
         'Si el archivo trae un nombre que todavía no existe, se crea. Si lo desactivás, esas filas se marcan con error.', True),
        ('correo_provisorio', 'Crear un correo provisorio si falta',
         'El sistema pide un correo único por legajo. Si el sistema anterior no lo tenía, se carga uno del estilo '
         'sin-correo-1025@cronon.invalid para completar después.', False),
        ('detener_si_error', 'Si hay filas con errores, no importar nada',
         'Por defecto se importan las filas correctas y se te devuelve un archivo con las que hay que corregir.', False),
    ],
    'novelties': [
        ('crear_tipos', 'Crear los tipos de novedad que falten',
         'Si una novedad del archivo no coincide con ningún tipo existente, se crea. Si lo desactivás, esas filas se marcan con error.', True),
        ('crear_motivos', 'Crear los motivos que no estén en la lista',
         'Si el motivo de una fila no está en la lista de motivos, se crea. Si lo dejás sin activar, ese texto se carga como el motivo '
         'que pide detalle (por ejemplo «Otro Motivo») con el texto como detalle (así no se llena la lista de variantes escritas distinto).', False),
        ('reemplazar', 'Reemplazar la novedad si ese día ya tiene otra distinta',
         'Por defecto, si la persona ya tiene cargado ese día otro tipo, otro motivo u otro comentario, la fila se marca con error y '
         'no se pisa nada. Si lo activás, se pisan los tres (el tipo, el motivo y el comentario) y vale para todo el archivo, no fila '
         'por fila. Las marcas de entrada y salida siempre completan las horas del día sin pisar el tipo, y si el día ya tiene '
         'comentario se conserva (se avisa).', False),
        ('detener_si_error', 'Si hay filas con errores, no importar nada',
         'Por defecto se importan las filas correctas y se te devuelve un archivo con las que hay que corregir.', False),
    ],
    'absences': [
        ('detener_si_error', 'Si hay filas con errores, no importar nada',
         'Por defecto se importan las filas correctas y se te devuelve un archivo con las que hay que corregir.', False),
    ],
}
# Nombre de cada tipo para los textos de las pantallas.
NOMBRES_TIPO = {'employees': 'legajos', 'absences': 'certificados de ausencia', 'novelties': 'novedades'}
ESTADOS = [  # (clave, texto, clase de color)
    ('nuevo', 'Nuevos', 'ok'), ('actualiza', 'Se actualizan', 'info'), ('igual', 'Sin cambios', 'mut'),
    ('omitida', 'Se saltean', 'mut'), ('error', 'Con errores', 'err'),
]


def _opciones_iniciales(kind):
    """{clave: valor} con las opciones tal como vienen predefinidas para ese tipo."""
    return {clave: valor for clave, _t, _a, valor in OPCIONES[kind]}


def _trabajo(pk):
    """El `ImportJob` pedido, o 404."""
    return get_object_or_404(ImportJob, pk=pk)


def _en_revision(request, job):
    """Devuelve una redirección si la importación ya no se puede editar; None si sigue en revisión.
    Las vistas de los pasos 3 y 4 la llaman al principio: si ya se importó va al resultado, y si se canceló, al inicio."""
    if job.status == 'applied':
        return redirect('import_result', pk=job.pk)
    if job.status == 'cancelled':
        messages.info(request, 'Esa importación se canceló.')
        return redirect('import_home')
    return None


# ------------------------------------------------------------------ inicio
@_puede_importar
def importar_inicio(request):
    """Pantalla de inicio: subir un archivo y ver las últimas importaciones."""
    tipo = request.GET.get('tipo', '')          # «Importar desde Excel» de Novedades llega con ?tipo=novelties
    return render(request, 'import/home.html', {
        'trabajos': ImportJob.objects.select_related('created_by')[:15],
        'max_mb': settings.IMPORT_MAX_MB,
        'tipo_inicial': tipo if tipo in importer.TIPOS else 'employees',
    })


@_puede_importar
def importar_plantilla(request, kind):
    """Descarga la plantilla vacía de un tipo (CSV, o Excel si es de novedades y se pide `?formato=xlsx`)."""
    if kind not in importer.TIPOS:
        return redirect('import_home')
    if kind == 'novelties' and request.GET.get('formato') == 'xlsx':
        respuesta = HttpResponse(novedades_excel.plantilla_xlsx(), content_type=TIPO_XLSX)
        respuesta['Content-Disposition'] = 'attachment; filename="plantilla_novedades.xlsx"'
        return respuesta
    respuesta = HttpResponse(importer.plantilla_csv(kind), content_type='text/csv; charset=utf-8')
    nombre = {'employees': 'plantilla_legajos.csv', 'absences': 'plantilla_ausencias.csv', 'novelties': 'plantilla_novedades.csv'}[kind]
    respuesta['Content-Disposition'] = f'attachment; filename="{nombre}"'
    return respuesta


@_puede_importar
@require_POST
def importar_subir(request):
    """Recibe el archivo (POST), lo valida (tipo, extensión, tamaño, contenido) y crea el `ImportJob` con las columnas
    sugeridas. Cualquier problema vuelve al inicio con un mensaje; si todo está bien sigue a la asignación de columnas."""
    kind = request.POST.get('kind', '')
    archivo = request.FILES.get('archivo')
    if kind not in importer.TIPOS:
        messages.error(request, 'Elegí qué tipo de datos vas a importar.')
        return redirect('import_home')
    if not archivo:
        messages.error(request, 'Elegí el archivo (Excel .xlsx o CSV) que querés importar.')
        return redirect('import_home')
    extension = os.path.splitext(archivo.name)[1].lower()
    if extension == '.xls':
        messages.error(request, 'Ese es un Excel viejo (.xls). Guardalo como .xlsx o CSV y subilo de nuevo.')
        return redirect('import_home')
    if extension not in ('.csv', '.txt', '.xlsx'):
        messages.error(request, 'El archivo tiene que ser un Excel (.xlsx) o un CSV (.csv). En Excel: Guardar como > CSV.')
        return redirect('import_home')
    if archivo.size > settings.IMPORT_MAX_MB * 1024 * 1024:
        messages.error(request, f'El archivo pesa más de {settings.IMPORT_MAX_MB} MB. Dividilo en varios.')
        return redirect('import_home')
    # `leer_archivo` convierte el Excel a texto CSV: de acá en adelante el archivo original no se vuelve a usar.
    try:
        texto, lectura = importer.leer_archivo(archivo.read(), settings.IMPORT_MAX_FILAS)
    except importer.ErrorArchivo as e:
        messages.error(request, str(e))
        return redirect('import_home')
    if lectura.encoding == 'xlsx' and lectura.hojas > 1:
        messages.info(request, f'Se leyó la hoja «{lectura.hoja}» (el libro tiene {lectura.hojas} hojas).')
    mapeo, opciones = importer.sugerir_mapeo(importer.TIPOS[kind], lectura.headers), _opciones_iniciales(kind)
    if kind == 'employees' and not importer.trae_nombres(mapeo, lectura.headers, lectura.filas):
        opciones['actualizar'] = True          # sin nombres no puede haber altas: es para completar legajos
    job = ImportJob.objects.create(
        kind=kind, filename=os.path.basename(archivo.name)[:255], encoding=lectura.encoding, delimiter=lectura.delimiter,
        content=texto, headers=lectura.headers, row_count=len(lectura.filas),
        mapping=mapeo, options=opciones, created_by=request.user,
    )
    log.info('Importación %s: %s subió %s (%s filas)', job.pk, request.user, job.filename, job.row_count)
    return redirect('import_columns', pk=job.pk)


# ------------------------------------------------------------------ asignar columnas
@_puede_importar
def importar_columnas(request, pk):
    """Paso 3: asignar a cada campo la columna del archivo y elegir las opciones. Con GET muestra la asignación sugerida
    (o la ya guardada) y unas filas de muestra; con POST la valida, la guarda y sigue a la revisión."""
    job = _trabajo(pk)
    if (r := _en_revision(request, job)):
        return r
    campos = importer.TIPOS[job.kind]
    mapeo, opciones = dict(job.mapping), dict(job.options)
    # Las primeras filas sirven de muestra para que se entienda qué trae cada columna (el tope enorme es para no cortar el archivo).
    _headers, filas = importer.leer_csv(job.content, job.delimiter, 10 ** 9)

    if request.method == 'POST':
        # Una opción tildada llega como «1»; las que no llegan quedan en falso.
        mapeo = {}
        for c in campos:
            elegido = request.POST.get(f'col_{c.clave}', '')
            if elegido:
                mapeo[c.clave] = elegido
        opciones = {clave: (request.POST.get(f'op_{clave}') == '1') for clave, *_ in OPCIONES[job.kind]}
        problemas = importer.validar_mapeo(job.kind, mapeo, job.headers)
        if problemas:
            for p in problemas:
                messages.error(request, p)
        else:
            if job.kind == 'employees' and not opciones['actualizar'] and not importer.trae_nombres(mapeo, job.headers, filas):
                opciones['actualizar'] = True
                messages.info(request, 'Como el archivo no trae nombres, se usa para actualizar los legajos que ya existen.')
            job.mapping, job.options = mapeo, opciones
            job.save(update_fields=['mapping', 'options'])
            return redirect('import_review', pk=job.pk)

    muestras = {h: [f[1][i] for f in filas[:3] if i < len(f[1]) and f[1][i]] for i, h in enumerate(job.headers)}
    return render(request, 'import/columns.html', {
        'job': job,
        'campos': [{'campo': c, 'elegida': mapeo.get(c.clave, '')} for c in campos],
        'muestras': muestras, 'headers': job.headers, 'filas_muestra': filas[:3],
        'opciones': [{'clave': c, 'texto': t, 'ayuda': a, 'activa': opciones.get(c, d)} for c, t, a, d in OPCIONES[job.kind]],
        'tipo_nombre': NOMBRES_TIPO[job.kind],
    })


# ------------------------------------------------------------------ revisar (simulación)
@_puede_importar
def importar_revisar(request, pk):
    """Paso 4: simulación. Calcula el plan (`importer.planear`) y lo muestra paginado, con filtro por estado (`?estado=`).
    No escribe nada en la base. Si la asignación de columnas quedó incompleta, vuelve al paso anterior."""
    job = _trabajo(pk)
    if (r := _en_revision(request, job)):
        return r
    if importer.validar_mapeo(job.kind, job.mapping, job.headers):
        return redirect('import_columns', pk=job.pk)
    plan = importer.planear(job)
    conteo = plan.conteo()
    errores_filas = len(importer.filas_con_error(plan)) if conteo['error'] else 0
    estado = request.GET.get('estado', '')
    filas = [f for f in plan.filas if not estado or f.estado == estado]
    q = request.GET.copy()
    q.pop('p', None)
    return render(request, 'import/review.html', {
        'job': job, 'plan': plan, 'conteo': conteo, 'estado': estado, 'sin_p': q.urlencode(),
        'page': Paginator(filas, 50).get_page(request.GET.get('p')),
        'estados': [(k, t, cls, conteo[k]) for k, t, cls in ESTADOS],
        'a_importar': conteo['nuevo'] + conteo['actualiza'], 'errores_filas': errores_filas,
        'con_periodos': conteo['total'] != job.row_count,
        'detener': job.options.get('detener_si_error'),
        'tipo_nombre': NOMBRES_TIPO[job.kind],
    })


# ------------------------------------------------------------------ aplicar
def _resumen(plan, creados, abortado):
    """Resumen de lo importado, guardado en `ImportJob.summary` para la pantalla de resultado. Las filas con error se
    recortan a 2000 para no inflar la base."""
    errores = importer.filas_con_error(plan)
    return {
        'conteo': plan.conteo(), 'catalogos_creados': creados, 'abortado': abortado,
        'errores_total': len(errores), 'filas_error': errores[:2000],
        'avisos_total': sum(len(f.avisos) for f in plan.filas),
        'certificados': getattr(plan, 'certificados', {}) or {},
    }


@_puede_importar
@require_POST
def importar_aplicar(request, pk):
    """Paso 5: importa de verdad (solo POST). Todo ocurre en una transacción. Primero se «reserva» el trabajo pasándolo
    a `applied` con un UPDATE condicional: si llegan dos clics a la vez, el segundo no encuentra el estado `uploaded`
    y solo redirige al resultado. Si `importer.aplicar` aborta (hay errores y se pidió no importar nada) el trabajo
    vuelve a `uploaded` y se regresa a la revisión; si no, se guarda el resumen y se descarta el texto del archivo."""
    job = _trabajo(pk)
    if (r := _en_revision(request, job)):
        return r
    with transaction.atomic():
        # "Reserva" la importación para que dos clics seguidos no la ejecuten dos veces.
        if not ImportJob.objects.filter(pk=job.pk, status='uploaded').update(status='applied'):
            return redirect('import_result', pk=job.pk)
        plan, abortado, creados = importer.aplicar(job)
        resumen = _resumen(plan, creados, abortado)
        if abortado:
            ImportJob.objects.filter(pk=job.pk).update(status='uploaded')
        else:
            ImportJob.objects.filter(pk=job.pk).update(status='applied', applied_at=timezone.now(), summary=resumen, content='')
    c = resumen['conteo']
    log.info('Importación %s por %s: %s nuevos, %s actualizados, %s con error%s', job.pk, request.user, c['nuevo'],
             c['actualiza'], c['error'], ' (cancelada por errores)' if abortado else '')
    if abortado:
        messages.error(request, 'No se importó nada: hay filas con errores y elegiste no importar si eso pasa. '
                                'Corregí el archivo o cambiá esa opción.')
        return redirect('import_review', pk=job.pk)
    return redirect('import_result', pk=job.pk)


@_puede_importar
def importar_resultado(request, pk):
    """Paso 6: resultado de una importación ya aplicada (conteos, catálogos creados y primeras filas con error)."""
    job = _trabajo(pk)
    if job.status == 'uploaded':
        return redirect('import_review', pk=job.pk)
    if job.status != 'applied':
        return redirect('import_home')
    resumen = job.summary
    return render(request, 'import/result.html', {
        'job': job, 'resumen': resumen, 'conteo': resumen.get('conteo', {}),
        'errores': resumen.get('filas_error', [])[:100], 'tipo_nombre': NOMBRES_TIPO[job.kind],
    })


@_puede_importar
def importar_errores_csv(request, pk):
    """Descarga las filas con errores (con sus columnas originales y el motivo) para corregirlas y volver a subirlas.
    Antes de importar se recalculan desde el archivo; después de importar se toman del resumen guardado."""
    job = _trabajo(pk)
    if job.status == 'uploaded':
        plan = importer.planear(job)
        filas = importer.filas_con_error(plan)
    elif job.status == 'applied':
        filas = job.summary.get('filas_error', [])
    else:
        return redirect('import_home')
    respuesta = HttpResponse(importer.errores_csv(job.headers, filas, job.delimiter), content_type='text/csv; charset=utf-8')
    base = os.path.splitext(job.filename)[0][:60].replace('"', '').replace('\r', '').replace('\n', '')
    respuesta['Content-Disposition'] = f'attachment; filename="errores_{base}.csv"'
    return respuesta


@_puede_importar
@require_POST
def importar_cancelar(request, pk):
    """Descarta una importación todavía en revisión (solo POST): borra el texto del archivo y la marca como cancelada."""
    job = _trabajo(pk)
    if job.status == 'uploaded':
        ImportJob.objects.filter(pk=job.pk, status='uploaded').update(status='cancelled', content='')
        messages.success(request, 'Importación cancelada. El archivo se descartó.')
    return redirect('import_home')
