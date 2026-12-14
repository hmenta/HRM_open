"""Ausentismo: toda ausencia (total o parcial) queda como certificado en el módulo «Certificados de ausencia».

Criterio acordado con RRHH (12/2026):
  * Desde 07/2025 las novedades vienen con **Tipo** (cuánto faltó: Día Completo, Llegada Tarde, Salida Temprana...) y **Motivo**
    (por qué: Enfermedad, Cita Médica, Sin justificar...). El certificado guarda los dos y el módulo filtra por ambos.
  * Cada novedad de un tipo de ausentismo (LeaveType.absence_kind) queda enlazada a un certificado, tenga comprobante o no.
    Sin archivo y con un motivo que lleva comprobante (NoveltyReason.requires_document) figura como «pendiente de certificado».
  * Las ausencias totales de días seguidos (misma persona, tipo y motivo; fines de semana y feriados no cortan) son un solo
    certificado. Las parciales van una por día.
  * Lo anterior a 07/2025 es histórico: no se toca (`CORTE`).
  * Los tipos heredados del sistema anterior que tienen equivalente se cargan como el tipo vigente + un motivo
    (LeaveType.replaced_by / replaced_reason) y quedan fuera de uso.

Piezas:
  * preparar_catalogo: clasifica los tipos, crea los motivos y el tipo «Ausencia Parcial» y anota las equivalencias
    (la usa la migración 0027; no pisa lo que no reconoce).
  * consolidar: arma, agranda, une o corrige los certificados a partir de las novedades de un rango (carga rápida,
    importación y comando `unificar_ausentismo`).
  * unificar: pasa las novedades de tipos heredados al tipo vigente + motivo y después consolida.
"""
import datetime
import unicodedata
from collections import Counter, defaultdict

from django.db import transaction

# Desde esta fecha las novedades llevan Tipo + Motivo y se agrupan en certificados; lo anterior es histórico y no se toca.
CORTE = datetime.date(2025, 7, 1)

NOMBRE_AUSENCIA_PARCIAL = 'Ausencia Parcial'      # tipo genérico para una ausencia parcial heredada sin más datos
NOMBRE_DIA_COMPLETO = 'Día Completo'
NOMBRE_LLEGADA_TARDE = 'Llegada Tarde'
NOMBRE_SALIDA_TEMPRANA = 'Salida Temprana'

# Clasificación de los tipos por nombre. Los tipos con «licencia con certificado» que no figuran acá son totales.
TIPOS_TOTALES = [
    'Día Completo', 'Enfermedad', 'Examen', 'Fallecimiento de Familiar', 'Sin goce Haberes', 'Paro', 'Paro de Transporte',
    'Ausencia sin justificar', 'No Justificada', 'Licencia Gremial Completa', 'Licencia por Maternidad', 'Día Religioso',
    'Casamiento Hijos', 'Licencia Deportiva', 'Trámites pre-matrimoniales',
]
TIPOS_PARCIALES = [
    NOMBRE_AUSENCIA_PARCIAL, 'Llegada Tarde', 'Llegada Tarde y Salida Temprana', 'Salida Temprana', 'Salida Anticipada',
    'Salida Temprano', 'Salida con Regreso', 'Permiso para llegar tarde', 'Permiso para salir temprano', 'Cita Médica',
    'Acompañamiento cita medica', 'Acompañamiento a Cita Médica', 'Trámites Personales', 'Problema personal',
    'Licencia Gremial Media Jornada', 'Carga pública', 'Citación Judicial',
]
# Motivos que lleva comprobante (los demás no: Sin justificar, Problema de Transporte, Olvido de Credencial, Otro Motivo...).
MOTIVOS_CON_COMPROBANTE = [
    'Enfermedad', 'Cita Médica', 'Acompañamiento a Cita Médica', 'Examen', 'Donación de Sangre', 'Fallecimiento de Familiar',
    'Carga Pública', 'Trámite Personal', 'Familiar Enfermo', 'Licencia ART', 'Mudanza', 'Citación Judicial',
]
# Motivos nuevos para los tipos heredados que no tenían uno equivalente: nombre -> lleva comprobante.
MOTIVOS_NUEVOS = {'Familiar Enfermo': True, 'Licencia ART': True, 'Mudanza': True, 'Citación Judicial': True,
                  'Sin Goce de Haberes': False, 'Problema Personal': False}
