"""Pruebas de Excel en las novedades: importar un .xlsx, plantilla .xlsx, exportación a Excel y ida y vuelta.

Cubre tres cosas:
  * Lectura de un .xlsx (`importer.leer_archivo`): cómo se pasan a texto fechas, horas y números, qué hojas se leen y
    los límites contra archivos dañados o «bombas» ZIP.
  * Las pantallas de importar (subir, plantilla, resultado) y la exportación a Excel de las novedades (`novedades_excel`).
    La «ida y vuelta» exporta y vuelve a importar el mismo archivo: no tiene que cambiar nada.
  * El «pegar desde Excel» de la carga rápida, que es JavaScript: se corre con Node contra un DOM de mentira y se
    saltea si Node no está instalado.
Todos los datos son inventados.
"""
import datetime
import io
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from . import importer
from .models import AttendanceRecord, Employee, ImportJob, LeaveType, NoveltyReason

D = datetime.date
CABECERA = ['Legajo', 'Tipo de novedad', 'Motivo', 'Desde', 'Hasta', 'Tiempo a justificar', 'Detalle del motivo', 'Comentario',
            'Empleado / Persona']


def libro_bytes(filas, formatos=None, hojas_extra=False):
    """Un libro .xlsx en memoria (bytes) con esas filas; `formatos` = {celda: formato de número}; `hojas_extra` agrega
    una segunda hoja que no se tiene que leer."""
    wb = Workbook()
    ws = wb.active
    for fila in filas:
        ws.append(fila)
    for celda, formato in (formatos or {}).items():
        ws[celda].number_format = formato
    if hojas_extra:
        wb.create_sheet('Otra').append(['no', 'se', 'lee'])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


class LectorXlsxTests(TestCase):
    """Lectura de un .xlsx a texto: valores como los vería una persona, fórmulas sin evaluar, mensajes de error y límites."""

    def test_convierte_los_valores_como_los_veria_una_persona(self):
        crudo = libro_bytes([
            [], CABECERA,
            [23.0, 'Llegada Tarde', 'Problema de Transporte', D(2026, 10, 30), None, datetime.time(0, 4), None, None, 'Pérez, Ana'],
            [59, 'Día Completo', 'Cita Médica', datetime.datetime(2026, 11, 4, 0, 0), None, datetime.timedelta(hours=8), '', ' x  ', None],
            [],
            ['7', 'Vacaciones', None, D(2026, 11, 9), D(2026, 11, 13), 0.0027777777777777779, None, 1.5, None],
        ], formatos={'F6': 'h:mm'}, hojas_extra=True)
        texto, lec = importer.leer_archivo(crudo, 100)
        self.assertEqual((lec.encoding, lec.delimiter), ('xlsx', ';'))
        self.assertEqual(lec.headers, CABECERA)
        # los números de fila son los de Excel (encabezado en la 2, fila en blanco incluida)
        self.assertEqual([n for n, _ in lec.filas], [3, 4, 6])
        self.assertEqual(lec.filas[0][1], ['23', 'Llegada Tarde', 'Problema de Transporte', '30/10/2026', '', '0:04', '', '', 'Pérez, Ana'])
        self.assertEqual(lec.filas[1][1], ['59', 'Día Completo', 'Cita Médica', '04/11/2026', '', '8:00', '', 'x'])
        self.assertEqual(lec.filas[2][1], ['7', 'Vacaciones', '', '09/11/2026', '13/11/2026', '0:04', '', '1.5'])
        self.assertNotIn('lee', texto)               # solo la primera hoja
        headers, filas = importer.leer_csv(texto, ';', 100)     # el resto del proceso relee el texto
        self.assertEqual((headers, filas), (lec.headers, lec.filas))

    def test_float_no_usa_notacion_cientifica(self):
        self.assertEqual(importer._valor_excel(0.0000001), '0.0000001')
        self.assertEqual(importer._valor_excel(23.0), '23')
        self.assertEqual(importer._valor_excel(datetime.time(8, 0)), '8:00')

    def test_formulas_dan_el_valor_guardado_y_nunca_se_evaluan(self):
        wb = Workbook()
        ws = wb.active
        ws.append(['Legajo', 'Tipo de novedad', 'Desde'])
        ws.append(['=1+1', 'Vacaciones', '01/01/2026'])
        b = io.BytesIO()
        wb.save(b)
        _t, lec = importer.leer_archivo(b.getvalue(), 100)
        self.assertEqual(lec.filas[0][1][0], '')       # sin valor calculado guardado: vacío

    def test_errores_limpios(self):
        for crudo, texto in ((b'PK\x03\x04no soy un zip', 'No pude leer el Excel'),
                             (b'\xd0\xcf\x11\xe0' + b'0' * 50, '.xls')):
            with self.assertRaises(importer.ErrorArchivo) as e:
                importer.leer_archivo(crudo, 100)
            self.assertIn(texto, str(e.exception))
        zip_comun = io.BytesIO()
        import zipfile
        with zipfile.ZipFile(zip_comun, 'w') as z:
            z.writestr('hola.txt', 'hola')
        with self.assertRaises(importer.ErrorArchivo) as e:
            importer.leer_archivo(zip_comun.getvalue(), 100)
        self.assertIn('No pude leer el Excel', str(e.exception))

    def test_limites_del_zip(self):
        crudo = libro_bytes([CABECERA, ['1', 'x', '', '01/01/2026', '', '', '', '', '']])
        with mock.patch.object(importer, 'XLSX_MAX_ENTRADAS', 2):
            with self.assertRaisesMessage(importer.ErrorArchivo, 'demasiadas partes'):
                importer.leer_archivo(crudo, 100)
        with mock.patch.object(importer, 'XLSX_MAX_BYTES', 100):
            with self.assertRaisesMessage(importer.ErrorArchivo, 'demasiado'):
                importer.leer_archivo(crudo, 100)

    def test_respeta_el_maximo_de_filas_y_de_columnas(self):
        crudo = libro_bytes([CABECERA] + [[str(i), 'x', '', '01/01/2026', '', '', '', '', ''] for i in range(1, 8)])
        with self.assertRaisesMessage(importer.ErrorArchivo, 'más de 5 filas'):
            importer.leer_archivo(crudo, 5)
        ancho = libro_bytes([[f'c{i}' for i in range(100)], [str(i) for i in range(100)]])
        _t, lec = importer.leer_archivo(ancho, 10)
        self.assertEqual(len(lec.headers), importer.XLSX_MAX_COLUMNAS)

    def test_sin_filas_de_datos(self):
        with self.assertRaises(importer.ErrorArchivo):
            importer.leer_archivo(libro_bytes([CABECERA]), 10)
        with self.assertRaises(importer.ErrorArchivo):
            importer.leer_archivo(libro_bytes([]), 10)

    def test_csv_sigue_andando(self):
        texto, lec = importer.leer_archivo('Legajo;Nombre\r\n1;Ana\r\n'.encode('utf-8'), 10)
        self.assertEqual((lec.encoding, lec.headers), ('utf-8', ['Legajo', 'Nombre']))


