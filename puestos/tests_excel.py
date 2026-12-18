"""Armado de Excel SINTÉTICOS para las pruebas (openpyxl, en memoria). Todos los nombres, textos y números son inventados:
el repositorio es público y los datos reales de la empresa no pueden aparecer acá.

Imitan la estructura de las planillas reales (hojas, columnas y rótulos) pero con puestos «de prueba». No es un módulo de pruebas
(no tiene TestCase); lo importan puestos/tests.py y compensaciones/tests.py.
"""
import datetime
from io import BytesIO

import openpyxl

# Factores sintéticos: (código, título de sección, cantidad de niveles). Los códigos son los del modelo; los números, inventados.
SECCIONES = [
    (1, 'educacion', 'ESTUDIOS', 5), (2, 'idioma', 'IDIOMA', 5), (3, 'tecnologias', 'MANEJO DE TECNOLOGÍAS', 5),
    (4, 'experiencia', 'EXPERIENCIA LABORAL', 5), (7, 'impacto', 'IMPACTO EN EL NEGOCIO', 5),
    (8, 'confidencial', 'INFORMACIÓN CONFIDENCIAL', 5), (9, 'decisiones', 'DECISIONES', 5), (10, 'contactos', 'CONTACTOS', 5),
    (11, 'complejidad', 'COMPLEJIDAD', 5),
]
LIDERAZGO = [('directa', 'En forma directa', 5), ('indirecta', 'En forma indirecta', 5),
             ('niveles_cargo', 'Tipo de niveles a cargo (elegí uno)', 6)]
ORDEN = ['educacion', 'idioma', 'tecnologias', 'experiencia', 'blandas', 'directa', 'indirecta', 'niveles_cargo', 'impacto',
         'confidencial', 'decisiones', 'contactos', 'complejidad']
# Ponderaciones inventadas (suman 1) y total de puntos inventado.
PONDERACIONES = dict(zip(ORDEN, [0.10, 0.05, 0.10, 0.10, 0.10, 0.05, 0.05, 0.10, 0.10, 0.05, 0.10, 0.05, 0.05]))
PUNTOS_TOTALES = 500
COMPETENCIAS = [('Alfa Uno', 'todos'), ('Beta Dos', 'todos'), ('Gamma Tres', 'liderazgo'), ('Delta Cuatro', 'liderazgo'),
                ('Épsilon Cinco', 'todos')]
CALIDAD = ['Control Uno', 'Control Dos', 'Control Tres', 'Control Cuatro', 'Control Cinco']
# Marcas por defecto de un puesto de prueba: código -> nivel.
MARCAS = {'educacion': 2, 'idioma': 1, 'tecnologias': 3, 'experiencia': 1, 'directa': 1, 'indirecta': 2, 'niveles_cargo': 3,
          'impacto': 2, 'confidencial': 4, 'decisiones': 3, 'contactos': 2, 'complejidad': 5}


def guardar(libro):
    """El libro como archivo en memoria (lo que sube un usuario)."""
    salida = BytesIO()
    libro.save(salida)
    salida.seek(0)
    return salida


def puntos_nivel(codigo, nivel, cantidad=5):
    """Puntos esperados de un nivel con la matriz sintética (misma fórmula que el Excel)."""
    j = PUNTOS_TOTALES * PONDERACIONES[codigo]
    if nivel == 1 and codigo not in ('educacion', 'complejidad'):
        return 0
    return j / cantidad * nivel


def puntos_blandas_uno():
    """Puntos de blandas del puesto sintético por defecto: promedio de los puntos de nivel de sus 5 competencias."""
    niveles = [4, 3, 2, 5, 1]
    return sum(puntos_nivel('blandas', n) for n in niveles) / len(niveles)