# Tipo heredado (o repetido) -> (tipo vigente, motivo). Motivo None: se conserva el que tenga la novedad.
EQUIVALENCIAS = {
    'Licencia por Enfermedad': (NOMBRE_DIA_COMPLETO, 'Enfermedad'),
    'M Enfermedad': (NOMBRE_DIA_COMPLETO, 'Enfermedad'),
    'Enfermedad': (NOMBRE_DIA_COMPLETO, 'Enfermedad'),
    'Licencia por Examen': (NOMBRE_DIA_COMPLETO, 'Examen'),
    'Examen': (NOMBRE_DIA_COMPLETO, 'Examen'),
    'Licencia Fallecimiento Familiar': (NOMBRE_DIA_COMPLETO, 'Fallecimiento de Familiar'),
    'M Fallecimiento Familiar': (NOMBRE_DIA_COMPLETO, 'Fallecimiento de Familiar'),
    'Fallecimiento de Familiar': (NOMBRE_DIA_COMPLETO, 'Fallecimiento de Familiar'),
    'Familiar Enfermo': (NOMBRE_DIA_COMPLETO, 'Familiar Enfermo'),
    'M Familiar Enfermo': (NOMBRE_DIA_COMPLETO, 'Familiar Enfermo'),
    'Licencia ART': (NOMBRE_DIA_COMPLETO, 'Licencia ART'),
    'M ART': (NOMBRE_DIA_COMPLETO, 'Licencia ART'),
    'ART ALTA': (NOMBRE_DIA_COMPLETO, 'Licencia ART'),
    'Mudanza': (NOMBRE_DIA_COMPLETO, 'Mudanza'),
    'M Mudanza': (NOMBRE_DIA_COMPLETO, 'Mudanza'),
    'Sin goce Haberes': (NOMBRE_DIA_COMPLETO, 'Sin Goce de Haberes'),
    'Donación Sangre': (NOMBRE_DIA_COMPLETO, 'Donación de Sangre'),
    'Ausencia sin justificar': (NOMBRE_DIA_COMPLETO, 'Sin justificar'),
    'Cita Médica': (NOMBRE_AUSENCIA_PARCIAL, 'Cita Médica'),
    'Acompañamiento cita medica': (NOMBRE_AUSENCIA_PARCIAL, 'Acompañamiento a Cita Médica'),
    'Acompañamiento a Cita Médica': (NOMBRE_AUSENCIA_PARCIAL, 'Acompañamiento a Cita Médica'),
    'Trámites Personales': (NOMBRE_AUSENCIA_PARCIAL, 'Trámite Personal'),
    'Problema personal': (NOMBRE_AUSENCIA_PARCIAL, 'Problema Personal'),
    'Citación Judicial': (NOMBRE_AUSENCIA_PARCIAL, 'Citación Judicial'),
    'Salida Temprano': (NOMBRE_SALIDA_TEMPRANA, None),
    'Salida Anticipada': (NOMBRE_SALIDA_TEMPRANA, None),
}


def clave(texto):
    """Nombre para comparar: sin tildes, sin mayúsculas y sin espacios de más («Cita  médica» = «cita medica»)."""
    sin = ''.join(c for c in unicodedata.normalize('NFKD', texto or '') if not unicodedata.combining(c))
    return ' '.join(sin.lower().split())


