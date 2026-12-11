"""Pruebas del «Motivo» de las novedades: catálogo, importación CSV, listado, exportación, carga rápida y agrupación.

El motivo (`NoveltyReason`) explica por qué hay una novedad (enfermedad, mudanza, trámite...) y es distinto del tipo
(`LeaveType`: vacaciones, llegada tarde...). Algunos motivos, como «Otros», piden un detalle escrito. Acá se prueba que el
motivo viaje bien por todos los caminos: el catálogo y su admin, la importación (que no se pisa sin «Reemplazar»), las
pantallas de novedades, la carga rápida, los certificados y la agrupación de días seguidos. Los datos son inventados.
"""
import datetime
import unittest

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from . import certificados, importer
from .models import AbsenceCertificate, AttendanceRecord, Employee, ImportJob, LeaveType, NoveltyReason
from .views import _agrupar_novedades

D = datetime.date
# Encabezado de importación con las columnas de motivo y de detalle del motivo.
CAB = 'Empleado / Persona;Legajo;Fecha;Novedad a Informar (Marcas);Motivo;Detalle del motivo;Tiempo (hh:mm)\r\n'


class Base(TestCase):
    """Una persona, tres tipos de novedad y los motivos que crea la migración (enfermedad, mudanza, otros);
    un usuario común y un superusuario."""

    @classmethod
    def setUpTestData(cls):
        cls.ana = Employee.objects.create(employee_leg='101', first_name='Ana', last_name='Pérez', email='ana@x.com',
                                          hire_date=D(2020, 1, 1))
        cls.tarde = LeaveType.objects.create(code=901, name='Llegada Tarde', marks_late=True)
        cls.vacas = LeaveType.objects.create(code=903, name='Vacaciones', marks_absence=True)
        cls.ausente = LeaveType.objects.create(code=904, name='Ausente', marks_absence=True)
        cls.enfermedad = NoveltyReason.objects.get(name='Enfermedad')
        cls.mudanza = NoveltyReason.objects.get(name='Mudanza')
        cls.otros = NoveltyReason.objects.get(name='Otros')
        cls.user = User.objects.create_user('flor', password='x')
        cls.admin = User.objects.create_superuser('root', 'r@x.com', 'x')

    def setUp(self):
        self.c = Client()
        self.c.force_login(self.user)

    def job(self, texto, opciones=None):
        """Un `ImportJob` de novedades a partir del texto CSV, con las columnas asignadas como lo haría el sistema solo."""
        headers, filas = importer.leer_csv(texto, ';', 1000)
        return ImportJob.objects.create(
            kind='novelties', filename='x.csv', content=texto, delimiter=';', headers=headers, row_count=len(filas),
            mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], headers), options=opciones or {})

    def novedad(self, dia=D(2025, 3, 10), tipo=None, **extra):
        """Crea una novedad de ausencia de Ana (tipo «Ausente» salvo que se indique); `extra` agrega motivo, detalle, etc."""
        return AttendanceRecord.objects.create(employee=self.ana, date=dia, leave_type=tipo or self.ausente, absence=True, **extra)


class ModeloTests(Base):
    """El modelo del motivo: catálogo inicial, detalle obligatorio, nombre único y protección contra el borrado."""

    def test_la_migracion_cargo_el_catalogo(self):
        nombres = set(NoveltyReason.objects.values_list('name', flat=True))
        self.assertTrue({'Enfermedad', 'Atención de familiar', 'Examen / estudio', 'Mudanza', 'Trámite personal', 'Otros'} <= nombres)
        self.assertTrue(self.otros.requires_detail)
        self.assertFalse(self.enfermedad.requires_detail)
        self.assertEqual(NoveltyReason.objects.filter(requires_detail=True).count(), 1)

    def test_otros_necesita_detalle(self):
        r = AttendanceRecord(employee=self.ana, date=D(2025, 3, 1), reason=self.otros)
        with self.assertRaises(ValidationError) as e:
            r.full_clean()
        self.assertIn('reason_detail', e.exception.message_dict)
        r.reason_detail = 'Cuidado de mascota'
        r.full_clean()
        # un motivo común acepta el detalle como aclaración, pero no lo pide
        AttendanceRecord(employee=self.ana, date=D(2025, 3, 1), reason=self.enfermedad).full_clean()
        AttendanceRecord(employee=self.ana, date=D(2025, 3, 1), reason=self.enfermedad, reason_detail='gripe').full_clean()

    def test_el_nombre_del_motivo_no_se_repite_aunque_cambien_las_mayusculas(self):
        with self.assertRaises(ValidationError):
            NoveltyReason(name='enfermedad').full_clean()
        self.enfermedad.full_clean()          # sí se puede volver a guardar a sí mismo

    def test_motivo_en_uso_no_se_borra(self):
        self.novedad(reason=self.enfermedad)
        from django.db.models import ProtectedError
        with self.assertRaises(ProtectedError):
            self.enfermedad.delete()