class Base(TestCase):
    """Dos personas, algunos tipos de novedad (uno con nombre de fórmula, para probar el escape) y motivos; el usuario
    de las pruebas es superusuario (no se prueban permisos acá, salvo en las clases del final)."""

    @classmethod
    def setUpTestData(cls):
        cls.ana = Employee.objects.create(employee_leg='23', first_name='Ana', last_name='Pérez', email='ana@x.com', hire_date=D(2020, 1, 1))
        cls.luis = Employee.objects.create(employee_leg='59', first_name='Luis', last_name='Gómez', email='luis@x.com', hire_date=D(2020, 1, 1))
        cls.tarde = LeaveType.objects.create(code=901, name='Llegada Tarde', marks_late=True)
        cls.dia = LeaveType.objects.create(code=902, name='Día Completo', marks_absence=True)
        cls.raro = LeaveType.objects.create(code=903, name='=SUMA(1;1)', active=True)
        cls.transporte = NoveltyReason.objects.create(name='Problema de Transporte')
        cls.cita = NoveltyReason.objects.create(name='Cita Médica')
        cls.otro = NoveltyReason.objects.create(name='Otro Motivo', requires_detail=True)
        cls.admin = User.objects.create_superuser('root', 'r@x.com', 'x')

    def setUp(self):
        self.c = Client()
        self.c.force_login(self.admin)


