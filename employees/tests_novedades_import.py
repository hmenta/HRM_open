"""Pruebas del importador masivo de novedades de asistencia (marcas), tipo `novelties` de `importer.py`.

Se prueba el recorrido completo sobre un `ImportJob` armado en memoria: reconocer columnas, revisar (`importer.planear`,
que no guarda nada) y aplicar (`importer.aplicar`). Los puntos delicados son qué pasa cuando el día ya tiene una novedad
(no se pisa sin la opción «Reemplazar»), los períodos con «Hasta» (una novedad por día hábil), las marcas de entrada y
salida, y que reimportar el mismo archivo no duplique nada. Todos los datos son inventados.
"""
import datetime

from django.test import TestCase

from . import importer
from .models import AttendanceRecord, Employee, ImportJob, LeaveType

# Encabezados de ejemplo: el viejo (que se sigue entendiendo) y el de la planilla actual de RRHH.
CAB = 'Empleado / Persona;Legajo;Fecha;Novedad a Informar (Marcas);Tiempo (hh:mm)\r\n'        # encabezados viejos (se siguen entendiendo)
CAB_NUEVA = 'Legajo;Tipo de novedad;Motivo;Desde;Hasta;Tiempo a justificar;Detalle del motivo;Comentario;Empleado / Persona\r\n'


class Base(TestCase):
    """Dos personas (Ana, legajo 101, y Luis, 102) y tres tipos de novedad (llegada tarde, retiro antes de hora y vacaciones)."""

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
        """Un `ImportJob` de novedades a partir del texto CSV, con las columnas asignadas como lo haría el sistema solo."""
        headers, filas = importer.leer_csv(texto, ';', 1000)
        return ImportJob.objects.create(
            kind='novelties', filename='x.csv', content=texto, delimiter=';', headers=headers, row_count=len(filas),
            mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], headers), options=opciones or {})



class NovedadesImportTests(Base):
    """Importación con el formato viejo de columnas: lectura, errores comunes, tipos nuevos y conflictos con lo ya cargado."""

    def test_reconoce_las_columnas_de_la_plantilla(self):
        h, _ = importer.leer_csv(CAB + 'a;1;01/01/2025;x;\r\n', ';', 10)
        m = importer.sugerir_mapeo(importer.TIPOS['novelties'], h)
        self.assertEqual(m, {'nombre_completo': 'Empleado / Persona', 'employee_leg': 'Legajo', 'date': 'Fecha',
                             'novelty': 'Novedad a Informar (Marcas)', 'time': 'Tiempo (hh:mm)'})
        self.assertFalse(importer.validar_mapeo('novelties', m, h))
        self.assertTrue(importer.validar_mapeo('novelties', {'employee_leg': 'Legajo'}, h))

    def test_plantilla(self):
        self.assertTrue(importer.plantilla_csv('novelties').startswith('\ufeffLegajo;Tipo de novedad;Motivo;Desde;Hasta;Tiempo a justificar;'))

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
        # el tiempo a justificar es solo un texto del comentario: no toca la entrada, la salida ni las horas
        self.assertEqual((r.leave_type, r.time_in, r.late_arrival, r.comments), (self.tarde, None, True, '9:25'))
        r = AttendanceRecord.objects.get(employee=self.luis)
        self.assertEqual((r.time_out, r.time_in, r.hours, r.early_departure, r.comments), (None, None, '', True, '16:00'))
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
                       'x;101;10/03/2025;Llegada Tarde;9:99\r\n'          # texto libre: va al comentario, no es un error
                       'x;101;10/03/2025;Entrada;\r\n'
                       'x;101;10/03/2025;;\r\n')
        plan = importer.planear(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['error', 'error', 'nuevo', 'error', 'error'])

    def test_marcas_con_hora_invalida(self):
        for hora in ('9:99', '24:00', 'tarde', ''):
            plan = importer.planear(self.job(CAB + f'x;101;10/03/2025;Salida;{hora}\r\n'))
            self.assertEqual(plan.filas[0].estado, 'error', hora)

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
        self.assertEqual((r.leave_type, r.late_arrival, r.absence, r.time_in, r.comments), (self.tarde, True, False, None, '9:30'))


