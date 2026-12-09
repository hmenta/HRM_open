"""Certificados de ausencia y novedades de asistencia, conectados.

Un certificado (persona + tipo de licencia + período + archivos) genera una novedad por cada día hábil del período
y las mantiene al día cuando se edita o se borra. Así el legajo (pestaña Asistencia) muestra la licencia agrupada,
con su contexto, y quien carga solo tiene que cargar el certificado una vez.

También carga novedades sueltas (llegadas tarde, vacaciones, remoto...) con o sin comprobante (`registrar`) y arma los
certificados del historial a partir de las novedades del sistema anterior que tenían comprobante (`armar_desde_novedades`).
"""
import datetime
import os
import re
from collections import defaultdict, namedtuple

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.text import get_valid_filename

from .models import (AbsenceCertificate, AbsenceCertificateDocument, AttendanceDocument, AttendanceRecord, Holiday,
                     LeaveType)

# Tipos de novedad del sistema anterior (código) que son licencias con certificado, y el motivo del certificado.
MOTIVO_POR_CODIGO = {
    5: 'ENFERMEDAD', 40: 'ENFERMEDAD', 52: 'ENFERMEDAD', 50: 'ENFERMEDAD', 6: 'ENFERMEDAD', 41: 'ENFERMEDAD', 42: 'ENFERMEDAD',
    24: 'FAMILIAR', 45: 'FAMILIAR', 2: 'ESTUDIO', 13: 'MUDANZA', 44: 'MUDANZA',
    12: 'OTRO', 43: 'OTRO', 4: 'OTRO', 3: 'OTRO', 28: 'OTRO', 23: 'OTRO', 18: 'OTRO',
}
# Tipo que se usa cuando un certificado se carga solo con el motivo (importador CSV, certificados viejos sin tipo).
CODIGO_POR_MOTIVO = {'ENFERMEDAD': 5, 'FAMILIAR': 24, 'ESTUDIO': 2, 'MUDANZA': 13, 'OTRO': 28}

MAX_DIAS = 370          # un período más largo casi seguro es un error de tipeo en el año

Conflicto = namedtuple('Conflicto', 'fecha tipo certificado_id')


# =====================================================================================
# Fechas
# =====================================================================================
def feriados_en(desde, hasta):
    """Conjunto de fechas de feriados ACTIVOS entre `desde` y `hasta` (una sola consulta)."""
    if not desde or not hasta or hasta < desde:
        return set()
    return set(Holiday.objects.filter(active=True, date__gte=desde, date__lte=hasta).values_list('date', flat=True))


def dias_del_periodo(desde, hasta, feriados=None):
    """Los días hábiles del período: lunes a viernes que no sean feriados activos.
    `feriados` es un conjunto de fechas ya consultado (si no se pasa, se consulta la tabla de feriados).
    Un período que cae solo en fin de semana se toma completo (como siempre). Si tiene días de semana pero todos son
    feriados no queda ningún día hábil: el certificado no genera novedades."""
    if not desde or not hasta or hasta < desde:
        return []
    dias = [desde + datetime.timedelta(days=i) for i in range((hasta - desde).days + 1)]
    de_semana = [d for d in dias if d.weekday() < 5]
    if not de_semana:
        return dias
    if feriados is None:
        feriados = feriados_en(desde, hasta)
    return [d for d in de_semana if d not in feriados]


def son_consecutivos(a, b, feriados=()):
    """True si b sigue a a en días hábiles: al día siguiente o con solo días no laborables en el medio (fin de semana o
    feriados activos que se pasan en `feriados`, un conjunto de fechas)."""
    dif = (b - a).days
    if dif <= 1:
        return dif >= 0
    medio = [a + datetime.timedelta(days=i) for i in range(1, dif)]
    return all(d.weekday() >= 5 or d in feriados for d in medio)