def preparar_catalogo(modelo_tipo, modelo_motivo):
    """Deja el catálogo listo para el criterio de ausentismo. Se puede repetir. Recibe los modelos para poder usarse desde
    una migración (modelos históricos). Solo toca los tipos y motivos que reconoce por nombre; si un tipo vigente o un motivo
    de destino no existe, esa equivalencia se saltea (en una base vacía no hace nada salvo crear lo que falta).
    Devuelve un diccionario con lo que hizo."""
    hecho = Counter()
    motivos = {clave(m.name): m for m in modelo_motivo.objects.all()}
    if motivos:                     # base con datos: se crean los motivos que faltan para los tipos heredados
        for nombre, comprobante in MOTIVOS_NUEVOS.items():
            if clave(nombre) not in motivos:
                motivos[clave(nombre)] = modelo_motivo.objects.create(name=nombre, requires_document=comprobante)
                hecho['motivos_creados'] += 1
        con_comprobante = {clave(n) for n in MOTIVOS_CON_COMPROBANTE}
        for k, m in motivos.items():
            if k in con_comprobante and not m.requires_document:
                m.requires_document = True
                m.save(update_fields=['requires_document'])
                hecho['motivos_con_comprobante'] += 1
    tipos = {}
    for t in modelo_tipo.objects.order_by('pk'):
        tipos.setdefault(clave(t.name), t)
    if not tipos:
        return dict(hecho)
    if clave(NOMBRE_AUSENCIA_PARCIAL) not in tipos:
        tipos[clave(NOMBRE_AUSENCIA_PARCIAL)] = modelo_tipo.objects.create(name=NOMBRE_AUSENCIA_PARCIAL, absence_kind='PARCIAL')
        hecho['tipos_creados'] += 1
    totales, parciales = {clave(n) for n in TIPOS_TOTALES}, {clave(n) for n in TIPOS_PARCIALES}
    for k, t in tipos.items():
        clase = 'PARCIAL' if k in parciales else 'TOTAL' if (k in totales or t.certificate_reason) else ''
        if clase and t.absence_kind != clase:
            t.absence_kind = clase
            t.save(update_fields=['absence_kind'])
            hecho['tipos_clasificados'] += 1
    for viejo, (vigente, motivo) in EQUIVALENCIAS.items():
        t, destino = tipos.get(clave(viejo)), tipos.get(clave(vigente))
        m = motivos.get(clave(motivo)) if motivo else None
        if t is None or destino is None or t.pk == destino.pk or (motivo and m is None):
            continue
        if (t.replaced_by_id, t.replaced_reason_id, t.active) != (destino.pk, m.pk if m else None, False):
            t.replaced_by, t.replaced_reason, t.active = destino, m, False
            t.save(update_fields=['replaced_by', 'replaced_reason', 'active'])
            hecho['tipos_unificados'] += 1
    return dict(hecho)


def es_generico(tipo):
    """True si es el tipo «Ausencia Parcial» (un comodín: una importación con el tipo real lo reemplaza sin preguntar)."""
    return tipo is not None and clave(tipo.name) == clave(NOMBRE_AUSENCIA_PARCIAL)


def reemplazable(tipo):
    """True si una novedad de este tipo se puede pisar con la del archivo sin «Reemplazar»: tipo heredado con equivalente
    o el comodín «Ausencia Parcial» (criterio de RRHH: la importación con Tipo + Motivo reemplaza lo heredado)."""
    return tipo is not None and (tipo.replaced_by_id is not None or es_generico(tipo))


def motivo_viejo(tipo, motivo):
    """Valor para AbsenceCertificate.reason (la lista fija de antes), deducido del tipo o del motivo."""
    if tipo is not None and tipo.certificate_reason:
        return tipo.certificate_reason
    nombre = clave(motivo.name) if motivo is not None else ''
    if any(p in nombre for p in ('enfermedad', 'art', 'covid')) and 'familiar' not in nombre:
        return 'ENFERMEDAD'
    if 'familiar' in nombre or 'acompanamiento' in nombre:
        return 'FAMILIAR'
    if 'examen' in nombre or 'estudio' in nombre:
        return 'ESTUDIO'
    if 'mudanza' in nombre:
        return 'MUDANZA'
    return 'OTRO'