class NovedadesNuevoFormatoTests(Base):
    """La planilla de RRHH: Legajo, Tipo, Motivo, Desde, Hasta, Tiempo a justificar..."""

    def test_reconoce_las_columnas_nuevas_y_en_ese_orden(self):
        h, _ = importer.leer_csv(CAB_NUEVA + '1;x;;01/01/2025;;;;;\r\n', ';', 10)
        m = importer.sugerir_mapeo(importer.TIPOS['novelties'], h)
        self.assertEqual(m, {'employee_leg': 'Legajo', 'novelty': 'Tipo de novedad', 'reason': 'Motivo', 'date': 'Desde',
                             'date_to': 'Hasta', 'time': 'Tiempo a justificar', 'reason_detail': 'Detalle del motivo',
                             'observations': 'Comentario', 'nombre_completo': 'Empleado / Persona'})
        self.assertFalse(importer.validar_mapeo('novelties', m, h))
        self.assertEqual([c.etiqueta for c in importer.COLUMNAS_NOVEDADES], h)

    def test_reconoce_los_encabezados_viejos(self):
        viejo = 'Empleado / Persona;Legajo;Fecha;Novedad a Informar (Marcas);Motivo;Detalle del motivo;Tiempo (hh:mm)\r\n'
        h, _ = importer.leer_csv(viejo + 'a;1;01/01/2025;x;y;z;0:04\r\n', ';', 10)
        m = importer.sugerir_mapeo(importer.TIPOS['novelties'], h)
        self.assertEqual(m, {'nombre_completo': 'Empleado / Persona', 'employee_leg': 'Legajo', 'date': 'Fecha',
                             'novelty': 'Novedad a Informar (Marcas)', 'reason': 'Motivo', 'reason_detail': 'Detalle del motivo',
                             'time': 'Tiempo (hh:mm)'})
        self.assertFalse(importer.validar_mapeo('novelties', m, h))

    def test_tiempo_es_comentario_en_todos_los_tipos(self):
        Employee.objects.create(employee_leg='59', first_name='Eva', last_name='Sosa', email='eva@x.com', hire_date=datetime.date(2020, 1, 1))
        texto = (CAB_NUEVA + '101;Llegada Tarde;;30/10/2026;;00:04;;;\r\n'
                             '102;Retiro antes de hora;;30/10/2026;;1:30;;Salió al banco;\r\n'
                             '59;Vacaciones;;04/11/2026;;8:00;;;\r\n'
                             '101;Vacaciones;;04/11/2026;;46 min;;;\r\n')
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo'] * 4)
        r = AttendanceRecord.objects.get(employee=self.ana, date=datetime.date(2026, 10, 30))
        self.assertEqual((r.comments, r.time_in, r.time_out, r.hours), ('0:04', None, None, ''))
        r = AttendanceRecord.objects.get(employee=self.luis)
        self.assertEqual((r.comments, r.time_out), ('1:30 · Salió al banco', None))
        r = AttendanceRecord.objects.get(employee__employee_leg='59')
        self.assertEqual((r.comments, r.hours), ('8:00', ''))
        self.assertEqual(AttendanceRecord.objects.get(employee=self.ana, date=datetime.date(2026, 11, 4)).comments, '46 min')
        plan, _a, _c = importer.aplicar(self.job(texto))          # volver a subir el mismo archivo: todo igual
        self.assertEqual([f.estado for f in plan.filas], ['igual'] * 4)

    def test_comentario_largo_se_corta(self):
        plan = importer.planear(self.job(CAB_NUEVA + '101;Vacaciones;;04/11/2026;;8:00;;' + 'x' * 300 + ';\r\n'))
        self.assertEqual(len(plan.filas[0].datos['comments']), 200)

    def test_marcas_siguen_usando_el_tiempo_como_hora(self):
        texto = CAB_NUEVA + '101;Entrada;;30/10/2026;;08:55;;;\r\n101;Salida;;30/10/2026;;18:02;;;\r\n'
        importer.aplicar(self.job(texto))
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.time_in, r.time_out, r.comments), (datetime.time(8, 55), datetime.time(18, 2), ''))

    def test_periodo_se_abre_en_un_dia_habil_por_fila(self):
        from . import certificados
        desde, hasta = datetime.date(2026, 11, 9), datetime.date(2026, 11, 17)
        dias = certificados.dias_del_periodo(desde, hasta)
        self.assertGreaterEqual(len(dias), 5)
        job = self.job(CAB_NUEVA + '101;Vacaciones;;09/11/2026;17/11/2026;;;;\r\n102;Vacaciones;;09/11/2026;;;;;\r\n')
        plan, _a, _c = importer.aplicar(job)
        periodo = [f for f in plan.filas if f.nro == 2]
        self.assertEqual([f.datos['date'] for f in periodo], dias)
        self.assertTrue(all(f.estado == 'nuevo' for f in plan.filas))
        self.assertIn(f'Período de {len(dias)} días hábiles', periodo[0].avisos[0])
        self.assertEqual(AttendanceRecord.objects.filter(employee=self.ana).count(), len(dias))
        self.assertEqual(plan.conteo()['total'], len(dias) + 1)
        plan, _a, _c = importer.aplicar(self.job(CAB_NUEVA + '101;Vacaciones;;09/11/2026;17/11/2026;;;;\r\n'))
        self.assertEqual({f.estado for f in plan.filas}, {'igual'})

    def test_periodo_conflicto_en_un_dia_y_errores_una_vez_por_fila(self):
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2026, 11, 10), leave_type=self.tarde, late_arrival=True)
        job = self.job(CAB_NUEVA + '101;Vacaciones;;09/11/2026;11/11/2026;;;;\r\n')
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'error', 'nuevo'])
        self.assertIn('10/11/2026', plan.filas[1].errores[0])
        errores = importer.filas_con_error(plan)
        self.assertEqual([e['nro'] for e in errores], [2])
        self.assertIn('10/11/2026', errores[0]['mensajes'][0])
        self.assertEqual(importer.errores_csv(job.headers, errores).count('\r\n'), 2)       # encabezado + la fila, una sola vez

    def test_periodo_estado_del_archivo_se_junta_con_otras_filas(self):
        job = self.job(CAB_NUEVA + '101;Vacaciones;;09/11/2026;10/11/2026;;;;\r\n101;Llegada Tarde;;10/11/2026;;;;;\r\n')
        plan = importer.planear(job)
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo', 'error'])

    def test_periodo_errores(self):
        casos = [('Vacaciones', '10/11/2026', '09/11/2026', 'anterior'),
                 ('Vacaciones', '09/11/2026', '09/11/2028', 'demasiado largo'),
                 ('Vacaciones', '09/11/2026', 'xx', 'no es una fecha'),
                 ('Entrada', '09/11/2026', '10/11/2026', 'de a un día')]
        for tipo, desde, hasta, texto in casos:
            plan = importer.planear(self.job(CAB_NUEVA + f'101;{tipo};;{desde};{hasta};08:00;;;\r\n'))
            self.assertEqual(plan.filas[0].estado, 'error', hasta)
            self.assertIn(texto, ' '.join(plan.filas[0].errores), hasta)
        # un período que cae solo en fin de semana se toma completo; «Hasta» igual a «Desde» es un solo día
        plan = importer.planear(self.job(CAB_NUEVA + '101;Vacaciones;;07/11/2026;08/11/2026;;;;\r\n'))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo'])
        plan = importer.planear(self.job(CAB_NUEVA + '101;Vacaciones;;07/11/2026;07/11/2026;;;;\r\n'))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo'])

    def test_periodo_solo_feriados_es_error(self):
        from .models import Holiday
        Holiday.objects.create(date=datetime.date(2026, 11, 9), name='Puente', active=True)
        plan = importer.planear(self.job(CAB_NUEVA + '101;Vacaciones;;09/11/2026;10/11/2026;;;;\r\n'))
        self.assertEqual(plan.filas[0].estado, 'nuevo')            # el 10 es hábil
        Holiday.objects.create(date=datetime.date(2026, 11, 10), name='Puente 2', active=True)
        plan = importer.planear(self.job(CAB_NUEVA + '101;Vacaciones;;09/11/2026;10/11/2026;;;;\r\n'))
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertIn('feriados o fin de semana', plan.filas[0].errores[0])

    def test_ejemplo_de_rrhh(self):
        """Las filas tal como las tiene RRHH en su planilla (legajo sin ceros, 0:04, 8:00)."""
        Employee.objects.create(employee_leg='23', first_name='Zoe', last_name='Rey', email='z@x.com', hire_date=datetime.date(2020, 1, 1))
        Employee.objects.create(employee_leg='59', first_name='Teo', last_name='Paz', email='t@x.com', hire_date=datetime.date(2020, 1, 1))
        texto = (CAB_NUEVA + '23;Llegada Tarde;;30/10/2026;;0:04;;;\r\n59;Vacaciones;;4/11/2026;;8:00;;;\r\n')
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo'])
        self.assertEqual(AttendanceRecord.objects.get(employee__employee_leg='23').comments, '0:04')