class SubidaYPlantillaTests(Base):
    """Subir un Excel por la pantalla de importar y descargar la plantilla .xlsx."""

    def test_subir_un_xlsx_y_planear(self):
        crudo = libro_bytes([CABECERA,
                             [23, 'Llegada Tarde', 'Problema de Transporte', D(2026, 10, 30), None, datetime.time(0, 4), None, None, 'Pérez, Ana'],
                             [59, 'Día Completo', 'Cita Médica', D(2026, 11, 4), None, datetime.time(8, 0), None, None, None]])
        r = self.c.post(reverse('import_upload'), {'kind': 'novelties', 'archivo': SimpleUploadedFile('novedades.xlsx', crudo)})
        job = ImportJob.objects.get()
        self.assertRedirects(r, reverse('import_columns', args=[job.pk]))
        self.assertEqual((job.encoding, job.delimiter, job.row_count), ('xlsx', ';', 2))
        self.assertEqual(job.mapping['date_to'], 'Hasta')
        job.options = {}
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo'])
        self.assertEqual(AttendanceRecord.objects.get(employee=self.ana).comments, '0:04')
        self.assertEqual(AttendanceRecord.objects.get(employee=self.luis).comments, '8:00')

    def test_cualquier_tipo_acepta_xlsx(self):
        crudo = libro_bytes([['Nº de legajo', 'Nombre', 'Apellido', 'Correo electrónico', 'Fecha de ingreso'],
                             ['500', 'Eva', 'Sosa', 'eva@x.com', D(2022, 3, 1)]])
        self.c.post(reverse('import_upload'), {'kind': 'employees', 'archivo': SimpleUploadedFile('l.xlsx', crudo)})
        job = ImportJob.objects.get()
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual([f.estado for f in plan.filas], ['nuevo'])
        self.assertEqual(Employee.objects.get(employee_leg='500').hire_date, D(2022, 3, 1))

    def test_xls_y_otros_formatos_se_rechazan_con_mensaje(self):
        for nombre, texto in (('x.xls', 'Excel viejo'), ('x.pdf', 'Excel (.xlsx) o un CSV')):
            r = self.c.post(reverse('import_upload'), {'kind': 'novelties', 'archivo': SimpleUploadedFile(nombre, b'abc')}, follow=True)
            self.assertContains(r, texto)
        self.assertEqual(ImportJob.objects.count(), 0)

    def test_xlsx_roto_da_mensaje(self):
        r = self.c.post(reverse('import_upload'), {'kind': 'novelties', 'archivo': SimpleUploadedFile('x.xlsx', b'PK\x03\x04roto')},
                        follow=True)
        self.assertContains(r, 'No pude leer el Excel')

    def test_pantalla_de_inicio_ofrece_excel(self):
        r = self.c.get(reverse('import_home'))
        self.assertContains(r, '.xlsx')
        self.assertContains(r, 'Plantilla de novedades (Excel)')
        self.assertContains(r, 'Plantilla de novedades (CSV)')

    def test_plantilla_xlsx(self):
        r = self.c.get(reverse('import_template', args=['novelties']) + '?formato=xlsx')
        self.assertEqual(r['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertIn('plantilla_novedades.xlsx', r['Content-Disposition'])
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ['Novedades', 'Instrucciones', 'Listas'])
        ws = wb['Novedades']
        self.assertEqual([c.value for c in ws[1]], CABECERA)
        self.assertTrue(ws['A1'].font.bold)
        self.assertEqual(ws.freeze_panes, 'A2')
        self.assertEqual(ws.column_dimensions['F'].number_format, '@')
        self.assertEqual(ws.column_dimensions['D'].number_format, 'DD/MM/YYYY')
        self.assertEqual(wb['Listas'].sheet_state, 'hidden')
        listas = wb['Listas']
        tipos = [c.value for c in listas['A'][1:] if c.value]
        self.assertEqual(tipos[:2], ['Entrada', 'Salida'])
        self.assertIn('Día Completo', tipos)
        self.assertEqual(listas['A' + str(tipos.index('=SUMA(1;1)') + 2)].data_type, 's')       # nunca una fórmula
        self.assertIn('Problema de Transporte', [c.value for c in listas['B'][1:]])
        formulas = {str(v.sqref)[:1]: v.formula1 for v in ws.data_validations.dataValidation}
        self.assertEqual(formulas['B'], f'Listas!$A$2:$A${len(tipos) + 1}')
        self.assertTrue(formulas['C'].startswith('Listas!$B$2:$B$'))
        # la hoja de datos no trae ejemplos: lo que no se borre no se importaría por error
        self.assertEqual(ws.max_row, 1)

    def test_plantilla_csv_sigue_igual_y_otros_tipos_ignoran_xlsx(self):
        r = self.c.get(reverse('import_template', args=['novelties']))
        self.assertIn('text/csv', r['Content-Type'])
        r = self.c.get(reverse('import_template', args=['employees']) + '?formato=xlsx')
        self.assertIn('text/csv', r['Content-Type'])

    def test_plantilla_xlsx_es_reimportable_con_filas_nuevas(self):
        r = self.c.get(reverse('import_template', args=['novelties']) + '?formato=xlsx')
        wb = load_workbook(io.BytesIO(r.content))
        wb['Novedades'].append([23, 'Llegada Tarde', 'Problema de Transporte', D(2026, 10, 30), None, '0:04'])
        b = io.BytesIO()
        wb.save(b)
        _t, lec = importer.leer_archivo(b.getvalue(), 100)
        self.assertEqual(lec.filas[0][1][:6], ['23', 'Llegada Tarde', 'Problema de Transporte', '30/10/2026', '', '0:04'])


class ExportacionTests(Base):
    """Exportación de las novedades a Excel desde la pantalla de novedades (`?formato=xlsx`)."""

    def setUp(self):
        super().setUp()
        AttendanceRecord.objects.create(employee=self.ana, date=D(2026, 10, 30), leave_type=self.tarde, late_arrival=True,
                                        reason=self.transporte, comments='0:04')
        AttendanceRecord.objects.create(employee=self.luis, date=D(2026, 11, 4), leave_type=self.dia, absence=True,
                                        reason=self.otro, reason_detail='Turno en el banco', comments='8:00 · con aviso')
        AttendanceRecord.objects.create(employee=self.ana, date=D(2026, 11, 5), time_in=datetime.time(8, 55),
                                        time_out=datetime.time(18, 2), reason=self.cita, comments='todo el día')
        AttendanceRecord.objects.create(employee=self.luis, date=D(2026, 11, 6), leave_type=self.raro, comments='=cmd|calc')
        AttendanceRecord.objects.create(employee=self.ana, date=D(2026, 11, 9), time_out=datetime.time(17, 0))
        AttendanceRecord.objects.create(employee=self.luis, date=D(2026, 11, 10))       # sin tipo ni marcas: no sale

    def exportar(self, qs=''):
        """Pide la exportación (con filtros opcionales en `qs`) y devuelve (bytes, libro de openpyxl)."""
        r = self.c.get(reverse('attendance_list') + '?formato=xlsx' + qs)
        self.assertEqual(r.status_code, 200)
        self.assertIn('spreadsheetml', r['Content-Type'])
        self.assertRegex(r['Content-Disposition'], r'novedades_\d{4}-\d{2}-\d{2}\.xlsx')
        contenido = b''.join(r.streaming_content) if r.streaming else r.content
        return contenido, load_workbook(io.BytesIO(contenido))

    def test_columnas_y_filas(self):
        _b, wb = self.exportar()
        ws = wb['Novedades']
        self.assertEqual([c.value for c in ws[1]], CABECERA)
        filas = [[c.value for c in f] for f in ws.iter_rows(min_row=2)]
        self.assertEqual(filas[0], ['23', 'Llegada Tarde', 'Problema de Transporte', datetime.datetime(2026, 10, 30), None, '0:04', None,
                                    None, 'Pérez, Ana'])
        self.assertEqual(ws['D2'].number_format, 'DD/MM/YYYY')
        self.assertEqual(filas[1], ['59', 'Día Completo', 'Otro Motivo', datetime.datetime(2026, 11, 4), None, '8:00', 'Turno en el banco',
                                    'con aviso', 'Gómez, Luis'])
        # una novedad que es solo marcas sale como Entrada y Salida (el motivo y el comentario, en la primera)
        self.assertEqual(filas[2], ['23', 'Entrada', 'Cita Médica', datetime.datetime(2026, 11, 5), None, '08:55', None, 'todo el día',
                                    'Pérez, Ana'])
        self.assertEqual(filas[3][1:3] + filas[3][5:6], ['Salida', None, '18:02'])
        self.assertEqual(len(filas), 6)              # la del 10/11 (sin nada) no sale
        self.assertEqual(filas[5][1], 'Salida')

    def test_filtros_y_formula_como_texto(self):
        _b, wb = self.exportar('&q=Pérez')
        ws = wb['Novedades']
        self.assertEqual({r[8].value for r in ws.iter_rows(min_row=2)}, {'Pérez, Ana'})
        _b, wb = self.exportar('&desde=2026-11-06&hasta=2026-11-06')
        ws = wb['Novedades']
        self.assertEqual(ws.max_row, 2)
        self.assertEqual(ws['H2'].value, '=cmd|calc')
        self.assertEqual(ws['H2'].data_type, 's')             # texto, no fórmula
        self.assertEqual(ws['B2'].value, '=SUMA(1;1)')
        self.assertEqual(ws['B2'].data_type, 's')

    def test_botones_y_csv_sin_cambios(self):
        r = self.c.get(reverse('attendance_list') + '?q=Pérez')
        self.assertContains(r, 'Exportar a Excel')
        self.assertContains(r, 'formato=xlsx')
        self.assertContains(r, 'Exportar a CSV')
        r = self.c.get(reverse('attendance_list') + '?formato=csv')
        csv = b''.join(r.streaming_content).decode('utf-8-sig')
        self.assertTrue(csv.startswith('Legajo;Apellido;Nombre;Fecha;'))

    def test_ida_y_vuelta_todo_igual(self):
        # sin la fila con fórmula (su tipo se llama como una fórmula) para ver cada caso normal; después se prueba con todo
        AttendanceRecord.objects.filter(leave_type=self.raro).delete()
        crudo, _wb = self.exportar()
        job_texto, lec = importer.leer_archivo(crudo, 1000)
        job = ImportJob.objects.create(kind='novelties', filename='n.xlsx', encoding='xlsx', delimiter=';', content=job_texto,
                                       headers=lec.headers, row_count=len(lec.filas),
                                       mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], lec.headers), options={})
        self.assertEqual(set(job.mapping), {c.clave for c in importer.COLUMNAS_NOVEDADES})
        antes = list(AttendanceRecord.objects.order_by('pk').values())
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual({f.estado for f in plan.filas}, {'igual'}, [(f.nro, f.estado, f.errores) for f in plan.filas])
        self.assertEqual(len(plan.filas), 5)
        self.assertEqual(list(AttendanceRecord.objects.order_by('pk').values()), antes)

    def test_ida_y_vuelta_en_otra_base_recrea_las_novedades(self):
        AttendanceRecord.objects.filter(leave_type=self.raro).delete()
        crudo, _wb = self.exportar()
        guardadas = list(AttendanceRecord.objects.order_by('date', 'pk').values_list(
            'employee_id', 'date', 'leave_type_id', 'reason_id', 'reason_detail', 'time_in', 'time_out', 'comments'))
        AttendanceRecord.objects.all().delete()
        texto, lec = importer.leer_archivo(crudo, 1000)
        job = ImportJob.objects.create(kind='novelties', filename='n.xlsx', encoding='xlsx', delimiter=';', content=texto,
                                       headers=lec.headers, row_count=len(lec.filas),
                                       mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], lec.headers), options={})
        plan, _a, _c = importer.aplicar(job)
        self.assertNotIn('error', {f.estado for f in plan.filas}, [(f.errores) for f in plan.filas])
        nuevas = list(AttendanceRecord.objects.order_by('date', 'pk').values_list(
            'employee_id', 'date', 'leave_type_id', 'reason_id', 'reason_detail', 'time_in', 'time_out', 'comments'))
        self.assertEqual(nuevas, [g for g in guardadas if g[2] or g[5] or g[6]])

    def test_exportar_requiere_ingresar(self):
        r = Client().get(reverse('attendance_list') + '?formato=xlsx')
        self.assertEqual(r.status_code, 302)