# =====================================================================================
# Qué significa cada tipo de novedad
# =====================================================================================
def configurar_tipos(modelo_tipo=LeaveType, modelo_novedad=AttendanceRecord):
    """Completa en los tipos de novedad qué marcan (ausencia, llegada tarde, retiro antes) según cómo se usaron en el
    sistema anterior, y cuáles son licencias con certificado. No pisa lo que ya se cambió a mano. Devuelve cuántos tipos tocó.
    Los modelos se pueden pasar para usarla desde una migración de datos (modelos históricos)."""
    estadisticas = {
        fila['leave_type_id']: fila for fila in modelo_novedad.objects.filter(leave_type__isnull=False)
        .values('leave_type_id').annotate(n=Count('id'), aus=Count('id', filter=Q(absence=True)),
                                          tarde=Count('id', filter=Q(late_arrival=True)),
                                          temprano=Count('id', filter=Q(early_departure=True)))}
    tocados = 0
    for tipo in modelo_tipo.objects.all():
        cambio = False
        motivo = MOTIVO_POR_CODIGO.get(tipo.code)
        if motivo and not tipo.certificate_reason:
            tipo.certificate_reason, cambio = motivo, True
        if not (tipo.marks_absence or tipo.marks_late or tipo.marks_early):
            est = estadisticas.get(tipo.pk)
            if est and est['n']:
                marcas = (est['aus'] * 2 >= est['n'], est['tarde'] * 2 >= est['n'], est['temprano'] * 2 >= est['n'])
            else:                              # sin uso en el historial: se deduce del nombre
                nombre = tipo.name.lower()
                marcas = (False, 'tarde' in nombre, 'temprano' in nombre or nombre.startswith('antes'))
            if any(marcas):
                tipo.marks_absence, tipo.marks_late, tipo.marks_early = marcas
                cambio = True
        if cambio:
            tipo.save()
            tocados += 1
    return tocados


def tipo_por_defecto(motivo):
    """El tipo de novedad que corresponde a un motivo de certificado cuando no se eligió uno."""
    tipo = LeaveType.objects.filter(certificate_reason=motivo, code=CODIGO_POR_MOTIVO.get(motivo)).first()
    return tipo or LeaveType.objects.filter(certificate_reason=motivo, active=True).order_by('code', 'name').first()


def _campos_del_tipo(tipo):
    return {'leave_type': tipo, 'working_day': True, 'late_arrival': tipo.marks_late, 'early_departure': tipo.marks_early,
            # un certificado de licencia es siempre una ausencia
            'absence': tipo.marks_absence or bool(tipo.certificate_reason)}


# =====================================================================================
# Certificado -> novedades
# =====================================================================================
def conflictos(employee_id, tipo, desde, hasta, certificado_pk=None):
    """Días del período que ya tienen otra novedad (u otro certificado) y que el certificado pisaría.
    No son conflicto: las novedades del propio certificado ni la misma licencia ya anotada sin certificado (se toma)."""
    malos = []
    registros = (AttendanceRecord.objects.filter(employee_id=employee_id, date__in=dias_del_periodo(desde, hasta))
                 .select_related('leave_type').order_by('date'))
    for r in registros:
        if certificado_pk and r.certificate_id == certificado_pk:
            continue
        if r.certificate_id is None and tipo is not None and r.leave_type_id == tipo.pk:
            continue
        malos.append(Conflicto(r.date, r.leave_type.name if r.leave_type else 'Sin tipo', r.certificate_id))
    return malos