class ComentarioDistintoTests(Base):
    """Corregir el tiempo en el Excel exportado y volver a importarlo: no se pisa sin «Reemplazar», y se avisa."""

    def test_comentario_distinto_pide_reemplazar(self):
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2026, 10, 30), leave_type=self.tarde,
                                        late_arrival=True, comments='0:05')
        fila = '101;Llegada Tarde;;30/10/2026;;0:04;;;\r\n'
        plan = importer.planear(self.job(CAB_NUEVA + fila))
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertIn('otro comentario («0:05»)', plan.filas[0].errores[0])
        plan, _a, _c = importer.aplicar(self.job(CAB_NUEVA + fila, {'reemplazar': True}))
        self.assertEqual(plan.filas[0].estado, 'actualiza')
        self.assertEqual(AttendanceRecord.objects.get().comments, '0:04')
        self.assertEqual(importer.planear(self.job(CAB_NUEVA + fila)).filas[0].estado, 'igual')



class AuditoriaTests(Base):
    """Correcciones de la auditoría: espacios, filas sin cambios, marcas con comentario, consultas, topes y mensajes.
    Los prefijos de los tests (m1, m2, m3, m5, b2) son los códigos de los hallazgos de esa auditoría."""

    def setUp(self):
        from .models import NoveltyReason
        self.otro = NoveltyReason.objects.create(name='Otro Motivo', requires_detail=True)
        self.cita = NoveltyReason.objects.create(name='Cita Médica')

    def estados(self, texto, opciones=None):
        """Los estados que da la revisión para cada fila del texto (sin guardar nada)."""
        return [f.estado for f in importer.planear(self.job(texto, opciones)).filas]

    # --- M1
    def test_m1_espacios_y_saltos_de_linea_no_rompen_la_ida_y_vuelta(self):
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2026, 10, 30), leave_type=self.tarde, late_arrival=True,
                                        reason=self.otro, reason_detail='  Turno   en\nel banco ', comments=' 0:05 ·  hola\nmundo ')
        fila = '101;Llegada Tarde;Otro Motivo;30/10/2026;;0:05;Turno en el banco;hola mundo;\r\n'
        plan = importer.planear(self.job(CAB_NUEVA + fila))
        self.assertEqual([f.estado for f in plan.filas], ['igual'], plan.filas[0].errores)
        plan, _a, _c = importer.aplicar(self.job(CAB_NUEVA + fila))
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.comments, r.reason_detail), (' 0:05 ·  hola\nmundo ', '  Turno   en\nel banco '))      # se conserva lo guardado
        # un texto realmente distinto sigue pidiendo «Reemplazar»
        self.assertEqual(self.estados(CAB_NUEVA + fila.replace('hola mundo', 'chau mundo')), ['error'])
        self.assertEqual(self.estados(CAB_NUEVA + fila.replace('en el banco', 'en la casa')), ['error'])

    # --- M2
    def test_m2_motivo_sin_detalle_o_detalle_sin_motivo_en_un_dia_igual_es_aviso(self):
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2026, 10, 30), leave_type=self.tarde, late_arrival=True,
                                        reason=self.otro)
        AttendanceRecord.objects.create(employee=self.luis, date=datetime.date(2026, 10, 30), leave_type=self.tarde, late_arrival=True)
        texto = (CAB_NUEVA + '101;Llegada Tarde;Otro Motivo;30/10/2026;;;;;\r\n'
                             '102;Llegada Tarde;;30/10/2026;;;algo suelto;;\r\n')
        plan = importer.planear(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['igual', 'igual'])
        self.assertIn('necesita el detalle', ' '.join(plan.filas[0].avisos))
        self.assertIn('falta el motivo', ' '.join(plan.filas[1].avisos))
        # si la fila crearía o cambiaría algo, siguen siendo errores
        texto = (CAB_NUEVA + '101;Llegada Tarde;Otro Motivo;31/10/2026;;;;;\r\n'
                             '102;Llegada Tarde;;31/10/2026;;;algo suelto;;\r\n'
                             '101;Llegada Tarde;Otro Motivo;30/10/2026;;;;un comentario;\r\n')
        plan = importer.planear(self.job(texto, {'reemplazar': True}))
        self.assertEqual([f.estado for f in plan.filas], ['error', 'error', 'error'])

    def test_m2_periodo_cada_dia_se_juzga_solo(self):
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2026, 11, 10), leave_type=self.vacas, absence=True,
                                        reason=self.otro)
        plan = importer.planear(self.job(CAB_NUEVA + '101;Vacaciones;Otro Motivo;09/11/2026;11/11/2026;;;;\r\n'))
        self.assertEqual([f.estado for f in plan.filas], ['error', 'igual', 'error'])
        self.assertIn('necesita el detalle', plan.filas[1].avisos[-1])
        self.assertEqual(len(importer.filas_con_error(plan)), 1)

    def test_m2_el_catalogo_gana_a_las_palabras_entrada_y_salida_y_el_nombre_exacto_gana(self):
        entrada = LeaveType.objects.create(code=950, name='Entrada')
        LeaveType.objects.create(code=951, name='CITA')
        cita = LeaveType.objects.create(code=952, name='Cita')
        plan = importer.planear(self.job(CAB_NUEVA + '101;Entrada;;10/03/2025;;08:55;;;\r\n101;Cita;;11/03/2025;;;;;\r\n'))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo'])
        self.assertEqual((plan.filas[0].datos['tipo_id'], plan.filas[0].datos['time_in']), (entrada.pk, None))
        self.assertEqual(plan.filas[1].datos['tipo_id'], cita.pk)
        # sin un tipo así en el catálogo, «Entrada» sigue siendo la marca
        entrada.delete()
        plan = importer.planear(self.job(CAB_NUEVA + '101;Entrada;;10/03/2025;;08:55;;;\r\n'))
        self.assertEqual(plan.filas[0].datos['time_in'], datetime.time(8, 55))

    # --- M3
    def test_m3_las_marcas_conservan_el_comentario_del_dia_y_avisan(self):
        texto = (CAB_NUEVA + '101;Llegada Tarde;;30/10/2026;;0:04;;olvidó fichar;\r\n'
                             '101;Entrada;;30/10/2026;;08:04;;olvidó fichar;\r\n'
                             '101;Salida;;30/10/2026;;17:00;;otra cosa;\r\n')
        job = self.job(texto)
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'actualiza', 'actualiza'], [f.errores for f in plan.filas])
        self.assertIn('El día ya tiene comentario («0:04 · olvidó fichar»)', ' '.join(plan.filas[1].avisos + plan.filas[2].avisos))
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.comments, r.time_in, r.time_out), ('0:04 · olvidó fichar', datetime.time(8, 4), datetime.time(17, 0)))
        plan, _a, _c = importer.aplicar(self.job(texto))          # la segunda vez no cambia nada
        self.assertEqual({f.estado for f in plan.filas}, {'igual'})

    def test_m3_en_el_otro_orden_el_tipo_completa_el_comentario_de_las_marcas(self):
        texto = (CAB_NUEVA + '101;Entrada;;30/10/2026;;08:04;;olvidó fichar;\r\n'
                             '101;Salida;;30/10/2026;;17:00;;olvidó fichar;\r\n'
                             '101;Llegada Tarde;;30/10/2026;;0:04;;olvidó fichar;\r\n')
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertNotIn('error', [f.estado for f in plan.filas], [f.errores for f in plan.filas])
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.comments, r.leave_type, r.time_in), ('0:04 · olvidó fichar', self.tarde, datetime.time(8, 4)))

    def test_m3_una_fila_de_tipo_con_otro_comentario_sigue_dando_error(self):
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2026, 10, 30), leave_type=self.tarde, comments='0:05')
        self.assertEqual(self.estados(CAB_NUEVA + '101;Llegada Tarde;;30/10/2026;;0:04;;;\r\n'), ['error'])

    # --- M5
    def test_m5_las_novedades_existentes_y_los_feriados_se_consultan_de_una_vez(self):
        # Se cuentan las consultas SQL: revisar muchas filas no puede hacer una consulta por fila.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .models import Holiday
        Holiday.objects.create(date=datetime.date(2026, 11, 11), name='Feriado', active=True)
        for dia in range(1, 20):
            AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2026, 10, dia), leave_type=self.tarde)
        filas = ''.join(f'{101 + i % 2};Llegada Tarde;;{d:02d}/10/2026;;;;;\r\n' for i in range(2) for d in range(1, 20))
        filas += '101;Vacaciones;;09/11/2026;13/11/2026;;;;\r\n102;Vacaciones;;09/11/2026;13/11/2026;;;;\r\n'
        job = self.job(CAB_NUEVA + filas)
        with CaptureQueriesContext(connection) as q:
            plan = importer.planear(job)
        self.assertEqual(len(plan.filas), 38 + 4 + 4)
        sql = [x['sql'].lower() for x in q.captured_queries]
        self.assertEqual(len([x for x in sql if 'employees_attendancerecord' in x]), 1)
        self.assertEqual(len([x for x in sql if 'employees_holiday' in x]), 1)
        self.assertEqual(plan.conteo()['igual'], 19)
        self.assertEqual(plan.filas[-1].datos['date'], datetime.date(2026, 11, 13))

    def test_m5_tope_de_novedades_por_archivo(self):
        from unittest import mock
        texto = CAB_NUEVA + '101;Vacaciones;;09/11/2026;13/11/2026;;;;\r\n102;Vacaciones;;09/11/2026;13/11/2026;;;;\r\n'
        with mock.patch.object(importer, 'MAX_NOVEDADES', 7):
            plan = importer.planear(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo'] * 5 + ['error'])
        self.assertIn('demasiadas novedades (más de 7)', plan.filas[-1].errores[0])
        self.assertIn('dividilo por fechas', plan.filas[-1].errores[0])
        self.assertEqual(str(importer.MAX_NOVEDADES), '50000')

    # --- B2
    def test_b2_el_mensaje_dice_si_el_choque_es_con_una_fila_anterior_del_archivo(self):
        texto = (CAB_NUEVA + '101;Vacaciones;Cita Médica;30/10/2026;;;;un comentario;\r\n'
                             '101;Llegada Tarde;;30/10/2026;;;;;\r\n'
                             '101;Vacaciones;Otro Motivo;30/10/2026;;;x;;\r\n'
                             '101;Vacaciones;;30/10/2026;;;;otro comentario;\r\n')
        plan = importer.planear(self.job(texto))
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'error', 'error', 'error'])
        for f in plan.filas[1:]:
            self.assertIn('lo cargó una fila anterior de este archivo', f.errores[0])
        AttendanceRecord.objects.create(employee=self.luis, date=datetime.date(2026, 10, 30), leave_type=self.vacas)
        plan = importer.planear(self.job(CAB_NUEVA + '102;Llegada Tarde;;30/10/2026;;;;;\r\n'))
        self.assertNotIn('fila anterior', plan.filas[0].errores[0])

    def test_b2_ayuda_de_reemplazar(self):
        from .import_views import OPCIONES
        ayuda = [a for c, _t, a, _d in OPCIONES['novelties'] if c == 'reemplazar'][0]
        self.assertIn('motivo', ayuda)
        self.assertIn('comentario', ayuda)
        self.assertIn('todo el archivo', ayuda)