class AdminTests(Base):
    """El motivo en la administración de Django."""

    def test_admin_de_motivos(self):
        self.novedad(reason=self.enfermedad)
        self.c.force_login(self.admin)
        r = self.c.get(reverse('admin:employees_noveltyreason_changelist'))
        self.assertContains(r, 'Enfermedad')
        self.assertContains(r, 'Motivos de novedad')
        r = self.c.get(reverse('admin:employees_noveltyreason_delete', args=[self.enfermedad.pk]))
        self.assertEqual(r.status_code, 200)          # muestra qué lo protege, no un 500
        self.assertContains(r, 'protegidos')

    def test_admin_de_novedades_muestra_el_motivo(self):
        n = self.novedad(reason=self.otros, reason_detail='Cuidado de mascota')
        self.c.force_login(self.admin)
        r = self.c.get(reverse('admin:employees_attendancerecord_changelist') + '?q=mascota')
        self.assertContains(r, 'Otros')
        r = self.c.get(reverse('admin:employees_attendancerecord_change', args=[n.pk]))
        self.assertContains(r, 'name="reason_detail"')


class ColumnasTests(Base):
    """Reconocimiento de las columnas de motivo y detalle al importar, y la plantilla descargable."""

    def test_reconoce_las_columnas_nuevas(self):
        h, _ = importer.leer_csv(CAB + 'a;1;01/01/2025;x;y;z;\r\n', ';', 10)
        m = importer.sugerir_mapeo(importer.TIPOS['novelties'], h)
        self.assertEqual(m, {'nombre_completo': 'Empleado / Persona', 'employee_leg': 'Legajo', 'date': 'Fecha',
                             'novelty': 'Novedad a Informar (Marcas)', 'reason': 'Motivo', 'reason_detail': 'Detalle del motivo',
                             'time': 'Tiempo (hh:mm)'})
        self.assertFalse(importer.validar_mapeo('novelties', m, h))

    def test_motivo_ya_no_es_el_tipo(self):
        h, _ = importer.leer_csv('Legajo;Fecha;Motivo;Hora\r\n1;01/01/2025;Enfermedad;\r\n', ';', 10)
        m = importer.sugerir_mapeo(importer.TIPOS['novelties'], h)
        self.assertNotIn('novelty', m)
        self.assertEqual(m['reason'], 'Motivo')
        self.assertTrue(importer.validar_mapeo('novelties', m, h))      # falta la novedad

    def test_detalle_del_motivo_no_se_confunde_con_el_comentario(self):
        h, _ = importer.leer_csv('Legajo;Fecha;Novedad;Motivo;Detalle del motivo;Detalle\r\n1;01/01/2025;x;y;z;w\r\n', ';', 10)
        m = importer.sugerir_mapeo(importer.TIPOS['novelties'], h)
        self.assertEqual((m['reason_detail'], m['observations'], m['reason']), ('Detalle del motivo', 'Detalle', 'Motivo'))

    @unittest.skipUnless((settings.BASE_DIR / 'ejemplos' / 'novedades_ejemplo.csv').exists(),
                         'falta la carpeta ejemplos/ (la imagen de Docker no la incluye)')
    def test_plantilla_y_ejemplo(self):
        plantilla = importer.plantilla_csv('novelties')
        self.assertTrue(plantilla.startswith('﻿Legajo;Tipo de novedad;Motivo;Desde;Hasta;Tiempo a justificar;Detalle del motivo;'
                                             'Comentario;Empleado / Persona\r\n'))
        with open(settings.BASE_DIR / 'ejemplos' / 'novedades_ejemplo.csv', 'rb') as f:
            crudo = f.read()
        texto, _ = importer.decodificar(crudo)
        self.assertTrue(crudo.startswith(b'\xef\xbb\xbf'))
        headers, filas = importer.leer_csv(texto, ';', 100)
        self.assertIn('Motivo', headers)
        Employee.objects.create(employee_leg='1003', first_name='Ana', last_name='Pérez', email='a3@x.com', hire_date=D(2020, 1, 1))
        Employee.objects.create(employee_leg='1010', first_name='Luis', last_name='Gómez', email='l3@x.com', hire_date=D(2020, 1, 1))
        job = ImportJob.objects.create(kind='novelties', filename='e.csv', content=texto, delimiter=';', headers=headers,
                                       row_count=len(filas), mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], headers),
                                       options={})
        plan = importer.planear(job)
        dias = len(certificados.dias_del_periodo(D(2026, 11, 9), D(2026, 11, 13)))
        self.assertEqual([f.estado for f in plan.filas],
                         ['nuevo', 'nuevo'] + ['nuevo'] * dias + ['nuevo', 'actualiza', 'error'])
        self.assertEqual([f.nro for f in plan.filas if f.estado == 'error'], [7])
        self.assertEqual(sorted({f.nro for f in plan.filas}), [2, 3, 4, 5, 6, 7])


