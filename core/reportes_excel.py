"""Excel de los reportes: las mismas tablas que la pantalla. Los textos que empiezan con = + - @ se neutralizan (inyección de fórmulas).

Se arma con openpyxl a partir del dict que devuelve core.reportes.armar_reportes. Una hoja por tabla: Resumen, dotación por
área y por sector, ingresos y egresos, ausentismo, embudo de selección y búsquedas abiertas.
"""
import io

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

# Caracteres con los que un texto sería interpretado como fórmula por Excel/LibreOffice.
_PELIGROSOS = ('=', '+', '-', '@', '\t', '\r')
_ENCABEZADO = PatternFill('solid', fgColor='1F2A5C')


def texto_seguro(valor):
    """Un texto que Excel/LibreOffice podrían tomar como fórmula se guarda con un apóstrofo adelante (queda como texto)."""
    valor = ILLEGAL_CHARACTERS_RE.sub('', valor)[:32000]
    return "'" + valor if valor.startswith(_PELIGROSOS) else valor


def _poner(ws, fila, col, valor, formato=None):
    # Todo texto pasa por texto_seguro: los datos vienen de personas (nombres de búsquedas, áreas) y no son de fiar.
    if isinstance(valor, str):
        valor = texto_seguro(valor)
    celda = ws.cell(row=fila, column=col, value=valor)
    if isinstance(valor, str):
        celda.data_type = 's'                  # nunca fórmula
    if formato:
        celda.number_format = formato
    return celda


def _hoja(libro, titulo, encabezados, filas, formatos=None, primera=False, anchos=None):
    # `formatos` y `anchos` son dicts {índice de columna desde 0: formato numérico / ancho}. La primera hoja reutiliza la que trae el libro.
    ws = libro.active if primera else libro.create_sheet()
    ws.title = titulo
    for c, texto in enumerate(encabezados, 1):
        celda = _poner(ws, 1, c, texto)
        celda.font, celda.fill = Font(bold=True, color='FFFFFF'), _ENCABEZADO
        celda.alignment = Alignment(wrap_text=True, vertical='center')
    for r, fila in enumerate(filas, 2):
        for c, valor in enumerate(fila, 1):
            _poner(ws, r, c, valor, (formatos or {}).get(c - 1))
    for c in range(1, len(encabezados) + 1):
        ws.column_dimensions[get_column_letter(c)].width = (anchos or {}).get(c - 1, 18)
    ws.freeze_panes = 'A2'
    return ws


def armar_excel(r, usuario=''):
    """Bytes del libro .xlsx, listos para entregar, con el reporte `r` de core.reportes.armar_reportes.

    `usuario` solo se anota en la hoja Resumen (quién lo generó)."""
    libro = Workbook()
    pct = '0.0'     # formato numérico de un decimal para los porcentajes
    # Hoja Resumen: pares (indicador, valor). Los valores sin dato se muestran como «—».
    resumen = [
        ('Período', f'{r["desde"]:%d/%m/%Y} al {r["hasta"]:%d/%m/%Y}'),
        ('Generado', f'{timezone.localtime():%d/%m/%Y %H:%M}' + (f' por {usuario}' if usuario else '')),
        ('Dotación activa hoy', r['activos_hoy']),
        ('Dotación al inicio del período', r['dotacion_inicio']),
        ('Dotación al final del período', r['dotacion_fin']),
        ('Dotación promedio', r['dotacion_promedio']),
        ('Ingresos', r['ingresos']),
        ('Egresos (bajas)', r['egresos']),
        ('Rotación (%)', r['rotacion'] if r['rotacion'] is not None else '—'),
        ('Fórmula de la rotación', r['formula_rotacion']),
        ('Días de ausencia (hábiles)', r['ausencias']),
        ('Ausentismo del período (%)', r['ausentismo'] if r['ausentismo'] is not None else '—'),
        ('Fórmula del ausentismo', r['formula_ausentismo'] + (f' Se restaron {r["feriados_en_periodo"]} feriado(s) activos.' if r['hay_feriados']
                                                             else ' No hay feriados cargados: no se restó ninguno.')),
        ('Llegadas tarde', r['tardes']),
        ('Legajos sin fecha de ingreso (excluidos)', r['sin_ingreso']),
        ('…de ellos con baja en el período', r['sin_ingreso_con_baja']),
        ('Bajas sin fecha de egreso (no cuentan)', r['baja_sin_fecha']),
        ('Postulaciones creadas en el período', r['postulaciones']),
        ('Búsquedas abiertas', r['busquedas_abiertas']),
    ]
    _hoja(libro, 'Resumen', ['Indicador', 'Valor'], resumen, primera=True, anchos={0: 42, 1: 70})
    _hoja(libro, 'Dotación por área', ['Área', 'Personas activas'], [(a['nombre'], a['n']) for a in r['areas']], anchos={0: 40})
    _hoja(libro, 'Dotación por sector', ['Sector', 'Área', 'Personas activas'],
          [(s['nombre'], s['area'], s['n']) for s in r['sectores']], anchos={0: 40, 1: 40})
    _hoja(libro, 'Ingresos y egresos', ['Mes', 'Ingresos', 'Egresos', 'Dotación a fin de mes'],
          [(m['etq'], m['ingresos'], m['egresos'], m['dotacion']) for m in r['meses']])
    _hoja(libro, 'Ausentismo', ['Mes', 'Días hábiles', 'Dotación a fin de mes', 'Días de ausencia', 'Ausentismo (%)', 'Llegadas tarde'],
          [(m['etq'], m['habiles'], m['dotacion'], m['ausencias'], m['ausentismo'] if m['ausentismo'] is not None else '—', m['tardes'])
           for m in r['meses']], formatos={4: pct})
    _hoja(libro, 'Embudo de selección', ['Etapa', 'Postulaciones'], [(e['etapa'], e['n']) for e in r['embudo']], anchos={0: 30})
    _hoja(libro, 'Búsquedas abiertas', ['Búsqueda', 'Cliente / Área', 'Postulaciones'],
          [(b['titulo'], b['cliente'], b['postulaciones']) for b in r['busquedas']], anchos={0: 50, 1: 30})
    salida = io.BytesIO()
    libro.save(salida)
    return salida.getvalue()