def hoja_valuacion(ws, corrido=False, marcas=None, competencias=None, calidad=None, puntos_cache=None, con_organigrama=True):
    """Escribe la hoja «Valuación» sintética. `marcas`: {código: nivel o lista de niveles (varias marcas) o None (sin marca)}."""
    d = -1 if corrido else 0
    marcas = dict(MARCAS if marcas is None else marcas)
    competencias = competencias or [('Alfa Uno', 4), ('Beta Dos', 3), ('Gamma Tres', 2), ('Delta Cuatro', 5), ('Épsilon Cinco', 1)]
    calidad = calidad or [(n, 2 + i % 3) for i, n in enumerate(CALIDAD)]

    def c(col, fila, valor):
        ws.cell(row=fila, column=col + d, value=valor)

    def niveles(fila, codigo, cantidad, espec=None):
        """Escribe los niveles desde `fila` y devuelve la fila siguiente (con 2 filas de aire)."""
        elegido = marcas.get(codigo)
        elegidos = elegido if isinstance(elegido, (list, tuple)) else [elegido]
        for n in range(1, cantidad + 1):
            c(2, fila, n)
            c(5, fila, f'Texto del nivel {n} de {codigo}.')
            if n in elegidos:
                c(3, fila, 'x' if n % 2 else 'X')
            if n == 2:
                c(5, fila + 1, f'Ej.: ejemplo del nivel 2 de {codigo}')
                fila += 1
            if espec and n == 1:
                c(8, fila, 'Especialidad :')
            if espec and n == 2:
                c(8, fila, espec)
            fila += 1
        return fila + 2

    fila = 7
    for numero, codigo, titulo, cantidad in SECCIONES:
        if numero == 5:
            continue
        c(2, fila, f'{numero}) {titulo}')
        fila = niveles(fila + 2, codigo, cantidad, espec=f'Detalle de {codigo}' if codigo in ('educacion', 'idioma') else None)
        if numero == 4:                       # sección 5, blandas, entre experiencia y liderazgo
            c(2, fila, '5) HABILIDADES Y COMPETENCIAS BLANDAS')
            c(5, fila + 1, 'Seleccione aquellas habilidades que apliquen.')
            c(5, fila + 3, 'Seleccione la competencia:')
            c(9, fila + 3, 'Calidad / Medio Ambiente')
            for i in range(5):
                f = fila + 4 + i
                c(4, f, 'abcde'[i] + ')')
                if i < len(competencias):
                    c(5, f, competencias[i][0] + ' ')
                    c(6, f, competencias[i][1])
                if i < len(calidad):
                    c(9, f, calidad[i][0])
                    c(10, f, calidad[i][1])
            fila += 11
            c(2, fila, '6) LIDERAZGO DE PERSONAL')
            fila += 2
            for codigo_l, titulo_l, cantidad_l in LIDERAZGO:
                c(2, fila, titulo_l)
                fila = niveles(fila + 2, codigo_l, cantidad_l)
            c(2, fila, 'Organigrama - Ubicar la posición.')
            if con_organigrama:
                c(5, fila + 2, 'Supervisor Inmediato')
                c(7, fila + 2, 'JEFE DE PRUEBA')
                c(5, fila + 5, 'Asistente (si corresponde)')
                c(10, fila + 5, 'ASISTENTE DE PRUEBA')
                c(5, fila + 7, 'Subordinados (si corresponde)')
                c(7, fila + 7, '=+E3')                       # fórmula sin calcular: se ignora
                c(8, fila + 7, 'EQUIPO DE PRUEBA')
            fila += 10
    c(12, 150, 'Puntos')
    if puntos_cache is not None:
        c(16, 150, puntos_cache)
    return ws