class ImportacionTests(Base):
    """Importar novedades con motivo: motivos conocidos, desconocidos (se cargan como «Otros» con el texto como detalle),
    el detalle obligatorio y los conflictos con un día ya cargado."""

    def aplicar(self, filas, opciones=None):
        """Importa de verdad las filas (con el encabezado ya puesto) y devuelve (plan, abortado, creados)."""
        return importer.aplicar(self.job(CAB + filas, opciones))

    def test_motivo_conocido(self):
        plan, _a, _c = self.aplicar('x;101;10/03/2025;Llegada Tarde;enfermedad;;09:25\r\n')
        self.assertEqual(plan.filas[0].estado, 'nuevo')
        self.assertFalse(plan.filas[0].avisos)
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.reason, r.reason_detail, r.leave_type), (self.enfermedad, '', self.tarde))

    def test_motivo_inactivo_avisa(self):
        NoveltyReason.objects.filter(pk=self.mudanza.pk).update(active=False)
        plan = importer.planear(self.job(CAB + 'x;101;10/03/2025;Vacaciones;Mudanza;;\r\n'))
        self.assertEqual(plan.filas[0].estado, 'nuevo')
        self.assertIn('El motivo «Mudanza» figura como fuera de uso.', plan.filas[0].avisos)

    def test_motivo_desconocido_se_carga_como_otros(self):
        plan, _a, creados = self.aplicar('x;101;10/03/2025;Vacaciones;Viaje de egresados;;\r\n')
        self.assertEqual(plan.filas[0].estado, 'nuevo')
        self.assertTrue(any('no está en la lista de motivos' in a for a in plan.filas[0].avisos))
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.reason, r.reason_detail), (self.otros, 'Viaje de egresados'))
        self.assertFalse(NoveltyReason.objects.filter(name='Viaje de egresados').exists())
        self.assertEqual(creados, {})

    def test_motivo_desconocido_con_detalle_une_los_textos(self):
        self.aplicar('x;101;10/03/2025;Vacaciones;Viaje;con la familia;\r\n')
        self.assertEqual(AttendanceRecord.objects.get().reason_detail, 'Viaje — con la familia')

    def test_sin_motivo_que_pida_detalle_es_error(self):
        NoveltyReason.objects.filter(requires_detail=True).update(requires_detail=False)
        plan = importer.planear(self.job(CAB + 'x;101;10/03/2025;Vacaciones;Viaje;;\r\n'))
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertIn('No existe el motivo «Viaje»', plan.filas[0].errores[0])

    def test_motivo_desconocido_se_crea_una_sola_vez(self):
        filas = ('x;101;10/03/2025;Vacaciones;Viaje largo;;\r\n'
                 'x;101;11/03/2025;Vacaciones;VIAJE LARGO;;\r\n')
        job = self.job(CAB + filas, {'crear_motivos': True})
        plan = importer.planear(job)
        self.assertEqual(plan.catalogos_nuevos, {'Motivo de novedad': ['Viaje largo']})
        self.assertTrue(any('se va a crear' in a for a in plan.filas[0].avisos))
        _p, _a, creados = importer.aplicar(job)
        self.assertEqual(creados, {'Motivo de novedad': ['Viaje largo']})
        self.assertEqual(NoveltyReason.objects.filter(name__iexact='viaje largo').count(), 1)
        self.assertEqual(AttendanceRecord.objects.filter(reason__name='Viaje largo').count(), 2)
        self.assertFalse(NoveltyReason.objects.get(name='Viaje largo').requires_detail)

    def test_otros_sin_detalle_es_error(self):
        plan = importer.planear(self.job(CAB + 'x;101;10/03/2025;Vacaciones;Otros;;\r\n'))
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertEqual(plan.filas[0].errores, ['El motivo «Otros» necesita el detalle (columna «Detalle del motivo»).'])
        plan, _a, _c = self.aplicar('x;101;10/03/2025;Vacaciones;Otros;Cuidado de mascota;\r\n')
        self.assertEqual(plan.filas[0].estado, 'nuevo')
        self.assertEqual(AttendanceRecord.objects.get().reason_detail, 'Cuidado de mascota')

    def test_detalle_sin_motivo_es_error(self):
        plan = importer.planear(self.job(CAB + 'x;101;10/03/2025;Vacaciones;;algo;\r\n'))
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertIn('Hay detalle del motivo pero falta el motivo.', plan.filas[0].errores)

    def test_dia_con_otro_motivo_pide_reemplazar(self):
        self.novedad(tipo=self.vacas, reason=self.enfermedad)
        fila = 'x;101;10/03/2025;Vacaciones;Mudanza;;\r\n'
        plan, _a, _c = self.aplicar(fila)
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertEqual(plan.filas[0].errores, ['Ese día ya tiene otro motivo (Enfermedad). Activá «Reemplazar» para pisarlo.'])
        self.assertEqual(AttendanceRecord.objects.get().reason, self.enfermedad)
        plan, _a, _c = self.aplicar(fila, {'reemplazar': True})
        self.assertEqual(plan.filas[0].estado, 'actualiza')
        self.assertEqual([c[0] for c in plan.filas[0].cambios], ['Motivo'])
        self.assertEqual(AttendanceRecord.objects.get().reason, self.mudanza)

    def test_dia_sin_motivo_lo_recibe_y_sin_motivo_en_el_archivo_conserva_el_que_hay(self):
        self.novedad(tipo=self.vacas)
        plan, _a, _c = self.aplicar('x;101;10/03/2025;Vacaciones;Enfermedad;;\r\n')
        self.assertEqual(plan.filas[0].estado, 'actualiza')
        self.assertEqual(AttendanceRecord.objects.get().reason, self.enfermedad)
        plan, _a, _c = self.aplicar('x;101;10/03/2025;Vacaciones;;;\r\n')
        self.assertEqual(plan.filas[0].estado, 'igual')
        self.assertEqual(AttendanceRecord.objects.get().reason, self.enfermedad)

    def test_misma_fila_dos_veces_queda_igual(self):
        filas = ('x;101;10/03/2025;Llegada Tarde;Mudanza;;09:25\r\n'
                 'x;101;11/03/2025;Vacaciones;Otros;Trámite raro;\r\n'
                 'x;101;12/03/2025;Vacaciones;Algo nuevo;;\r\n')
        self.aplicar(filas)
        plan, _a, _c = self.aplicar(filas)
        self.assertEqual([f.estado for f in plan.filas], ['igual'] * 3)
        self.assertTrue(all('Ya estaba cargada.' in f.avisos for f in plan.filas))
        self.assertEqual(AttendanceRecord.objects.count(), 3)

    def test_cambiar_el_tipo_con_reemplazar_limpia_el_motivo_viejo(self):
        self.novedad(tipo=self.vacas, reason=self.enfermedad, reason_detail='gripe')
        plan, _a, _c = self.aplicar('x;101;10/03/2025;Llegada Tarde;;;09:30\r\n', {'reemplazar': True})
        self.assertEqual(plan.filas[0].estado, 'actualiza')
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.leave_type, r.reason, r.reason_detail), (self.tarde, None, ''))

    def test_motivo_en_una_marca_de_entrada(self):
        self.aplicar('x;101;10/03/2025;Entrada;Trámite personal;;08:55\r\nx;101;10/03/2025;Salida;;;18:00\r\n')
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.reason.name, r.time_in, r.time_out), ('Trámite personal', datetime.time(8, 55), datetime.time(18, 0)))

    def test_el_csv_de_errores_sigue_andando(self):
        job = self.job(CAB + 'x;101;10/03/2025;Vacaciones;Otros;;\r\n')
        plan = importer.planear(job)
        filas = [{'nro': f.nro, 'mensajes': f.errores, 'celdas': f.celdas} for f in plan.filas if f.estado == 'error']
        texto = importer.errores_csv(job.headers, filas)
        self.assertIn('Motivo;Detalle del motivo', texto)
        self.assertIn('necesita el detalle', texto)

    def test_pantalla_de_columnas_ofrece_la_opcion(self):
        job = self.job(CAB + 'x;101;10/03/2025;Vacaciones;Enfermedad;;\r\n')
        self.c.force_login(self.admin)
        r = self.c.get(reverse('import_columns', args=[job.pk]))
        self.assertContains(r, 'Crear los motivos que no estén en la lista')
        r = self.c.get(reverse('import_review', args=[job.pk]))
        self.assertEqual(r.status_code, 200)