@transaction.atomic
def sincronizar(cert, reemplazar=False):
    """Deja las novedades del certificado iguales a los días hábiles de su período.
    Devuelve (creadas, actualizadas, quitadas). Si algún día ya tiene otra novedad y no se pidió reemplazar, no toca nada
    y lanza ValueError con el detalle (el formulario avisa antes, esto es la red de seguridad).

    Las novedades que generó el propio certificado se mantienen enteras (tipo y marcas). Las que ya existían del sistema
    anterior se enlazan y toman el tipo, pero conservan sus marcas y sus datos: si se borra el certificado, quedan."""
    tipo = cert.leave_type
    if tipo is None:
        raise ValueError('El certificado no tiene tipo de licencia.')
    if (cert.end_date - cert.start_date).days > MAX_DIAS:
        raise ValueError('El período es demasiado largo.')
    dias = dias_del_periodo(cert.start_date, cert.end_date)
    malos = conflictos(cert.employee_id, tipo, cert.start_date, cert.end_date, cert.pk)
    if malos and not reemplazar:
        raise ValueError('Hay días con otra novedad: ' + ', '.join(f'{c.fecha:%d/%m/%Y} ({c.tipo})' for c in malos))
    campos = _campos_del_tipo(tipo)
    creadas = actualizadas = quitadas = 0

    # Si al certificado se le cambió la persona, lo que había generado en el legajo anterior se va y lo viejo se suelta.
    ajenas = AttendanceRecord.objects.filter(certificate=cert).exclude(employee_id=cert.employee_id)
    quitadas += ajenas.filter(auto_generated=True).count()
    ajenas.filter(auto_generated=True).delete()
    ajenas.update(certificate=None)

    existentes = {r.date: r for r in AttendanceRecord.objects.filter(employee_id=cert.employee_id)
                  .filter(Q(date__in=dias) | Q(certificate=cert))}
    for dia in dias:
        r = existentes.pop(dia, None)
        if r is None:
            AttendanceRecord.objects.create(employee_id=cert.employee_id, date=dia, certificate=cert, auto_generated=True,
                                            comments='', **campos)
            creadas += 1
            continue
        propia = r.certificate_id == cert.pk
        misma_licencia = r.certificate_id is None and r.leave_type_id == tipo.pk
        if propia or misma_licencia:
            if r.auto_generated:
                for clave, valor in campos.items():
                    setattr(r, clave, valor)
            else:
                r.leave_type = tipo                 # novedad del sistema anterior: solo se enlaza; sus marcas no se tocan
        else:                                       # otra novedad u otro certificado: se reemplaza (la persona lo pidió)
            for clave, valor in campos.items():
                setattr(r, clave, valor)
            r.time_in = r.time_out = None
            r.hours, r.comments = '', ''
            # lo que ya era una novedad cargada a mano no pasa a «generada»: si se borra el certificado no desaparece
            r.auto_generated = r.auto_generated and r.certificate_id is not None
        r.certificate = cert
        r.save()
        actualizadas += 1
    for r in existentes.values():                  # novedades propias de días que no son hábiles o quedaron fuera del período
        if r.auto_generated:
            r.delete()
            quitadas += 1
        elif cert.start_date <= r.date <= cert.end_date:
            continue                               # del sistema anterior y dentro del período (por ejemplo un sábado): sigue enlazada
        else:
            r.certificate = None
            r.save(update_fields=['certificate'])
            quitadas += 1
    return creadas, actualizadas, quitadas


# =====================================================================================
# Carga de novedades sueltas y de certificados (carga rápida)
# =====================================================================================
class ErrorDeCarga(Exception):
    """Algo de la fila no se pudo cargar; el mensaje es para quien carga."""

    def __init__(self, mensaje, conflictos=()):
        super().__init__(mensaje)
        self.mensaje, self.conflictos = mensaje, list(conflictos)


def _mismo_archivo(doc, archivo, nombre_original=''):
    """True si `doc` (ya guardado) es el mismo archivo que se está subiendo: igual tamaño y mismo nombre
    (el almacenamiento agrega un sufijo de 7 caracteres cuando el nombre ya existía)."""
    try:
        if doc.file.size != archivo.size:
            return False
    except OSError:
        return False
    if nombre_original and nombre_original == (archivo.name or ''):
        return True
    guardado = os.path.splitext(os.path.basename(doc.file.name))[0]
    subido = os.path.splitext(get_valid_filename(os.path.basename(archivo.name or '')))[0]
    return guardado == subido or re.fullmatch(re.escape(subido) + r'_[A-Za-z0-9]{7}', guardado) is not None


def _adjuntar(modelo, archivos, existentes=(), **campos):
    """Valida todos los archivos y recién después los guarda (si uno está mal no queda ninguno en el disco).
    Los que ya estaban cargados (reintento de la misma fila) se saltean. Devuelve (guardados, repetidos)."""
    from django.core.exceptions import ValidationError
    nuevos, repetidos = [], 0
    for archivo in archivos:
        if any(_mismo_archivo(d, archivo, getattr(d, 'original_name', '')) for d in existentes):
            repetidos += 1
            continue
        extra = {'original_name': (archivo.name or '')[:150]} if modelo is AttendanceDocument else {}
        doc = modelo(file=archivo, **campos, **extra)
        try:
            doc.full_clean(exclude=[c for c in ('certificate', 'employee', 'record', 'date', 'order') if c in campos])
        except ValidationError as e:
            raise ErrorDeCarga(f'«{archivo.name}»: ' + ' '.join(sum(e.message_dict.values(), []) if hasattr(e, 'message_dict')
                                                                 else e.messages))
        nuevos.append(doc)
    for doc in nuevos:
        doc.save()
    return len(nuevos), repetidos


