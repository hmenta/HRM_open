"""Pruebas del importador masivo de novedades de asistencia (marcas)."""
import datetime

from django.test import TestCase

from . import importer
from .models import AttendanceRecord, Employee, ImportJob, LeaveType

CAB = 'Empleado / Persona;Legajo;Fecha;Novedad a Informar (Marcas);Tiempo (hh:mm)\r\n'


class NovedadesImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ana = Employee.objects.create(employee_leg='101', first_name='Ana', last_name='Pérez', email='ana@x.com',
                                          hire_date=datetime.date(2020, 1, 1))
        cls.luis = Employee.objects.create(employee_leg='102', first_name='Luis', last_name='Gómez', email='luis@x.com',
                                           hire_date=datetime.date(2020, 1, 1))
        cls.tarde = LeaveType.objects.create(code=901, name='Llegada Tarde', marks_late=True)
        cls.temprano = LeaveType.objects.create(code=902, name='Retiro antes de hora', marks_early=True)
        cls.vacas = LeaveType.objects.create(code=903, name='Vacaciones', marks_absence=True)

    def job(self, texto, opciones=None):
        headers, filas = importer.leer_csv(texto, ';', 1000)
        return ImportJob.objects.create(
            kind='novelties', filename='x.csv', content=texto, delimiter=';', headers=headers, row_count=len(filas),
            mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], headers), options=opciones or {})

    def test_reconoce_las_columnas_de_la_plantilla(self):
        h, _ = importer.leer_csv(CAB + 'a;1;01/01/2025;x;\r\n', ';', 10)
        m = importer.sugerir_mapeo(importer.TIPOS['novelties'], h)
        self.assertEqual(m, {'nombre_completo': 'Empleado / Persona', 'employee_leg': 'Legajo', 'date': 'Fecha',
                             'novelty': 'Novedad a Informar (Marcas)', 'time': 'Tiempo (hh:mm)'})
        self.assertFalse(importer.validar_mapeo('novelties', m, h))
        self.assertTrue(importer.validar_mapeo('novelties', {'employee_leg': 'Legajo'}, h))

    def test_plantilla(self):
        self.assertTrue(importer.plantilla_csv('novelties').startswith('﻿Empleado / Persona;Legajo;Fecha;Novedad'))

    def test_hora(self):
        self.assertEqual(importer.parsear_hora('9:05'), (9, 5))
        self.assertEqual(importer.parsear_hora('08:30:15'), (8, 30))
        with self.assertRaises(ValueError):
            importer.parsear_hora('9:75')
        with self.assertRaises(ValueError):
            importer.parsear_hora('tarde')

    def test_importa_y_no_duplica(self):
        texto = (CAB + 'Pérez, Ana;101;10/03/2025;Llegada Tarde;09:25\r\n'
                       'Gómez, Luis;102;10/03/2025;Retiro antes de hora;16:00\r\n'
                       'Pérez, Ana;101;11/03/2025;Vacaciones;\r\n')
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo'] * 3)
        r = AttendanceRecord.objects.get(employee=self.ana, date=datetime.date(2025, 3, 10))
        self.assertEqual((r.leave_type, r.time_in, r.late_arrival), (self.tarde, datetime.time(9, 25), True))
        r = AttendanceRecord.objects.get(employee=self.luis)
        self.assertEqual((r.time_out, r.time_in, r.early_departure), (datetime.time(16, 0), None, True))
        self.assertTrue(AttendanceRecord.objects.get(date=datetime.date(2025, 3, 11)).absence)
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertEqual(plan.conteo()['igual'], 3)
        self.assertEqual(AttendanceRecord.objects.count(), 3)

    def test_entrada_y_salida_se_juntan_en_el_dia(self):
        texto = (CAB + ';101;10/03/2025;Entrada;08:55\r\n;101;10/03/2025;Salida;18:02\r\n')
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'actualiza'])
        r = AttendanceRecord.objects.get(employee=self.ana)
        self.assertEqual((r.time_in, r.time_out, r.leave_type), (datetime.time(8, 55), datetime.time(18, 2), None))

    def test_reconoce_por_nombre_solo_si_es_unico(self):
        texto = CAB + 'Ana Pérez;;10/03/2025;Vacaciones;\r\nNadie Conocido;;10/03/2025;Vacaciones;\r\n'
        plan = importer.planear(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'error'])

    def test_errores(self):
        texto = (CAB + 'x;999;10/03/2025;Vacaciones;\r\n'
                       'x;101;31/02/2025;Vacaciones;\r\n'
                       'x;101;10/03/2025;Llegada Tarde;9:99\r\n'
                       'x;101;10/03/2025;Entrada;\r\n'
                       'x;101;10/03/2025;;\r\n')
        plan = importer.planear(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['error'] * 5)

    def test_tipo_nuevo_se_crea_o_da_error(self):
        texto = CAB + 'x;101;10/03/2025;Home Office;\r\n'
        plan = importer.planear(self.job(texto, {'crear_tipos': False}))
        self.assertEqual(plan.filas[0].estado, 'error')
        job = self.job(texto, {'crear_tipos': True})
        plan = importer.planear(job)
        self.assertEqual(plan.catalogos_nuevos, {'Tipo de novedad': ['Home Office']})
        _p, _a, creados = importer.aplicar(job)
        self.assertEqual(creados, {'Tipo de novedad': ['Home Office']})
        self.assertEqual(AttendanceRecord.objects.get().leave_type.name, 'Home Office')

    def test_dia_con_otra_novedad_pide_reemplazar(self):
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2025, 3, 10), leave_type=self.vacas, absence=True)
        texto = CAB + 'x;101;10/03/2025;Llegada Tarde;09:30\r\n'
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertEqual(AttendanceRecord.objects.get().leave_type, self.vacas)
        plan, _a, _c = importer.aplicar(self.job(texto, {'reemplazar': True}))
        self.assertEqual(plan.filas[0].estado, 'actualiza')
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.leave_type, r.late_arrival, r.absence, r.time_in), (self.tarde, True, False, datetime.time(9, 30)))