# =====================================================================================
# Novedades -> certificados
# =====================================================================================
def consolidar(desde=CORTE, hasta=None, empleados=None, aplicar=True):
    """Deja cada novedad de ausentismo del rango enlazada a su certificado, con el criterio de RRHH:
      * total: los días seguidos (misma persona, tipo y motivo) son un certificado; parcial: uno por día;
      * reusa los certificados que ya tienen esas novedades (prefiere el que tiene archivos), les corrige tipo, motivo y
        período, y une los que quedaron partidos (sus archivos pasan al que queda y el vacío se borra);
      * los comprobantes cargados en las novedades pasan también al certificado (el mismo archivo, sin copiarlo).
    Nunca toca lo anterior a `CORTE` ni los certificados que empiezan antes de `desde` o terminan después de `hasta`.
    Con aplicar=False hace todo y lo deshace (ensayo en seco). Devuelve un resumen (Counter)."""
    from .certificados import feriados_en, son_consecutivos
    from .models import AbsenceCertificate, AbsenceCertificateDocument, AttendanceDocument, AttendanceRecord, LeaveType

    desde = max(desde or CORTE, CORTE)
    resumen = Counter()
    if hasta is not None and hasta < desde:
        return resumen
    with transaction.atomic():
        tipos = {t.pk: t for t in LeaveType.objects.all() if t.clase_ausentismo}
        consulta = AttendanceRecord.objects.filter(date__gte=desde, leave_type_id__in=list(tipos))
        if hasta is not None:
            consulta = consulta.filter(date__lte=hasta)
        if empleados is not None:
            consulta = consulta.filter(employee_id__in=list(empleados))
        registros = list(consulta.order_by('employee_id', 'date'))
        if not registros:
            return resumen
        certs = {c.pk: c for c in AbsenceCertificate.objects.filter(pk__in={r.certificate_id for r in registros if r.certificate_id})}
        # certificados que se salen del rango: se dejan como están, con sus novedades (no se ve el período entero)
        fijos = {pk for pk, c in certs.items() if c.start_date < desde or (hasta is not None and c.end_date > hasta)}
        con_archivos = set(AbsenceCertificateDocument.objects.filter(certificate_id__in=list(certs)).values_list('certificate_id', flat=True))
        feriados = feriados_en(min(r.date for r in registros), max(r.date for r in registros))

        # 1) grupos: días seguidos de la misma persona, tipo y motivo (solo totales); las parciales, de a una
        grupos, actual = [], None
        for r in registros:
            if r.certificate_id in fijos:
                actual = None
                continue
            k = (r.employee_id, r.leave_type_id, r.reason_id)
            if (actual is not None and actual['clave'] == k and tipos[r.leave_type_id].clase_ausentismo == 'TOTAL'
                    and son_consecutivos(actual['regs'][-1].date, r.date, feriados)):
                actual['regs'].append(r)
            else:
                actual = {'clave': k, 'regs': [r]}
                grupos.append(actual)

        # 2) un certificado por grupo: se reusa uno de los que ya tienen esas novedades o se crea
        usados, tomados = set(), defaultdict(Counter)       # tomados[cert viejo][cert que se quedó con sus novedades]
        documentos = defaultdict(list)
        for d in AttendanceDocument.objects.filter(record_id__in=[r.pk for r in registros]).order_by('date', 'order', 'pk'):
            documentos[d.record_id].append(d)
        for g in grupos:
            regs = g['regs']
            emp, tipo_id, motivo_id = g['clave']
            tipo = tipos[tipo_id]
            inicio, fin = regs[0].date, regs[-1].date
            candidatos = sorted({r.certificate_id for r in regs if r.certificate_id and r.certificate_id not in usados},
                                key=lambda pk: (pk not in con_archivos, pk))
            if candidatos:
                cert = certs[candidatos[0]]
                antes = (cert.leave_type_id, cert.motivo_id, cert.start_date, cert.end_date)
                if antes != (tipo_id, motivo_id, inicio, fin):
                    cert.leave_type_id, cert.motivo_id, cert.start_date, cert.end_date = tipo_id, motivo_id, inicio, fin
                    if not cert.reason or tipo.certificate_reason:
                        cert.reason = motivo_viejo(tipo, regs[0].reason if motivo_id else None)
                    cert.save(update_fields=['leave_type', 'motivo', 'start_date', 'end_date', 'reason'])
                    resumen['certificados_corregidos'] += 1
            else:
                comentarios = []
                for r in regs:
                    if r.comments and r.comments not in comentarios:
                        comentarios.append(r.comments)
                cert = AbsenceCertificate.objects.create(
                    employee_id=emp, leave_type=tipo, motivo_id=motivo_id, reason=motivo_viejo(tipo, regs[0].reason if motivo_id else None),
                    start_date=inicio, end_date=fin, observations='; '.join(comentarios)[:1000] or None)
                certs[cert.pk] = cert
                resumen['certificados_creados'] += 1
                resumen['creados_' + tipo.clase_ausentismo.lower()] += 1
            usados.add(cert.pk)
            cambian = [r for r in regs if r.certificate_id != cert.pk]
            for r in cambian:
                if r.certificate_id:
                    tomados[r.certificate_id][cert.pk] += 1
            if cambian:
                AttendanceRecord.objects.filter(pk__in=[r.pk for r in cambian]).update(certificate=cert)
                for r in cambian:
                    r.certificate_id = cert.pk
                resumen['novedades_enlazadas'] += len(cambian)
            # comprobantes de las novedades -> también al certificado (mismo archivo)
            ya = set(AbsenceCertificateDocument.objects.filter(certificate=cert).values_list('file', flat=True))
            nuevos = []
            for r in regs:
                for d in documentos.get(r.pk, []):
                    if d.file.name and d.file.name not in ya:
                        ya.add(d.file.name)
                        nuevos.append(AbsenceCertificateDocument(certificate=cert, file=d.file.name))
            if nuevos:
                AbsenceCertificateDocument.objects.bulk_create(nuevos)
                con_archivos.add(cert.pk)
                resumen['archivos_al_certificado'] += len(nuevos)

        # 3) certificados que se quedaron sin novedades: sus archivos van al que se quedó con ellas y se borran
        for viejo, destinos in tomados.items():
            if viejo in usados or AttendanceRecord.objects.filter(certificate_id=viejo).exists():
                continue
            destino = destinos.most_common(1)[0][0]
            ya = set(AbsenceCertificateDocument.objects.filter(certificate_id=destino).values_list('file', flat=True))
            for d in AbsenceCertificateDocument.objects.filter(certificate_id=viejo):
                if d.file.name in ya:
                    d.delete()                  # el mismo archivo ya está en el destino (solo se borra el registro)
                else:
                    d.certificate_id = destino
                    d.save(update_fields=['certificate'])
            viejo_cert = certs[viejo]
            if viejo_cert.observations:
                dest = certs[destino]
                if viejo_cert.observations not in (dest.observations or ''):
                    dest.observations = '; '.join(filter(None, [dest.observations, viejo_cert.observations]))[:1000]
                    dest.save(update_fields=['observations'])
            viejo_cert.delete()
            resumen['certificados_unidos'] += 1
        if not aplicar:
            transaction.set_rollback(True)
    return resumen