def libro_con_hojas(hojas, graficos=False):
    """hojas: [(nombre, filas, estado)]; con graficos=True se agrega al principio una hoja de gráfico."""
    wb = Workbook()
    wb.remove(wb.active)
    for nombre, filas, estado in hojas:
        ws = wb.create_sheet(nombre)
        for fila in filas:
            ws.append(fila)
        ws.sheet_state = estado
    if graficos:
        from openpyxl.chart import BarChart, Reference
        cs = wb.create_chartsheet('Grafico', 0)
        grafico = BarChart()
        grafico.add_data(Reference(wb[hojas[-1][0]], min_col=1, min_row=1, max_row=1))
        cs.add_chart(grafico)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


class LecturaDeHojasTests(Base):
    """Qué hoja se lee de un libro con varias (ocultas, vacías, de gráfico), filas muy abajo y títulos sueltos arriba.
    Los prefijos b3 a b8 son los códigos de los hallazgos de la auditoría."""

    FILA = ['23', 'Llegada Tarde', '', '30/10/2026', '', '0:04', '', '', '']

    def test_b3_lee_la_primera_hoja_visible_con_datos(self):
        crudo = libro_con_hojas([('Oculta', [CABECERA, self.FILA], 'hidden'), ('Vacía', [], 'visible'),
                                 ('Datos', [CABECERA, self.FILA, self.FILA], 'visible'), ('Más', [CABECERA], 'visible')], graficos=True)
        _t, lec = importer.leer_archivo(crudo, 100)
        self.assertEqual((lec.hoja, lec.hojas, len(lec.filas)), ('Datos', 4, 2))
        r = self.c.post(reverse('import_upload'), {'kind': 'novelties', 'archivo': SimpleUploadedFile('n.xlsx', crudo)}, follow=True)
        self.assertContains(r, 'Se leyó la hoja «Datos»')
        # un libro de una sola hoja no avisa
        r = self.c.post(reverse('import_upload'), {'kind': 'novelties', 'archivo': SimpleUploadedFile(
            'n.xlsx', libro_bytes([CABECERA, self.FILA]))}, follow=True)
        self.assertNotContains(r, 'Se leyó la hoja')

    def test_b3_sin_hojas_visibles_da_mensaje(self):
        with self.assertRaisesMessage(importer.ErrorArchivo, 'no tiene hojas con datos'):
            importer.leer_archivo(libro_con_hojas([('Oculta', [CABECERA, self.FILA], 'hidden')], graficos=True), 100)

    def test_b4_no_se_muestra_el_texto_interno_del_error(self):
        crudo = libro_bytes([CABECERA, self.FILA])
        with mock.patch('openpyxl.load_workbook', side_effect=RuntimeError('detalle-interno-secreto')):
            with self.assertLogs('employees.importer', 'WARNING') as logs:
                with self.assertRaises(importer.ErrorArchivo) as e:
                    importer.leer_archivo(crudo, 100)
        self.assertNotIn('detalle-interno-secreto', str(e.exception))
        self.assertIn('dañado o tiene un formato que no reconozco', str(e.exception))
        self.assertIn('como .xlsx o como CSV', str(e.exception))
        self.assertIn('detalle-interno-secreto', ''.join(logs.output))

    def test_b5_una_celda_suelta_muy_abajo_no_cuenta_como_filas(self):
        wb = Workbook()
        ws = wb.active
        for fila in ([CABECERA] + [self.FILA] * 3):
            ws.append(fila)
        ws['Z1048576'] = 'x'
        b = io.BytesIO()
        wb.save(b)
        _t, lec = importer.leer_archivo(b.getvalue(), 20)
        self.assertEqual(len(lec.filas), 3)

    def test_b5_mensaje_de_contenido_muy_abajo_solo_si_se_pasa_del_limite(self):
        wb = Workbook()
        ws = wb.active
        ws.append(CABECERA)
        for i in range(1, 9):
            ws.cell(row=1 + i * 10, column=1, value=str(i))
        b = io.BytesIO()
        wb.save(b)
        with self.assertRaisesMessage(importer.ErrorArchivo, 'Hay celdas con contenido muy abajo en la hoja: borrá las filas vacías de más.'):
            importer.leer_archivo(b.getvalue(), 5)
        with self.assertRaises(importer.ErrorArchivo) as e:           # filas seguidas de más: sin la pista
            importer.leer_archivo(libro_bytes([CABECERA] + [self.FILA] * 8), 5)
        self.assertNotIn('muy abajo', str(e.exception))

    def test_b6_un_titulo_suelto_arriba_se_saltea_y_la_fila_es_la_de_excel(self):
        crudo = libro_bytes([['Planilla de novedades'], [], CABECERA, self.FILA])
        _t, lec = importer.leer_archivo(crudo, 100)
        self.assertEqual(lec.headers, CABECERA)
        self.assertEqual([n for n, _c in lec.filas], [4])

    def test_b8_limites_y_dependencia(self):
        import pathlib
        self.assertEqual(importer.XLSX_MAX_BYTES, 40 * 1024 * 1024)
        requisitos = (pathlib.Path(__file__).resolve().parent.parent / 'requirements.txt').read_text()
        self.assertIn('defusedxml>=0.7,<1', requisitos)
        import defusedxml
        self.assertTrue(defusedxml)


