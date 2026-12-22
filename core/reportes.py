"""Cálculo de los reportes de RRHH (página /reportes/ y descarga en Excel). Todo con agregaciones en la base: la cantidad de consultas
no depende de la cantidad de legajos ni de novedades (solo de la cantidad de meses del período, y ni siquiera: son consultas fijas).

Definiciones (también se muestran en pantalla):
  * Una persona está en la dotación de un día D si ingresó hasta D y su egreso es posterior a D (o es un legajo activo sin fecha de egreso).
    Los ingresos anteriores de quien volvió (Historial de ingresos) cuentan como períodos propios.
  * Legajos sin fecha de ingreso: no se puede saber cuándo estuvieron, así que quedan afuera de la dotación, los ingresos, los egresos y la
    rotación; se cuentan aparte.
  * Rotación = bajas del período ÷ dotación promedio × 100; dotación promedio = (dotación al inicio + dotación al final) ÷ 2.
  * Ausentismo del mes = días de ausencia ÷ (días hábiles × dotación a fin de mes) × 100. Días de ausencia: novedades de asistencia con tipo que
    «cuenta como ausencia» (o marcadas como ausencia) en días hábiles (lunes a viernes, sin feriados activos si existe el modelo Holiday).
"""
import calendar
import datetime

from django.apps import apps
from django.db.models import Count, Q
from django.db.models.functions import TruncMonth

from employees.models import AttendanceRecord, Employee, EmploymentPeriod

MAX_MESES = 60
MESES_CORTOS = ['ene', 'feb', 'mar', 'abr', 'may', 'jun', 'jul', 'ago', 'sep', 'oct', 'nov', 'dic']
FORMULA_ROTACION = 'Rotación = bajas del período ÷ dotación promedio × 100, con dotación promedio = (dotación al inicio + dotación al final) ÷ 2.'
FORMULA_AUSENTISMO = ('Ausentismo del mes = días de ausencia ÷ (días hábiles del mes × dotación a fin de mes) × 100. '
                      'Días hábiles: lunes a viernes, sin feriados.')


# ------------------------------------------------------------------------------------------------
# Período
# ------------------------------------------------------------------------------------------------
def _fecha(texto):
    """Texto AAAA-MM-DD a fecha; None si está vacío, mal escrito o fuera de 1900-2100."""
    try:
        fecha = datetime.date.fromisoformat((texto or '').strip())
    except ValueError:
        return None
    return fecha if 1900 <= fecha.year <= 2100 else None     # 0001-01-01 o 9999-12-31 rompían el cálculo de meses