def unificar(desde=CORTE, hasta=None, aplicar=False):
    """Pasa las novedades del rango con tipos heredados (o repetidos) al tipo vigente + motivo y después consolida los
    certificados del rango. Un heredado parcial sin más datos va a «Llegada Tarde» o «Salida Temprana» si sus marcas lo
    dicen, si no a «Ausencia Parcial». Nada anterior a `CORTE`. Con aplicar=False es un ensayo (no guarda nada)."""
    from .models import AttendanceRecord, LeaveType

    desde = max(desde or CORTE, CORTE)
    resumen = Counter()
    with transaction.atomic():
        por_clave = {clave(t.name): t for t in LeaveType.objects.order_by('-pk')}
        tarde, temprana = por_clave.get(clave(NOMBRE_LLEGADA_TARDE)), por_clave.get(clave(NOMBRE_SALIDA_TEMPRANA))
        consulta = (AttendanceRecord.objects.filter(date__gte=desde, leave_type__replaced_by__isnull=False)
                    .select_related('leave_type__replaced_by', 'leave_type__replaced_reason'))
        if hasta is not None:
            consulta = consulta.filter(date__lte=hasta)
        for r in consulta:
            viejo = r.leave_type
            nuevo = viejo.replaced_by
            if es_generico(nuevo):
                if r.late_arrival and not r.early_departure and tarde is not None:
                    nuevo = tarde
                elif r.early_departure and not r.late_arrival and temprana is not None:
                    nuevo = temprana
            r.leave_type = nuevo
            campos = ['leave_type']
            if r.reason_id is None and viejo.replaced_reason_id:
                r.reason_id = viejo.replaced_reason_id
                campos.append('reason')
            if nuevo.clase_ausentismo == 'TOTAL' and not r.absence:
                r.absence = True
                campos.append('absence')
            r.save(update_fields=campos)
            resumen['novedades_unificadas'] += 1
            resumen[f'{viejo.name} -> {nuevo.name}'] += 1
        resumen.update(consolidar(desde, hasta, aplicar=True))
        if not aplicar:
            transaction.set_rollback(True)
    return resumen