class ResultadoConPeriodosTests(Base):
    """Los textos de la revisión y del resultado cuentan «filas del archivo» y «novedades» por separado cuando hay períodos."""

    def test_b10_los_rotulos_cuentan_filas_del_archivo_y_novedades(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2026, 11, 10), leave_type=self.tarde)
        AttendanceRecord.objects.create(employee=self.ana, date=D(2026, 11, 11), leave_type=self.tarde)
        crudo = libro_bytes([CABECERA, ['23', 'Vacaciones', '', '09/11/2026', '11/11/2026', '', '', '', ''],
                             ['59', 'Vacaciones', '', '09/11/2026', '', '', '', '', '']])
        self.c.post(reverse('import_upload'), {'kind': 'novelties', 'archivo': SimpleUploadedFile('n.xlsx', crudo)})
        job = ImportJob.objects.get()
        job.options = {}
        job.save()
        r = self.c.get(reverse('import_review', args=[job.pk]))
        self.assertContains(r, 'Hay <b>1</b> fila del archivo con errores (2 novedades, contando cada día de un período)', html=False)
        self.assertContains(r, 'Importar 2 novedades')
        r = self.c.post(reverse('import_apply', args=[job.pk]), follow=True)
        self.assertContains(r, '1 fila del archivo (2 novedades, contando cada día de un período)')
        # sin períodos todo sigue diciendo «filas»
        self.c.post(reverse('import_upload'), {'kind': 'novelties', 'archivo': SimpleUploadedFile(
            'n.xlsx', libro_bytes([CABECERA, ['999', 'Vacaciones', '', '09/11/2026', '', '', '', '', '']]))})
        job = ImportJob.objects.exclude(status='applied').get()
        r = self.c.get(reverse('import_review', args=[job.pk]))
        self.assertContains(r, 'Hay <b>1</b> fila con errores.')