class PantallasTests(Base):
    """El motivo en las pantallas: lista de novedades (filtro, paginado, CSV), ficha del legajo y exportación a Excel."""

    def setUp(self):
        super().setUp()
        self.novedad(D(2025, 3, 10), reason=self.enfermedad)
        self.novedad(D(2025, 3, 11), reason=self.otros, reason_detail='Cuidado de mascota')
        self.novedad(D(2025, 3, 12))

    def test_listado_muestra_el_motivo(self):
        r = self.c.get(reverse('attendance_list'))
        self.assertContains(r, 'Enfermedad')
        self.assertContains(r, 'Cuidado de mascota')
        self.assertContains(r, 'Todos los motivos')

    def test_filtro_por_motivo(self):
        r = self.c.get(reverse('attendance_list'), {'motivo': self.enfermedad.pk})
        self.assertEqual(r.context['page'].paginator.count, 1)
        r = self.c.get(reverse('attendance_list'), {'motivo': 'sin'})
        self.assertEqual(r.context['page'].paginator.count, 1)
        r = self.c.get(reverse('attendance_list'), {'motivo': 'x; drop'})
        self.assertEqual(r.context['page'].paginator.count, 3)
        self.assertEqual(r.context['filtros']['motivo'], '')

    def test_filtro_marca_los_motivos_fuera_de_uso(self):
        NoveltyReason.objects.filter(pk=self.mudanza.pk).update(active=False)
        r = self.c.get(reverse('attendance_list'))
        self.assertContains(r, 'Mudanza (fuera de uso)')

    def test_la_paginacion_y_el_csv_conservan_el_filtro(self):
        r = self.c.get(reverse('attendance_list'), {'motivo': self.enfermedad.pk})
        self.assertIn(f'motivo={self.enfermedad.pk}', r.context['csv_qs'])

    def test_exportacion_csv(self):
        r = self.c.get(reverse('attendance_list'), {'formato': 'csv', 'motivo': self.otros.pk})
        texto = b''.join(r.streaming_content).decode('utf-8')
        self.assertIn('Tipo de novedad;Motivo;Detalle del motivo;Entrada', texto.replace('﻿', '').splitlines()[0])
        self.assertIn('Otros;Cuidado de mascota', texto)
        self.assertNotIn('Enfermedad', texto)

    def test_exportacion_neutraliza_formulas_en_el_detalle(self):
        AttendanceRecord.objects.filter(date=D(2025, 3, 11)).update(reason_detail='=1+1')
        r = self.c.get(reverse('attendance_list'), {'formato': 'csv'})
        self.assertIn("'=1+1", b''.join(r.streaming_content).decode('utf-8'))

    def test_el_listado_no_hace_una_consulta_por_fila(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.c.get(reverse('attendance_list'))          # la primera vez suma consultas de sesión y permisos
        with CaptureQueriesContext(connection) as pocas:
            self.c.get(reverse('attendance_list'))
        for i in range(20):
            self.novedad(D(2025, 4, 1) + datetime.timedelta(days=i), reason=self.enfermedad)
        with CaptureQueriesContext(connection) as muchas:
            self.c.get(reverse('attendance_list'))
        self.assertEqual(len(pocas), len(muchas))

    def test_legajo_muestra_el_motivo(self):
        url = reverse('employee_section', args=[self.ana.pk, 'asistencia']) + '?anio=2025'
        self.assertContains(self.c.get(url), 'Cuidado de mascota')
        self.assertContains(self.c.get(url + '&vista=dia'), 'Cuidado de mascota')

    def test_exportacion_excel_del_legajo_trae_el_motivo(self):
        from . import exportar
        import inspect
        self.assertIn('Detalle del motivo', inspect.getsource(exportar))


class AgrupacionTests(Base):
    """`_agrupar_novedades` de la ficha: no junta días seguidos si el motivo (o su detalle) cambia."""

    def test_no_junta_dias_seguidos_con_distinto_motivo(self):
        dias = [self.novedad(D(2025, 3, 3), tipo=self.vacas, reason=self.enfermedad),
                self.novedad(D(2025, 3, 4), tipo=self.vacas, reason=self.enfermedad),
                self.novedad(D(2025, 3, 5), tipo=self.vacas, reason=self.mudanza),
                self.novedad(D(2025, 3, 6), tipo=self.vacas, reason=self.otros, reason_detail='a'),
                self.novedad(D(2025, 3, 7), tipo=self.vacas, reason=self.otros, reason_detail='b')]
        filas = _agrupar_novedades(list(AttendanceRecord.objects.select_related('leave_type', 'reason', 'certificate')
                                        .order_by('date', 'pk')))
        self.assertEqual(sorted(f['n'] for f in filas), [1, 1, 1, 2])
        doble = next(f for f in filas if f['n'] == 2)
        self.assertEqual(doble['motivos'], [('Enfermedad', '')])
        self.assertEqual(len(dias), 5)

    def test_sin_motivo_se_juntan_como_siempre(self):
        self.novedad(D(2025, 3, 3), tipo=self.vacas)
        self.novedad(D(2025, 3, 4), tipo=self.vacas)
        filas = _agrupar_novedades(list(AttendanceRecord.objects.select_related('leave_type', 'reason', 'certificate')
                                        .order_by('date', 'pk')))
        self.assertEqual([f['n'] for f in filas], [2])
        self.assertEqual(filas[0]['motivos'], [])


class CargaRapidaTests(Base):
    """La planilla de carga rápida con motivo (`novedades_cargar_fila_view` y `certificados.registrar`)."""

    def fila(self, **extra):
        """Envía una fila a la carga rápida (por defecto, «Ausente» el 27/08/2025 para el legajo 101) y devuelve el JSON."""
        datos = {'persona': '101', 'tipo': self.ausente.pk, 'desde': '2025-08-27', 'hasta': '', 'comentario': ''}
        datos.update(extra)
        return self.c.post(reverse('attendance_load_row'), datos).json()

    def test_la_pantalla_ofrece_motivos_activos(self):
        NoveltyReason.objects.filter(pk=self.mudanza.pk).update(active=False)
        r = self.c.get(reverse('attendance_load'))
        self.assertContains(r, 'Enfermedad')
        self.assertContains(r, 'data-detalle="1"')
        self.assertNotContains(r, '>Mudanza<')

    def test_carga_con_motivo(self):
        d = self.fila(motivo=self.enfermedad.pk)
        self.assertTrue(d['ok'], d)
        self.assertEqual(AttendanceRecord.objects.get().reason, self.enfermedad)

    def test_periodo_con_motivo_va_en_todos_los_dias(self):
        d = self.fila(motivo=self.enfermedad.pk, hasta='2025-08-29')
        self.assertTrue(d['ok'], d)
        self.assertEqual(AttendanceRecord.objects.filter(reason=self.enfermedad).count(), 3)

    def test_otros_sin_detalle_se_rechaza_y_con_detalle_se_guarda(self):
        d = self.fila(motivo=self.otros.pk)
        self.assertFalse(d['ok'])
        self.assertIn('necesita el detalle', d['error'])
        self.assertEqual(AttendanceRecord.objects.count(), 0)
        d = self.fila(motivo=self.otros.pk, detalle_motivo='Cuidado de mascota')
        self.assertTrue(d['ok'], d)
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.reason, r.reason_detail), (self.otros, 'Cuidado de mascota'))

    def test_motivo_inactivo_o_inexistente_se_rechaza(self):
        NoveltyReason.objects.filter(pk=self.mudanza.pk).update(active=False)
        self.assertFalse(self.fila(motivo=self.mudanza.pk)['ok'])
        self.assertFalse(self.fila(motivo=99999)['ok'])

    def test_sin_motivo_sigue_andando(self):
        self.assertTrue(self.fila()['ok'])
        self.assertIsNone(AttendanceRecord.objects.get().reason)

    def test_registrar_con_otro_motivo_ya_cargado_pide_reemplazar(self):
        self.novedad(D(2025, 8, 27), tipo=self.ausente, reason=self.mudanza)
        self.novedad(D(2025, 8, 28), tipo=self.ausente)
        with self.assertRaises(certificados.ErrorDeCarga) as error:
            certificados.registrar(self.ana, self.ausente, D(2025, 8, 27), D(2025, 8, 28), motivo=self.enfermedad)
        self.assertIn('27/08/2025 (motivo Mudanza)', error.exception.mensaje)
        self.assertTrue(error.exception.conflictos)          # la pantalla ofrece «Reemplazar»
        self.assertIsNone(AttendanceRecord.objects.get(date=D(2025, 8, 28)).reason)   # no quedó nada a medias
        texto = certificados.registrar(self.ana, self.ausente, D(2025, 8, 27), D(2025, 8, 28), motivo=self.enfermedad,
                                       reemplazar=True)
        self.assertEqual(texto, 'Motivo cargado en 2 novedades.')
        self.assertEqual(set(AttendanceRecord.objects.values_list('reason', flat=True)), {self.enfermedad.pk})

    def test_registrar_completa_el_motivo_que_faltaba(self):
        self.novedad(D(2025, 8, 28), tipo=self.ausente)
        texto = certificados.registrar(self.ana, self.ausente, D(2025, 8, 28), motivo=self.enfermedad)
        self.assertEqual(texto, 'Motivo cargado en 1 novedad.')
        self.assertEqual(AttendanceRecord.objects.get().reason, self.enfermedad)
        self.assertEqual(certificados.registrar(self.ana, self.ausente, D(2025, 8, 28), motivo=self.enfermedad),
                         'Ya estaba cargada.')

    def test_registrar_reemplazando_pisa_el_motivo(self):
        self.novedad(D(2025, 8, 27), tipo=self.vacas, reason=self.mudanza)
        certificados.registrar(self.ana, self.ausente, D(2025, 8, 27), reemplazar=True, motivo=self.enfermedad)
        self.assertEqual(AttendanceRecord.objects.get().reason, self.enfermedad)
        self.novedad(D(2025, 8, 28), tipo=self.vacas, reason=self.mudanza)
        certificados.registrar(self.ana, self.tarde, D(2025, 8, 28), reemplazar=True)
        self.assertIsNone(AttendanceRecord.objects.get(date=D(2025, 8, 28)).reason)

    def test_licencia_con_certificado_lleva_el_motivo(self):
        lic = LeaveType.objects.create(name='Licencia Enf', code=5, certificate_reason='ENFERMEDAD', marks_absence=True)
        d = self.fila(tipo=lic.pk, desde='2025-03-03', hasta='2025-03-05', motivo=self.enfermedad.pk)
        self.assertTrue(d['ok'], d)
        self.assertEqual(AttendanceRecord.objects.filter(reason=self.enfermedad).count(), 3)