def _hace_meses(fecha, meses):
    """Primer día del mes que queda `meses` meses antes de `fecha`."""
    total = fecha.year * 12 + fecha.month - 1 - meses
    return datetime.date(total // 12, total % 12 + 1, 1)


def leer_periodo(params, hoy):
    """(desde, hasta, avisos) a partir de ?desde=AAAA-MM-DD&hasta=AAAA-MM-DD. Por defecto: los últimos 12 meses (11 anteriores + el actual)."""
    avisos = []
    desde, hasta = _fecha(params.get('desde')), _fecha(params.get('hasta'))
    if (params.get('desde') and desde is None) or (params.get('hasta') and hasta is None):
        avisos.append('Alguna fecha del período no se entendió y se usó la de por defecto.')
    hasta = hasta or hoy
    desde = desde or _hace_meses(hasta, 11)
    if desde > hasta:
        desde, hasta = hasta, desde
        avisos.append('La fecha «desde» era posterior a «hasta»: se invirtieron.')
    if (hasta.year * 12 + hasta.month) - (desde.year * 12 + desde.month) + 1 > MAX_MESES:
        desde = _hace_meses(hasta, MAX_MESES - 1)
        avisos.append(f'El período se limitó a {MAX_MESES} meses.')
    return desde, hasta, avisos


def meses_del_periodo(desde, hasta):
    """Un dict por mes calendario del período; `ini`/`fin` son el tramo del mes que cae dentro del período."""
    meses, anio, mes = [], desde.year, desde.month
    while (anio, mes) <= (hasta.year, hasta.month):
        ultimo = datetime.date(anio, mes, calendar.monthrange(anio, mes)[1])
        meses.append({'clave': datetime.date(anio, mes, 1), 'etq': f'{MESES_CORTOS[mes - 1]} {anio}',
                      'ini': max(datetime.date(anio, mes, 1), desde), 'fin': min(ultimo, hasta)})
        anio, mes = (anio + 1, 1) if mes == 12 else (anio, mes + 1)
    return meses


def feriados_activos(desde, hasta):
    """(fechas, hay_modelo). El modelo employees.Holiday lo agrega otra parte del sistema: si todavía no existe, no se resta nada."""
    try:
        Holiday = apps.get_model('employees', 'Holiday')
    except LookupError:
        return set(), False
    campos = {f.name for f in Holiday._meta.get_fields()}
    campo = next((n for n in ('date', 'fecha') if n in campos), None)
    if campo is None:
        return set(), False
    filtro = {f'{campo}__gte': desde, f'{campo}__lte': hasta}
    for activo in ('active', 'is_active', 'activo'):
        if activo in campos:
            filtro[activo] = True
            break
    return set(Holiday.objects.filter(**filtro).values_list(campo, flat=True)), True


def dias_habiles(ini, fin, feriados):
    """Cantidad de días de lunes a viernes entre `ini` y `fin` (ambos incluidos), sin contar los `feriados`."""
    dia, n = ini, 0
    while dia <= fin:
        if dia.weekday() < 5 and dia not in feriados:
            n += 1
        dia += datetime.timedelta(days=1)
    return n


# ------------------------------------------------------------------------------------------------
# Dotación
# ------------------------------------------------------------------------------------------------
def dotacion_en(fechas):
    """{fecha: personas en la dotación ese día}, con una consulta por modelo (Employee y Historial de ingresos)."""
    fechas = sorted(set(fechas))
    # Una agregación con un Count condicional por fecha: una sola consulta por modelo sin importar cuántas fechas se pidan.
    # Legajos: ingresó hasta la fecha y no se había ido (o sigue activo sin fecha de egreso).
    legajos = {f'd{i}': Count('id', filter=Q(hire_date__lte=d) & (Q(termination_date__gt=d) | Q(termination_date__isnull=True, is_active=True)))
               for i, d in enumerate(fechas)}
    # Períodos anteriores de quien volvió: cuentan si ese período abarcaba la fecha (ingreso hasta ella y egreso posterior).
    previos = {f'd{i}': Count('id', filter=Q(hire_date__lte=d, termination_date__gt=d)) for i, d in enumerate(fechas)}
    a, b = Employee.objects.aggregate(**legajos), EmploymentPeriod.objects.aggregate(**previos)
    return {d: a[f'd{i}'] + b[f'd{i}'] for i, d in enumerate(fechas)}


def _por_mes(modelo, campo, desde, hasta, extra=None):
    """{primer día del mes: cantidad} de `modelo` agrupado por el campo fecha `campo`, dentro del período.

    Se ignoran los registros sin fecha de ingreso (hire_date), porque no se sabe cuándo estuvieron. `extra` es un Q opcional.
    """
    consulta = modelo.objects.filter(**{f'{campo}__gte': desde, f'{campo}__lte': hasta, 'hire_date__isnull': False})
    if extra:
        consulta = consulta.filter(extra)
    return {f['m']: f['n'] for f in consulta.annotate(m=TruncMonth(campo)).values('m').annotate(n=Count('id'))}


def _ancho(valor, maximo):
    """Ancho en % (mínimo 3, para que se vea) de una barra respecto del máximo de la serie; 0 si no hay valor."""
    return max(3, round(100 * valor / maximo)) if valor and maximo else 0


# ------------------------------------------------------------------------------------------------
# Reporte completo
# ------------------------------------------------------------------------------------------------
def armar_reportes(desde, hasta):
    """Calcula todos los reportes del período y devuelve un dict listo para la plantilla y para el Excel.

    Secciones: dotación por área y sector, ingresos/egresos/rotación, ausentismo y llegadas tarde, y selección (embudo de
    postulaciones y búsquedas abiertas). Las claves ('ancho', 'ancho_aus', etc.) son porcentajes para dibujar barras.
    """
    meses = meses_del_periodo(desde, hasta)
    feriados, hay_feriados = feriados_activos(desde, hasta)
    out = {'desde': desde, 'hasta': hasta, 'hay_feriados': hay_feriados, 'feriados_en_periodo': len(feriados)}

    # --- Dotación activa hoy por área y por sector ---
    # Una sola consulta agrupada; los legajos sin área o sector van a una fila «Sin ... asignado».
    filas = (Employee.objects.filter(is_active=True).values('area_rel__name', 'sector_rel__name', 'sector_rel__area_rel__name').annotate(n=Count('id')))
    por_area, por_sector = {}, {}
    for f in filas:
        area = f['area_rel__name'] or 'Sin área asignada'
        sector = f['sector_rel__name'] or 'Sin sector asignado'
        area_del_sector = (f['sector_rel__area_rel__name'] or '—') if f['sector_rel__name'] else '—'
        por_area[area] = por_area.get(area, 0) + f['n']
        por_sector[(sector, area_del_sector)] = por_sector.get((sector, area_del_sector), 0) + f['n']
    out['areas'] = sorted(({'nombre': k, 'n': v} for k, v in por_area.items()), key=lambda x: (-x['n'], x['nombre']))
    out['sectores'] = sorted(({'nombre': k[0], 'area': k[1], 'n': v} for k, v in por_sector.items()), key=lambda x: (-x['n'], x['nombre']))
    out['activos_hoy'] = sum(por_area.values())
    for lista in (out['areas'], out['sectores']):
        maximo = max((x['n'] for x in lista), default=0)
        for x in lista:
            x['ancho'] = _ancho(x['n'], maximo)

    # --- Ingresos, egresos y rotación ---
    # La dotación «al inicio» se mide el día anterior al comienzo del período; la de cada mes, en su último día dentro del período.
    dia_antes = desde - datetime.timedelta(days=1)
    dot = dotacion_en([dia_antes, hasta] + [m['fin'] for m in meses])
    # Los movimientos salen de dos fuentes: legajos actuales y períodos anteriores (reingresos) del Historial de ingresos.
    ingresos, egresos = {}, {}
    for modelo in (Employee, EmploymentPeriod):
        for k, n in _por_mes(modelo, 'hire_date', desde, hasta).items():
            ingresos[k] = ingresos.get(k, 0) + n
        for k, n in _por_mes(modelo, 'termination_date', desde, hasta).items():
            egresos[k] = egresos.get(k, 0) + n
    for m in meses:
        m['ingresos'], m['egresos'] = ingresos.get(m['clave'], 0), egresos.get(m['clave'], 0)
        m['dotacion'] = dot[m['fin']]
    total_ing, total_egr = sum(m['ingresos'] for m in meses), sum(m['egresos'] for m in meses)
    inicio, fin = dot[dia_antes], dot[hasta]
    promedio = (inicio + fin) / 2
    # Casos que el cálculo no puede ubicar en el tiempo: se informan aparte para que no pasen inadvertidos.
    sin_ingreso = Employee.objects.filter(hire_date__isnull=True).aggregate(
        total=Count('id'), con_baja=Count('id', filter=Q(termination_date__gte=desde, termination_date__lte=hasta)))
    out.update({
        'dotacion_inicio': inicio, 'dotacion_fin': fin, 'dotacion_promedio': promedio,
        'ingresos': total_ing, 'egresos': total_egr,
        'rotacion': round(100 * total_egr / promedio, 1) if promedio else None,
        'sin_ingreso': sin_ingreso['total'], 'sin_ingreso_con_baja': sin_ingreso['con_baja'],
        'baja_sin_fecha': Employee.objects.filter(is_active=False, termination_date__isnull=True, hire_date__isnull=False).count(),
        'formula_rotacion': FORMULA_ROTACION,
    })

    # --- Ausentismo y llegadas tarde (novedades de asistencia) ---
    habil = Q(date__week_day__in=[2, 3, 4, 5, 6])              # lunes a viernes (Django: 1 = domingo)
    if feriados:
        habil &= ~Q(date__in=list(feriados))
    # Ausencia: marcada en la novedad o por el tipo de licencia; las llegadas tarde se cuentan todos los días, no solo los hábiles.
    ausente = Q(absence=True) | Q(leave_type__marks_absence=True)
    tarde = Q(late_arrival=True) | Q(leave_type__marks_late=True)
    novedades = {f['m']: f for f in AttendanceRecord.objects.filter(date__gte=desde, date__lte=hasta)
                 .annotate(m=TruncMonth('date')).values('m')
                 .annotate(aus=Count('id', filter=ausente & habil), tar=Count('id', filter=tarde))}
    # base = días hábiles × dotación (los «días-persona» posibles). El ausentismo del período es el total de ausencias sobre la suma de bases.
    base_total = dias_total = 0
    for m in meses:
        f = novedades.get(m['clave'], {})
        m['habiles'] = dias_habiles(m['ini'], m['fin'], feriados)
        m['ausencias'], m['tardes'] = f.get('aus', 0), f.get('tar', 0)
        base = m['habiles'] * m['dotacion']
        m['ausentismo'] = round(100 * m['ausencias'] / base, 2) if base else None
        base_total += base
        dias_total += m['ausencias']
    out['ausentismo'] = round(100 * dias_total / base_total, 2) if base_total else None
    out['ausencias'] = dias_total
    out['tardes'] = sum(m['tardes'] for m in meses)
    out['formula_ausentismo'] = FORMULA_AUSENTISMO
    max_aus = max((m['ausentismo'] or 0 for m in meses), default=0)
    max_tar = max((m['tardes'] for m in meses), default=0)
    max_mov = max((max(m['ingresos'], m['egresos']) for m in meses), default=0)
    for m in meses:
        m['ancho_aus'], m['ancho_tar'] = _ancho(m['ausentismo'] or 0, max_aus), _ancho(m['tardes'], max_tar)
    out['meses'] = meses
    out['grafico'] = _geometria_movimientos(meses, max_mov)

    # --- Selección (recruitment) ---
    # Import local para no acoplar la carga de este módulo con recruitment.
    from recruitment.models import Application, Position
    # Postulaciones creadas en el período, contadas por etapa actual (no es un embudo histórico: cada una cuenta donde está hoy).
    cuenta = dict(Application.objects.filter(created_at__date__gte=desde, created_at__date__lte=hasta)
                  .values_list('stage').annotate(n=Count('id')))
    embudo = [{'etapa': nombre, 'n': cuenta.get(clave, 0)} for clave, nombre in Application.Stage.choices]
    maximo = max((e['n'] for e in embudo), default=0)
    for e in embudo:
        e['ancho'] = _ancho(e['n'], maximo)
    out['embudo'], out['postulaciones'] = embudo, sum(e['n'] for e in embudo)
    # Búsquedas abiertas con la cantidad de postulaciones (de siempre, no solo del período); las 30 con más.
    abiertas = Position.objects.filter(status=Position.Status.OPEN)
    out['busquedas_abiertas'] = abiertas.count()
    out['busquedas'] = [{'titulo': p.title, 'cliente': p.client, 'postulaciones': p.n}
                        for p in abiertas.annotate(n=Count('applications')).order_by('-n', 'title')[:30]]
    return out


def _geometria_movimientos(meses, maximo):
    """Coordenadas enteras del gráfico de columnas (ingresos y egresos por mes): el SVG se arma en la plantilla con estos números."""
    ranura, alto, base = 52, 130, 150                           # con menos de 52 los meses del eje quedan pegados
    paso = max(1, -(-len(meses) // 12))                         # cada cuántos meses se escribe la etiqueta
    columnas = []
    for i, m in enumerate(meses):
        x = 8 + i * ranura
        h_i = max(2, round(alto * m['ingresos'] / maximo)) if m['ingresos'] else 0
        h_e = max(2, round(alto * m['egresos'] / maximo)) if m['egresos'] else 0
        columnas.append({'etq': m['etq'], 'mostrar': i % paso == 0, 'x_i': x + 8, 'x_e': x + 26, 'xt': x + 25,
                         'h_i': h_i, 'y_i': base - h_i, 'h_e': h_e, 'y_e': base - h_e,
                         'ingresos': m['ingresos'], 'egresos': m['egresos']})
    return {'columnas': columnas, 'ancho': 16 + len(meses) * ranura, 'base': base, 'alto_total': base + 22}