class ExportacionMejoradaTests(Base):
    """La exportación separa el «tiempo a justificar» del comentario, para que al reimportarla quede igual."""

    def test_separar_tiempo_es_la_inversa_del_importador(self):
        from .novedades_excel import separar_tiempo
        self.assertEqual(separar_tiempo('0:04'), ('0:04', ''))
        self.assertEqual(separar_tiempo('8:00 · con aviso'), ('8:00', 'con aviso'))
        for no in ('08:00', '00:04 · x', 'con aviso', '46 min', '8:00 · ', '8:00 ·  x', '0:04 · x\ny', '8:00 · x ', '123:00', ''):
            self.assertEqual(separar_tiempo(no), ('', no), no)

    def test_el_tiempo_sale_en_su_columna_y_la_ida_y_vuelta_da_igual(self):
        for dia, texto in enumerate(['0:04', '8:00 · con aviso', '08:00', '8:00 · con  espacios', '1:30 · a · b', 'sin tiempo'], 1):
            AttendanceRecord.objects.create(employee=self.ana, date=D(2026, 10, dia), leave_type=self.tarde, comments=texto)
        r = self.c.get(reverse('attendance_list') + '?formato=xlsx')
        crudo = b''.join(r.streaming_content) if r.streaming else r.content
        ws = load_workbook(io.BytesIO(crudo))['Novedades']
        filas = [[c.value for c in f] for f in ws.iter_rows(min_row=2)]
        self.assertEqual([(f[5], f[7]) for f in filas],
                         [('0:04', None), ('8:00', 'con aviso'), (None, '08:00'), ('8:00', 'con  espacios'), ('1:30', 'a · b'),
                          (None, 'sin tiempo')])
        texto, lec = importer.leer_archivo(crudo, 1000)
        job = ImportJob.objects.create(kind='novelties', filename='n.xlsx', encoding='xlsx', delimiter=';', content=texto,
                                       headers=lec.headers, row_count=len(lec.filas),
                                       mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], lec.headers), options={})
        antes = list(AttendanceRecord.objects.order_by('pk').values_list('comments', flat=True))
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual({f.estado for f in plan.filas}, {'igual'}, [(f.nro, f.errores) for f in plan.filas])
        self.assertEqual(list(AttendanceRecord.objects.order_by('pk').values_list('comments', flat=True)), antes)
        # y en otra base se recrea el mismo texto del comentario
        AttendanceRecord.objects.all().delete()
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual(sorted(AttendanceRecord.objects.values_list('comments', flat=True)), sorted(
            ['0:04', '8:00 · con aviso', '08:00', '8:00 · con  espacios', '1:30 · a · b', 'sin tiempo']))

    def test_plantilla_legajo_como_texto_e_instrucciones(self):
        from .novedades_excel import plantilla_xlsx
        wb = load_workbook(io.BytesIO(plantilla_xlsx()))
        self.assertEqual(wb['Novedades'].column_dimensions['A'].number_format, '@')
        textos = [c.value for fila in wb['Instrucciones'].iter_rows() for c in fila if c.value]
        self.assertIn('Dejar vacía una celda no borra lo que ya está cargado.', textos)