def _plural(n, singular, plural):
    return f'{n} {singular if n == 1 else plural}'


@transaction.atomic
def registrar(employee, tipo, desde, hasta=None, comentario='', archivos=(), reemplazar=False):
    """Carga una novedad (o un período) con sus comprobantes. Devuelve un texto con lo que se hizo.
    Si es una licencia con certificado se crea el certificado (y él genera las novedades); si no, las novedades van directas.
    Lanza ErrorDeCarga si no se pudo (no queda nada a medias). Repetir la misma carga no duplica nada."""
    hasta = hasta or desde
    if hasta < desde:
        raise ErrorDeCarga('La fecha «hasta» es anterior a la fecha «desde».')
    if (hasta - desde).days > MAX_DIAS:
        raise ErrorDeCarga('El período es demasiado largo: revisá el año.')
    comentario = (comentario or '').strip()
    archivos = list(archivos)
    cert = None
    if tipo.certificate_reason:       # un certificado idéntico ya cargado: se le agregan los archivos, no se duplica
        cert = AbsenceCertificate.objects.filter(employee=employee, leave_type=tipo, start_date=desde, end_date=hasta).first()
    malos = conflictos(employee.pk, tipo, desde, hasta, cert.pk if cert else None)
    if malos and not reemplazar:
        raise ErrorDeCarga('Ya hay otra novedad en: ' + ', '.join(f'{c.fecha:%d/%m/%Y} ({c.tipo})' for c in malos) +
                           '. Tildá «Reemplazar» si querés pisarla.', malos)

    if tipo.certificate_reason:
        nuevo = cert is None
        if nuevo:
            cert = AbsenceCertificate(employee=employee, reason=tipo.certificate_reason, leave_type=tipo, start_date=desde,
                                      end_date=hasta, observations=comentario or None)
            cert.full_clean()
            cert.save()
        sincronizar(cert, reemplazar=reemplazar)          # antes de guardar archivos: si algo falla no queda nada en el disco
        guardados, repetidos = _adjuntar(AbsenceCertificateDocument, archivos, list(cert.documents.all()), certificate=cert)
        if nuevo:
            texto = 'Certificado cargado' + (f' ({_plural(guardados, "archivo", "archivos")}).' if guardados else '.')
            if not dias_del_periodo(desde, hasta):
                texto += ' Cae en feriados: no genera novedades.'
            return texto
        if guardados:
            return f'Archivos agregados al certificado ({guardados}).'
        return 'Ya estaba cargado.'

    campos = _campos_del_tipo(tipo)
    dias = [desde] if hasta == desde else dias_del_periodo(desde, hasta)
    if not dias:      # p. ej. 24 y 25/12 cargados como feriados: no hay ningún día en el que poner la novedad
        raise ErrorDeCarga('Todos los días del período son feriados o fin de semana: no hay días hábiles para cargar la novedad. '
                           'Si corresponde, cargala día por día.')
    existentes ={r.date: r for r in AttendanceRecord.objects.filter(employee=employee, date__in=dias)}
    primera = None
    creadas = 0
    for dia in dias:
        r = existentes.get(dia)
        if r is None:
            r = AttendanceRecord.objects.create(employee=employee, date=dia, comments=comentario[:200], **campos)
            creadas += 1
        elif r.leave_type_id != tipo.pk or r.certificate_id is not None:       # solo llega acá con «reemplazar»
            for clave, valor in campos.items():
                setattr(r, clave, valor)
            r.time_in = r.time_out = None
            r.hours = ''
            r.certificate, r.auto_generated, r.comments = None, False, comentario[:200]
            r.save()
            creadas += 1
        elif comentario and not r.comments:
            r.comments = comentario[:200]
            r.save(update_fields=['comments'])
        primera = primera or r
    guardados = 0
    if archivos:
        previos = list(AttendanceDocument.objects.filter(employee=employee, record=primera))
        guardados, _repetidos = _adjuntar(AttendanceDocument, archivos, previos, employee=employee, record=primera,
                                          date=primera.date, order=len(previos) + 1)
    if not creadas and not guardados:
        return 'Ya estaba cargada.'
    texto = _plural(creadas, 'novedad cargada', 'novedades cargadas') if creadas else 'Novedad ya cargada'
    return texto + (f' con {_plural(guardados, "comprobante", "comprobantes")}.' if guardados else '.')