def libro_descripcion(nombre='PUESTO DE PRUEBA UNO', area='ÁREA DE PRUEBA', depto='DEPTO DE PRUEBA', corrido=False, marcas=None,
                      competencias=None, calidad=None, puntos_cache=None, funciones_en_a=False):
    """Libro de una descripción de puesto sintética, listo para `puestos.importar_excel.leer_descripcion`."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Descripción del Puesto'
    ws['A7'], ws['D7'] = 'Nombre de la posición:', nombre
    ws['A9'], ws['D9'], ws['F9'], ws['G9'] = 'Area:', area, 'Dpto.:', depto
    ws['A11'], ws['E11'], ws['F11'], ws['H11'], ws['I11'] = 'Código de Puesto:', 'Cat. Conv.:', 'FUERA DE CONVENIO', 'Fecha:', datetime.datetime(2026, 3, 4)
    ws['A13'], ws['D13'] = 'Descripción Realizada por:', 'XX'
    ws['A16'], ws['B18'] = '1-  Resumen general de la posición.', 'Resumen de prueba.'
    ws['A25'], ws['B27'] = '2- Objetivo del puesto.', 'Objetivo de prueba.'
    ws['A33'] = '3- Descripción de funciones y responsabilidades.'
    textos = ['1. Primera función de prueba.', '2- Segunda función de prueba.', 'Tercera función sin número.']
    for i, t in enumerate(textos):
        ws.cell(row=35 + i, column=1 if funciones_en_a else 2, value=t)
    ws['B54'], ws['E54'] = 'Supervisor directo', 'Gerencia'
    ws['B55'] = 'Esto ya no es una función.'
    val = wb.create_sheet('Valuación')
    hoja_valuacion(val, corrido, marcas, competencias, calidad, puntos_cache)
    wb.create_sheet('Factores y Puntos')
    wb.create_sheet('Diccionario Competencias')
    return wb


def libro_modelo():
    """Libro del «modelo» sintético: la hoja Valuación con los textos de los niveles, la matriz de factores y el diccionario."""
    wb = libro_descripcion()
    fyp = wb['Factores y Puntos']
    escribir_factores_y_puntos(fyp, primera=33)
    dic = wb['Diccionario Competencias']
    escribir_diccionario(dic)
    return wb


def escribir_factores_y_puntos(ws, primera=8, sin_calcular=None):
    """Tabla «Factores y Puntos»: título «Factores» dos filas arriba de `primera`, 13 factores (más el título «Liderazgo de personal»
    que no es un factor) y la fila TOTAL. `sin_calcular`: códigos cuyas celdas de puntos se dejan vacías (para probar el cálculo)."""
    sin_calcular = sin_calcular or ()
    ws.cell(row=primera - 2, column=2, value='Factores')
    ws.cell(row=primera - 2, column=3, value='Ponderación')
    fila = primera
    for codigo in ORDEN:
        if codigo == 'directa':
            ws.cell(row=fila, column=2, value='Liderazgo de Personal')
            ws.cell(row=fila, column=3, value=0.2)
            fila += 1
        cantidad = 6 if codigo == 'niveles_cargo' else 5
        ws.cell(row=fila, column=2, value=f'Factor {codigo}')
        ws.cell(row=fila, column=3, value=PONDERACIONES[codigo])
        if codigo not in sin_calcular:
            for n in range(1, cantidad + 1):
                ws.cell(row=fila, column=3 + n, value=round(puntos_nivel(codigo, n, cantidad), 6))
        fila += 1
    ws.cell(row=fila, column=2, value='TOTAL')
    ws.cell(row=fila, column=3, value=1.0)
    ws.cell(row=fila, column=10, value=PUNTOS_TOTALES)


def escribir_diccionario(ws, repetido=False):
    ws['A1'] = 'DICCIONARIO DE COMPETENCIAS'
    fila = 3
    for i, (nombre, grupo) in enumerate(COMPETENCIAS):
        if i == 0:
            ws.cell(row=fila, column=1, value='Aplican a todos los colaboradores.')
        if nombre == 'Gamma Tres':
            ws.cell(row=fila, column=1, value='Aplican a posiciones que implican liderazgo de equipos.')
        ws.cell(row=fila, column=2, value=nombre + ('  ' if i % 2 else ' '))
        ws.cell(row=fila, column=3, value=f'Definición de {nombre}.')
        fila += 1
    if repetido:
        ws.cell(row=fila, column=2, value='alfa uno')


def libro_matriz(con_puntos_en_ranking=True):
    """Libro de la «matriz» sintética: grados (3), factores y puntos, diccionario y ranking."""
    wb = openpyxl.Workbook()
    gs = wb.active
    gs.title = 'Grados Salariales'
    gs['B3'], gs['C3'] = 'Amplitud', 0.25
    gs['B4'], gs['C4'] = 'Progresión', 0.20
    gs['M6'] = datetime.datetime(2026, 5, 1)
    gs['C9'] = 'Grado'
    maximo = {1: 1200.0, 2: 1440.0, 3: 1728.0}
    puntos = {1: (0, 199), 2: (200, 349), 3: (350, 500)}
    for g in (1, 2, 3):
        f = 9 + g
        mx = maximo[g]
        mn = mx / 1.25
        p50 = (mx + mn) / 2
        valores = [g, puntos[g][0], None, puntos[g][1], None, f'Categoría {g}', f'Flujo {g}', None, mn, (p50 + mn) / 2, p50, (mx + p50) / 2, mx]
        for i, v in enumerate(valores):
            if v is not None:
                gs.cell(row=f, column=3 + i, value=v)
    oculta = wb.create_sheet('Ensayo oculto')
    oculta.sheet_state = 'hidden'
    oculta['C3'] = 'no tocar'
    escribir_factores_y_puntos(wb.create_sheet('Factores y Puntos'), primera=8)
    escribir_diccionario(wb.create_sheet('Diccionario Competencias'))
    rk = wb.create_sheet('Ranking de Puestos')
    for i, t in enumerate(['Área', 'Dpto.', 'Puesto', 'Últ. Relev.', 'Puntos', 'Grado'], 1):
        rk.cell(row=5, column=i, value=t)
    filas = [('Área de Prueba', 'Depto de Prueba', 'Puesto de Prueba Uno', 111 if con_puntos_en_ranking else None),
             ('Área de Prueba', 'Depto de Prueba', 'Puesto Con Otro Nombre', 222),
             ('Área de Prueba', 'Otro Depto', 'Puesto Pendiente Alfa', 333 if con_puntos_en_ranking else None),
             ('Área de Prueba', 'Otro Depto', 'Puesto Pendiente Beta', None),
             ('Área de Prueba', 'Otro Depto', 'Puesto Pendiente Beta', None)]       # repetido: se toma una sola vez
    for i, (a, d, p, pts) in enumerate(filas):
        r = 6 + i
        rk.cell(row=r, column=1, value=a)
        rk.cell(row=r, column=2, value=d)
        rk.cell(row=r, column=3, value=p)
        if pts is not None:
            rk.cell(row=r, column=5, value=pts)
    return wb