@unittest.skipUnless(shutil.which('node'), 'hace falta Node.js para probar carga.js')
class PegarDesdeExcelJsTests(Base):
    """«Pegar desde Excel» de la carga rápida (static/rrhh/js/carga.js), con un DOM de mentira (employees/tests_js/carga_pegar.js)."""

    def pegar(self, lineas):
        """Pasa las líneas (listas de celdas) por el «pegar» de carga.js con Node y devuelve lo que armó, como dict."""
        base = pathlib.Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            archivo = pathlib.Path(tmp) / 'pegado.txt'
            archivo.write_text('\n'.join('\t'.join(c) for c in lineas), encoding='utf-8')
            salida = subprocess.run(['node', str(base / 'tests_js' / 'carga_pegar.js'),
                                     str(base.parent / 'static' / 'rrhh' / 'js' / 'carga.js'), str(archivo)],
                                    capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(salida.returncode, 0, salida.stderr)
        return json.loads(salida.stdout)

    def test_sin_titulos_vale_el_orden_de_la_plantilla(self):
        r = self.pegar([['23', 'Llegada Tarde', 'Cita Médica', '30/10/2026', '', '00:04', '', 'olvidó fichar', 'Pérez, Ana'],
                        ['59', 'Día Completo', 'Otro Motivo', '04/11/2026', '06/11/2026', '8:00', 'Turno en el banco', '', '']])
        self.assertEqual(r['aviso'], '2 filas armadas.')
        self.assertEqual(r['filas'][0], {'persona': '23', 'tipo': '1', 'motivo': '7', 'desde': '2026-10-30', 'hasta': '',
                                         'comentario': '0:04 · olvidó fichar'})
        self.assertEqual((r['filas'][1]['hasta'], r['filas'][1]['comentario']), ('2026-11-06', '8:00'))

    def test_la_planilla_de_6_columnas_y_el_orden_viejo_siguen_andando(self):
        r = self.pegar([['23', 'Llegada Tarde', '', '30/10/2026', '', '0:04']])
        self.assertEqual((r['filas'][0]['desde'], r['filas'][0]['comentario']), ('2026-10-30', '0:04'))
        r = self.pegar([['23', 'Llegada Tarde', '30/10/2026', '', 'tarde']])        # orden viejo: la 3ª columna es una fecha
        self.assertEqual((r['filas'][0]['desde'], r['filas'][0]['comentario']), ('2026-10-30', 'tarde'))

    def test_titulos_con_variantes_de_legajo(self):
        for titulo in ('Nº Legajo', 'N° de legajo', 'No. Legajo', 'Nº', 'Legajo'):
            r = self.pegar([[titulo, 'Tipo de novedad', 'Desde'], ['23', 'Llegada Tarde', '30/10/2026']])
            self.assertEqual(r['aviso'], '1 fila armada.', titulo)
            self.assertEqual(r['filas'][0]['persona'], '23', titulo)

    def test_una_fila_de_datos_con_un_tipo_tipo_no_se_toma_por_titulos(self):
        r = self.pegar([['23', 'Tipo Raro', '', '30/10/2026']])
        self.assertEqual(r['aviso'], '1 fila armada. En 1 no reconocí el tipo, el motivo o una fecha: revisalas antes de guardar.')
        self.assertEqual(r['filas'][0]['persona'], '23')

    def test_fechas_que_no_existen_son_dudosas(self):
        r = self.pegar([['23', 'Llegada Tarde', '', '31/02/2026'], ['23', 'Llegada Tarde', '', '28/02/2026']])
        self.assertIn('En 1 no reconocí', r['aviso'])
        self.assertEqual((r['filas'][0]['desde'], r['filas'][1]['desde']), ('', '2026-02-28'))

    def test_avisa_si_se_pegaron_mas_de_300_lineas(self):
        r = self.pegar([['23', 'Llegada Tarde', '', '30/10/2026']] * 305)
        self.assertEqual(len(r['filas']), 300)
        self.assertIn('Se armaron las primeras 300 filas', r['aviso'])

    def test_la_ayuda_lista_el_orden_de_la_plantilla(self):
        r = self.c.get(reverse('attendance_load'))
        self.assertContains(r, 'Legajo, Tipo, Motivo, Desde, Hasta, Tiempo a justificar, Detalle del motivo, Comentario')


class AccesoDesdeNovedadesTests(TestCase):
    """Desde Novedades se llega a importar y a la plantilla (solo quien puede importar)."""

    def test_botones_segun_permiso(self):
        from django.contrib.auth.models import Permission, User
        from django.urls import reverse
        flor = User.objects.create_user('flor2', password='x')
        self.client.force_login(flor)
        r = self.client.get(reverse('attendance_list'))
        self.assertNotContains(r, 'Importar desde Excel')
        flor.user_permissions.add(Permission.objects.get(codename='add_employee'))
        flor = User.objects.get(pk=flor.pk)
        self.client.force_login(flor)
        r = self.client.get(reverse('attendance_list'))
        self.assertContains(r, 'Importar desde Excel')
        self.assertContains(r, 'Plantilla para importar')
        r = self.client.get(reverse('import_home') + '?tipo=novelties')
        self.assertContains(r, 'value="novelties" checked')
        self.assertNotContains(r, 'value="employees" checked')
        r = self.client.get(reverse('import_home') + '?tipo=<x>')
        self.assertContains(r, 'value="employees" checked')
        self.assertContains(self.client.get(reverse('attendance_load')), 'Importar desde Excel')


class ResultadoVuelveANovedadesTests(TestCase):
    """Al terminar una importación el botón de «volver» lleva a la lista del tipo que se importó."""

    def test_despues_de_importar_novedades_el_boton_va_a_novedades(self):
        from django.contrib.auth.models import User
        from django.urls import reverse
        from django.utils import timezone
        from .models import ImportJob
        root = User.objects.create_superuser('root2', 'r@x.com', 'x')
        self.client.force_login(root)
        for kind, url in (('novelties', 'attendance_list'), ('absences', 'attendance_list'), ('employees', 'employee_list')):
            job = ImportJob.objects.create(kind=kind, filename='x.xlsx', status='applied', applied_at=timezone.now(),
                                           summary={'conteo': {}, 'filas_error': [], 'errores_total': 0}, created_by=root)
            r = self.client.get(reverse('import_result', args=[job.pk]))
            self.assertContains(r, f'href="{reverse(url)}"')