# =====================================================================================
# Historial: certificados a partir de las novedades del sistema anterior que tenían comprobante
# =====================================================================================
def armar_desde_novedades(aplicar=False):
    """Agrupa las novedades de licencia (días seguidos, mismo tipo y persona) y, si algún día tiene comprobante, arma el
    certificado con sus archivos (los mismos archivos: no se duplican) y enlaza las novedades. Se puede repetir sin duplicar.
    Si la persona ya tiene un certificado que se superpone con el período, no arma otro.
    Con aplicar=False no guarda nada: solo cuenta. Devuelve un diccionario con el resumen."""
    resumen = {'tipos_configurados': 0, 'novedades_de_licencia': 0, 'grupos': 0, 'certificados': 0, 'archivos': 0,
               'sin_comprobante': 0, 'ya_tenian_certificado': 0, 'por_motivo': defaultdict(int), 'por_dias': defaultdict(int)}
    with transaction.atomic():
        resumen['tipos_configurados'] = configurar_tipos()
        tipos = {t.pk: t for t in LeaveType.objects.exclude(certificate_reason='')}
        registros = list(AttendanceRecord.objects.filter(leave_type__in=list(tipos), certificate__isnull=True)
                         .order_by('employee_id', 'leave_type_id', 'date'))
        documentos = defaultdict(list)
        for d in (AttendanceDocument.objects.filter(record__leave_type__in=list(tipos), record__certificate__isnull=True)
                  .order_by('date', 'order', 'pk')):
            documentos[d.record_id].append(d)
        ocupados = defaultdict(list)                 # certificados que ya existen, por persona: (desde, hasta)
        for emp, desde, hasta in AbsenceCertificate.objects.values_list('employee_id', 'start_date', 'end_date'):
            ocupados[emp].append((desde, hasta))
        resumen['novedades_de_licencia'] = len(registros)

        grupos, actual = [], []
        for r in registros:
            if actual and (r.employee_id, r.leave_type_id) == (actual[-1].employee_id, actual[-1].leave_type_id) \
                    and son_consecutivos(actual[-1].date, r.date):
                actual.append(r)
            else:
                if actual:
                    grupos.append(actual)
                actual = [r]
        if actual:
            grupos.append(actual)
        resumen['grupos'] = len(grupos)

        for grupo in grupos:
            archivos = []
            for r in grupo:
                for d in documentos.get(r.pk, []):
                    if d.file.name and d.file.name not in archivos:
                        archivos.append(d.file.name)
            if not archivos:
                resumen['sin_comprobante'] += 1
                continue
            emp, inicio, fin = grupo[0].employee_id, grupo[0].date, grupo[-1].date
            if any(desde <= fin and hasta >= inicio for desde, hasta in ocupados[emp]):
                resumen['ya_tenian_certificado'] += 1
                continue
            tipo = tipos[grupo[0].leave_type_id]
            resumen['certificados'] += 1
            resumen['archivos'] += len(archivos)
            resumen['por_motivo'][tipo.certificate_reason] += 1
            resumen['por_dias'][min(len(grupo), 6)] += 1
            ocupados[emp].append((inicio, fin))
            if not aplicar:
                continue
            comentarios = []
            for r in grupo:
                if r.comments and r.comments not in comentarios:
                    comentarios.append(r.comments)
            cert = AbsenceCertificate.objects.create(
                employee_id=emp, reason=tipo.certificate_reason, leave_type=tipo, start_date=inicio, end_date=fin,
                observations='; '.join(comentarios)[:1000] or None)
            # «Cargado» muestra la fecha de la licencia (no el día en que se migró)
            cargado = timezone.make_aware(datetime.datetime.combine(inicio, datetime.time(12, 0)))
            AbsenceCertificate.objects.filter(pk=cert.pk).update(created_at=cargado)
            AttendanceRecord.objects.filter(pk__in=[r.pk for r in grupo]).update(certificate=cert)
            AbsenceCertificateDocument.objects.bulk_create(
                [AbsenceCertificateDocument(certificate=cert, file=nombre) for nombre in archivos])
        if not aplicar:
            transaction.set_rollback(True)
    resumen['por_motivo'], resumen['por_dias'] = dict(resumen['por_motivo']), dict(sorted(resumen['por_dias'].items()))
    return resumen