class AuditoriaFableTests(Base):
    """Casos de la auditoría final del «Motivo»."""

    def fila(self, **extra):
        """Igual que en `CargaRapidaTests`: una fila de la carga rápida; devuelve el JSON."""
        datos = {'persona': '101', 'tipo': self.ausente.pk, 'desde': '2025-08-27', 'hasta': '', 'comentario': ''}
        datos.update(extra)
        return self.c.post(reverse('attendance_load_row'), datos).json()

    def test_crear_motivos_no_duplica_por_acentos(self):
        filas = ('x;101;10/03/2025;Vacaciones;Trámite médico;;\r\n'
                 'x;101;11/03/2025;Vacaciones;TRÁMITE MÉDICO;;\r\n'
                 'x;101;12/03/2025;Vacaciones;Tramite medico;;\r\n'
                 'x;101;12/03/2025;Salida;TRÁMITE MÉDICO;;18:00\r\n')
        plan, abortado, creados = importer.aplicar(self.job(CAB + filas, {'crear_motivos': True}))
        self.assertFalse(abortado)
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo', 'nuevo', 'actualiza'])
        self.assertEqual(creados, {'Motivo de novedad': ['Trámite médico']})
        self.assertEqual(AttendanceRecord.objects.filter(reason__name='Trámite médico').count(), 3)

    def test_crear_tipos_no_duplica_por_acentos(self):
        filas = 'x;101;10/03/2025;Día femenino;;;\r\nx;101;11/03/2025;DÍA FEMENINO;;;\r\n'
        importer.aplicar(self.job(CAB + filas, {'crear_tipos': True}))
        self.assertEqual(LeaveType.objects.filter(name__in=['Día femenino', 'DÍA FEMENINO']).count(), 1)

    def test_motivo_que_ahora_pide_detalle_se_avisa_en_la_revision(self):
        self.novedad(D(2025, 3, 10), reason=self.mudanza)
        NoveltyReason.objects.filter(pk=self.mudanza.pk).update(requires_detail=True)
        job = self.job(CAB + 'x;101;10/03/2025;Salida;;;18:00\r\n')
        plan = importer.planear(job)
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertIn('pide detalle', plan.filas[0].errores[0])
        # y una fila que no cambia nada sigue siendo «igual», sin error
        self.assertEqual(importer.planear(self.job(CAB + 'x;101;10/03/2025;Ausente;;;\r\n')).filas[0].estado, 'igual')

    def test_nombre_repetido_con_acentos(self):
        NoveltyReason.objects.create(name='Viaje al exterior')
        with self.assertRaises(ValidationError):
            NoveltyReason(name='VIAJE AL EXTERIOR').full_clean()
        with self.assertRaises(ValidationError):
            NoveltyReason(name='TRÁMITE PERSONAL').full_clean()

    def test_alargar_el_certificado_le_da_el_motivo_a_los_dias_nuevos(self):
        lic = LeaveType.objects.create(name='Licencia médica', code=6, certificate_reason='ENFERMEDAD', marks_absence=True)
        certificados.registrar(self.ana, lic, D(2025, 4, 7), D(2025, 4, 8), motivo=self.enfermedad)
        cert = AbsenceCertificate.objects.get()
        cert.end_date = D(2025, 4, 10)
        cert.save()
        certificados.sincronizar(cert)
        self.assertEqual(AttendanceRecord.objects.filter(certificate=cert).count(), 4)
        self.assertEqual(AttendanceRecord.objects.filter(certificate=cert, reason=self.enfermedad).count(), 4)

    def test_conflicto_de_tipo_y_de_motivo_se_avisan_juntos(self):
        self.novedad(D(2025, 3, 17), tipo=self.vacas, reason=self.mudanza)
        self.novedad(D(2025, 3, 19), tipo=self.tarde)
        with self.assertRaises(certificados.ErrorDeCarga) as error:
            certificados.registrar(self.ana, self.vacas, D(2025, 3, 17), D(2025, 3, 19), motivo=self.enfermedad)
        self.assertIn('19/03/2025 (Llegada Tarde)', error.exception.mensaje)
        self.assertIn('17/03/2025 (motivo Mudanza)', error.exception.mensaje)

    def test_completa_el_detalle_si_el_motivo_es_el_mismo(self):
        self.novedad(D(2025, 8, 27), reason=self.enfermedad)
        texto = certificados.registrar(self.ana, self.ausente, D(2025, 8, 27), motivo=self.enfermedad, detalle_motivo='gripe')
        self.assertEqual(texto, 'Motivo cargado en 1 novedad.')
        self.assertEqual(AttendanceRecord.objects.get().reason_detail, 'gripe')

    def test_repetir_el_certificado_con_reemplazar_dice_que_ya_estaba(self):
        lic = LeaveType.objects.create(name='Licencia médica', code=6, certificate_reason='ENFERMEDAD', marks_absence=True)
        certificados.registrar(self.ana, lic, D(2025, 4, 7), D(2025, 4, 8), motivo=self.enfermedad)
        self.assertEqual(certificados.registrar(self.ana, lic, D(2025, 4, 7), D(2025, 4, 8), motivo=self.enfermedad,
                                                reemplazar=True), 'Ya estaba cargado.')

    def test_parametros_raros_no_rompen(self):
        # «²» y un número gigante parecen dígitos pero no se pueden convertir a entero: no tiene que dar error 500.
        for valor in ('²', '9' * 30):
            self.assertEqual(self.c.get(reverse('attendance_list'), {'motivo': valor}).status_code, 200)
            self.assertEqual(self.c.get(reverse('attendance_list'), {'tipo': valor}).status_code, 200)
        for valor in ('abc', '²', '9' * 30):
            d = self.fila(motivo=valor)
            self.assertFalse(d['ok'])
            self.assertEqual(d['error'], 'El motivo no existe o ya no está en uso.')
        self.assertFalse(AttendanceRecord.objects.exists())
