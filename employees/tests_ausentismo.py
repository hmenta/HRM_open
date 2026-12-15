"""Pruebas del criterio de ausentismo: toda ausencia (total o parcial) queda como certificado (ver employees/ausentismo.py).

Correr:  python manage.py test employees.tests_ausentismo      (con DEBUG=True o SECRET_KEY definido en el entorno)
Todos los datos son inventados. Las fechas son de 2026 (después del corte de 07/2025); el lunes 2/3/2026 es el día base.
"""
import datetime
import io
import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import ausentismo, certificados, importer
from .models import (AbsenceCertificate, AbsenceCertificateDocument, AttendanceDocument, AttendanceRecord, Employee, ImportJob,
                     LeaveType, NoveltyReason)

MEDIA = tempfile.mkdtemp(prefix='rrhh-ausentismo-')
D = datetime.date
LUN, MAR, MIE, JUE, VIE = (D(2026, 3, d) for d in (2, 3, 4, 5, 6))
LUN2 = D(2026, 3, 9)
CAB = 'Empleado / Persona;Legajo;Fecha;Novedad a Informar (Marcas);Motivo;Detalle del motivo;Tiempo (hh:mm)\r\n'


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def pdf(nombre='cert.pdf'):
    return SimpleUploadedFile(nombre, b'%PDF-1.4 prueba')


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    """Ana (101) y un catálogo como el de producción: tipos vigentes (Día Completo, Llegada Tarde, Salida Temprana...),
    heredados (Licencia por Enfermedad, Cita Médica, Salida Anticipada...) y motivos; `preparar_catalogo` lo clasifica."""

    @classmethod
    def setUpTestData(cls):
        cls.ana = Employee.objects.create(first_name='Ana', last_name='Pérez', email='ana@x.com', employee_leg='101',
                                          hire_date=D(2022, 3, 1))
        # la migración 0024 ya trae los motivos de base: se usan esos (o se crean si faltan)
        cls.m_enf = NoveltyReason.objects.get_or_create(name='Enfermedad')[0]
        cls.m_cita = NoveltyReason.objects.get_or_create(name='Cita Médica')[0]
        cls.m_sin = NoveltyReason.objects.get_or_create(name='Sin justificar')[0]
        cls.dia = LeaveType.objects.create(name='Día Completo')
        cls.tarde = LeaveType.objects.create(name='Llegada Tarde', code=19, marks_late=True)
        cls.temprana = LeaveType.objects.create(name='Salida Temprana')
        cls.anticipada = LeaveType.objects.create(name='Salida Anticipada')
        cls.lic_enf = LeaveType.objects.create(name='Licencia por Enfermedad', code=5, certificate_reason='ENFERMEDAD', marks_absence=True)
        cls.cita = LeaveType.objects.create(name='Cita Médica', code=39)
        cls.sin_just = LeaveType.objects.create(name='Ausencia sin justificar')
        cls.vacas = LeaveType.objects.create(name='Vacaciones', code=1, marks_absence=True)
        cls.hecho = ausentismo.preparar_catalogo(LeaveType, NoveltyReason)
        for nombre in ('dia', 'tarde', 'temprana', 'anticipada', 'lic_enf', 'cita', 'sin_just', 'vacas', 'm_enf', 'm_cita', 'm_sin'):
            getattr(cls, nombre).refresh_from_db()
        cls.parcial = LeaveType.objects.get(name='Ausencia Parcial')
        cls.user = User.objects.create_user('flor', password='x')

    def setUp(self):
        self.c = Client()
        self.c.force_login(self.user)

    def novedad(self, dia, tipo, motivo=None, **extra):
        return AttendanceRecord.objects.create(employee=self.ana, date=dia, leave_type=tipo, reason=motivo, **extra)

    def certs(self):
        return list(AbsenceCertificate.objects.filter(employee=self.ana).order_by('start_date'))


class CatalogoTests(Base):
    def test_clasifica_crea_y_unifica(self):
        self.assertEqual((self.dia.absence_kind, self.tarde.absence_kind, self.cita.absence_kind, self.lic_enf.absence_kind),
                         ('TOTAL', 'PARCIAL', 'PARCIAL', 'TOTAL'))
        self.assertEqual(self.vacas.absence_kind, '')                   # no es ausentismo
        self.assertEqual(self.parcial.absence_kind, 'PARCIAL')
        self.assertEqual((self.lic_enf.replaced_by, self.lic_enf.replaced_reason, self.lic_enf.active), (self.dia, self.m_enf, False))
        self.assertEqual((self.anticipada.replaced_by, self.anticipada.replaced_reason), (self.temprana, None))
        self.assertEqual((self.sin_just.replaced_by, self.sin_just.replaced_reason), (self.dia, self.m_sin))
        self.assertEqual((self.cita.replaced_by, self.cita.replaced_reason), (self.parcial, self.m_cita))
        self.assertTrue(self.temprana.active and self.dia.active)
        self.assertTrue(self.m_enf.requires_document and self.m_cita.requires_document)
        self.assertFalse(self.m_sin.requires_document)
        self.assertTrue(NoveltyReason.objects.get(name='Licencia ART').requires_document)
        self.assertEqual(ausentismo.preparar_catalogo(LeaveType, NoveltyReason), {})          # repetirlo no cambia nada

    def test_base_vacia_no_hace_nada(self):
        AttendanceRecord.objects.all().delete()
        LeaveType.objects.update(replaced_by=None)
        LeaveType.objects.all().delete()
        NoveltyReason.objects.all().delete()
        self.assertEqual(ausentismo.preparar_catalogo(LeaveType, NoveltyReason), {})
        self.assertFalse(LeaveType.objects.exists())


class CargaTests(Base):
    """La carga rápida (certificados.registrar) y el formulario de certificados."""

    def test_total_crea_certificado_con_motivo_y_queda_pendiente(self):
        certificados.registrar(self.ana, self.dia, LUN, MIE, motivo=self.m_enf)
        (cert,) = self.certs()
        self.assertEqual((cert.leave_type, cert.motivo, cert.start_date, cert.end_date), (self.dia, self.m_enf, LUN, MIE))
        self.assertTrue(cert.pendiente())
        self.assertEqual(set(AttendanceRecord.objects.filter(certificate=cert).values_list('reason', flat=True)), {self.m_enf.pk})
        self.assertTrue(all(AttendanceRecord.objects.filter(certificate=cert).values_list('absence', flat=True)))

    def test_con_archivo_no_esta_pendiente(self):
        certificados.registrar(self.ana, self.dia, LUN, motivo=self.m_enf, archivos=[pdf()])
        self.assertFalse(self.certs()[0].pendiente())

    def test_sin_justificar_no_pide_comprobante(self):
        certificados.registrar(self.ana, self.dia, LUN, motivo=self.m_sin)
        self.assertFalse(self.certs()[0].pendiente())

    def test_parcial_un_certificado_por_dia(self):
        texto = certificados.registrar(self.ana, self.tarde, LUN, MIE, motivo=self.m_sin)
        self.assertEqual([(c.start_date, c.end_date) for c in self.certs()], [(LUN, LUN), (MAR, MAR), (MIE, MIE)])
        self.assertIn('3 certificados', texto)

    def test_no_ausentismo_no_crea_certificado(self):
        certificados.registrar(self.ana, self.vacas, LUN, VIE)
        self.assertEqual(self.certs(), [])

    def test_dias_seguidos_cargados_por_separado_se_unen(self):
        certificados.registrar(self.ana, self.dia, VIE, motivo=self.m_enf, archivos=[pdf('a.pdf')])
        certificados.registrar(self.ana, self.dia, LUN2, motivo=self.m_enf, archivos=[pdf('b.pdf')])
        (cert,) = self.certs()
        self.assertEqual((cert.start_date, cert.end_date), (VIE, LUN2))
        self.assertEqual(cert.documents.count(), 2)
        self.assertEqual(AttendanceRecord.objects.filter(certificate=cert).count(), 2)

    def test_otro_motivo_no_se_une(self):
        certificados.registrar(self.ana, self.dia, LUN, motivo=self.m_enf)
        certificados.registrar(self.ana, self.dia, MAR, motivo=self.m_sin)
        self.assertEqual(len(self.certs()), 2)

    def test_formulario_parcial_de_varios_dias_no_se_acepta(self):
        r = self.c.post(reverse('absence_create'), {'employee': self.ana.pk, 'leave_type': self.tarde.pk, 'motivo': self.m_sin.pk,
                                                     'start_date': '2026-03-02', 'end_date': '2026-03-04'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'un solo día')
        self.assertEqual(self.certs(), [])

    def test_formulario_guarda_motivo_en_las_novedades(self):
        r = self.c.post(reverse('absence_create'), {'employee': self.ana.pk, 'leave_type': self.dia.pk, 'motivo': self.m_enf.pk,
                                                     'start_date': '2026-03-02', 'end_date': '2026-03-03'})
        self.assertEqual(r.status_code, 302)
        (cert,) = self.certs()
        self.assertEqual(cert.motivo, self.m_enf)
        self.assertEqual(set(AttendanceRecord.objects.filter(certificate=cert).values_list('reason', flat=True)), {self.m_enf.pk})

    def test_carga_rapida_ofrece_los_tipos_de_ausentismo_aparte(self):
        r = self.c.get(reverse('attendance_load'))
        self.assertIn(self.dia, r.context['licencias'])
        self.assertIn(self.tarde, r.context['licencias'])
        self.assertIn(self.vacas, r.context['otros'])


class ConsolidarTests(Base):
    def test_agrupa_dias_completos_seguidos_con_fin_de_semana(self):
        r1 = self.novedad(VIE, self.dia, self.m_enf)
        self.novedad(LUN2, self.dia, self.m_enf)
        AttendanceDocument.objects.create(employee=self.ana, record=r1, date=VIE, file='novedades/x.pdf')
        res = ausentismo.consolidar()
        (cert,) = self.certs()
        self.assertEqual((cert.start_date, cert.end_date, cert.motivo), (VIE, LUN2, self.m_enf))
        self.assertEqual(list(cert.documents.values_list('file', flat=True)), ['novedades/x.pdf'])
        self.assertEqual(res['certificados_creados'], 1)
        self.assertEqual(ausentismo.consolidar(), {})                # repetirlo no cambia nada

    def test_parciales_van_de_a_uno_y_el_motivo_corta(self):
        self.novedad(LUN, self.tarde, self.m_sin)
        self.novedad(MAR, self.tarde, self.m_sin)
        self.novedad(MIE, self.dia, self.m_enf)
        self.novedad(JUE, self.dia, self.m_sin)
        ausentismo.consolidar()
        self.assertEqual([(c.start_date, c.end_date) for c in self.certs()], [(LUN, LUN), (MAR, MAR), (MIE, MIE), (JUE, JUE)])

    def test_un_hueco_corta_el_periodo(self):
        self.novedad(LUN, self.dia, self.m_enf)
        self.novedad(MIE, self.dia, self.m_enf)
        ausentismo.consolidar()
        self.assertEqual(len(self.certs()), 2)

    def test_lo_anterior_al_corte_no_se_toca(self):
        self.novedad(D(2025, 6, 30), self.dia, self.m_enf)
        ausentismo.consolidar(D(2025, 1, 1))
        self.assertEqual(self.certs(), [])

    def test_une_certificados_pegados_y_pasa_los_archivos(self):
        a = AbsenceCertificate.objects.create(employee=self.ana, leave_type=self.dia, motivo=self.m_enf, start_date=LUN, end_date=LUN)
        b = AbsenceCertificate.objects.create(employee=self.ana, leave_type=self.dia, motivo=self.m_enf, start_date=MAR, end_date=MAR)
        self.novedad(LUN, self.dia, self.m_enf, certificate=a)
        self.novedad(MAR, self.dia, self.m_enf, certificate=b)
        AbsenceCertificateDocument.objects.create(certificate=b, file='ausencias/b.pdf')
        res = ausentismo.consolidar()
        (cert,) = self.certs()
        self.assertEqual(cert.pk, b.pk)                              # se queda el que tenía archivos
        self.assertEqual((cert.start_date, cert.end_date), (LUN, MAR))
        self.assertEqual(res['certificados_unidos'], 1)

    def test_ensayo_no_guarda(self):
        self.novedad(LUN, self.dia, self.m_enf)
        res = ausentismo.consolidar(aplicar=False)
        self.assertEqual(res['certificados_creados'], 1)
        self.assertEqual(self.certs(), [])


class UnificarTests(Base):
    def test_heredados_pasan_al_tipo_vigente_con_motivo(self):
        self.novedad(LUN, self.lic_enf)
        self.novedad(MAR, self.lic_enf)
        self.novedad(JUE, self.cita, late_arrival=True)
        self.novedad(VIE, self.cita)
        self.novedad(LUN2, self.anticipada)
        salida = io.StringIO()
        call_command('unificar_ausentismo', '--desde', '2026-01-01', stdout=salida)            # ensayo
        self.assertIn('SIMULACIÓN', salida.getvalue())
        self.assertEqual(AttendanceRecord.objects.filter(leave_type=self.lic_enf).count(), 2)
        self.assertEqual(self.certs(), [])
        call_command('unificar_ausentismo', '--desde', '2026-01-01', '--de-verdad', stdout=io.StringIO())
        tipos = {r.date: (r.leave_type.name, r.reason.name if r.reason else None)
                 for r in AttendanceRecord.objects.filter(employee=self.ana).select_related('leave_type', 'reason')}
        self.assertEqual(tipos, {LUN: ('Día Completo', 'Enfermedad'), MAR: ('Día Completo', 'Enfermedad'),
                                 JUE: ('Llegada Tarde', 'Cita Médica'), VIE: ('Ausencia Parcial', 'Cita Médica'),
                                 LUN2: ('Salida Temprana', None)})
        self.assertEqual([(c.start_date, c.end_date) for c in self.certs()], [(LUN, MAR), (JUE, JUE), (VIE, VIE), (LUN2, LUN2)])

    def test_no_toca_lo_anterior_al_corte(self):
        self.novedad(D(2025, 6, 2), self.lic_enf)
        ausentismo.unificar(D(2024, 1, 1), aplicar=True)
        self.assertEqual(AttendanceRecord.objects.get().leave_type, self.lic_enf)


class ImportacionTests(Base):
    def aplicar(self, filas, opciones=None):
        texto = CAB + filas
        headers, lineas = importer.leer_csv(texto, ';', 1000)
        job = ImportJob.objects.create(kind='novelties', filename='x.csv', content=texto, delimiter=';', headers=headers,
                                       row_count=len(lineas), options=opciones or {},
                                       mapping=importer.sugerir_mapeo(importer.TIPOS['novelties'], headers))
        return importer.aplicar(job)

    def test_dias_seguidos_del_archivo_quedan_en_un_certificado(self):
        plan, _a, _c = self.aplicar('x;101;02/03/2026;Día Completo;Enfermedad;;8:00\r\n'
                                    'x;101;03/03/2026;Día Completo;Enfermedad;;8:00\r\n'
                                    'x;101;04/03/2026;Día Completo;Enfermedad;;8:00\r\n'
                                    'x;101;05/03/2026;Llegada Tarde;Sin justificar;;0:10\r\n')
        self.assertEqual([f.estado for f in plan.filas], ['nuevo'] * 4)
        self.assertEqual([(c.leave_type.name, c.start_date, c.end_date) for c in self.certs()],
                         [('Día Completo', LUN, MIE), ('Llegada Tarde', JUE, JUE)])
        self.assertEqual(plan.certificados['certificados_creados'], 2)

    def test_tipo_unificado_se_carga_como_el_vigente(self):
        plan, _a, _c = self.aplicar('x;101;02/03/2026;Salida Anticipada;Cita Médica;;1:00\r\n'
                                    'x;101;03/03/2026;Ausencia sin justificar;;;\r\n')
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo'])
        r1, r2 = AttendanceRecord.objects.filter(employee=self.ana).order_by('date')
        self.assertEqual((r1.leave_type, r1.reason), (self.temprana, self.m_cita))
        self.assertEqual((r2.leave_type, r2.reason), (self.dia, self.m_sin))

    def test_heredado_se_reemplaza_sin_pedirlo_y_conserva_el_certificado(self):
        cert = AbsenceCertificate.objects.create(employee=self.ana, leave_type=self.lic_enf, reason='ENFERMEDAD', start_date=LUN, end_date=MAR)
        self.novedad(LUN, self.lic_enf, certificate=cert)
        self.novedad(MAR, self.lic_enf, certificate=cert)
        AbsenceCertificateDocument.objects.create(certificate=cert, file='ausencias/c.pdf')
        plan, _a, _c = self.aplicar('x;101;02/03/2026;Día Completo;Enfermedad;;\r\n'
                                    'x;101;03/03/2026;Día Completo;Enfermedad;;\r\n')
        self.assertEqual([f.estado for f in plan.filas], ['actualiza', 'actualiza'])
        (unico,) = self.certs()
        self.assertEqual((unico.pk, unico.leave_type, unico.motivo, unico.documents.count()), (cert.pk, self.dia, self.m_enf, 1))

    def test_comodin_ausencia_parcial_se_reemplaza(self):
        self.novedad(LUN, self.parcial, self.m_cita)
        plan, _a, _c = self.aplicar('x;101;02/03/2026;Salida Temprana;Cita Médica;;2:00\r\n')
        self.assertEqual(plan.filas[0].estado, 'actualiza')
        self.assertEqual(AttendanceRecord.objects.get().leave_type, self.temprana)

    def test_tipo_vigente_distinto_sigue_siendo_conflicto(self):
        self.novedad(LUN, self.tarde, self.m_sin)
        plan, _a, _c = self.aplicar('x;101;02/03/2026;Día Completo;Enfermedad;;\r\n')
        self.assertEqual(plan.filas[0].estado, 'error')


class ListadoTests(Base):
    def test_filtros_y_pendientes(self):
        certificados.registrar(self.ana, self.dia, LUN, motivo=self.m_enf)              # pendiente
        certificados.registrar(self.ana, self.tarde, MIE, motivo=self.m_sin)            # no lleva comprobante
        certificados.registrar(self.ana, self.dia, VIE, motivo=self.m_enf, archivos=[pdf()])
        url = reverse('absence_list')
        self.assertEqual(self.c.get(url).context['page'].paginator.count, 3)
        r = self.c.get(url, {'ver': 'pendientes'})
        self.assertEqual([c.start_date for c in r.context['page']], [LUN])
        self.assertContains(r, 'Pendiente')
        self.assertEqual(self.c.get(url, {'clase': 'PARCIAL'}).context['page'].paginator.count, 1)
        self.assertEqual(self.c.get(url, {'motivo': self.m_enf.pk}).context['page'].paginator.count, 2)
        self.assertEqual(self.c.get(url, {'tipo': self.tarde.pk}).context['page'].paginator.count, 1)
        self.assertEqual(self.c.get(url, {'desde': '2026-03-04', 'hasta': '2026-03-05'}).context['page'].paginator.count, 1)
        # El acceso directo a pendientes está siempre a la vista, con el total, aunque haya otros filtros.
        r = self.c.get(url, {'clase': 'PARCIAL'})
        self.assertEqual(r.context['n_pendientes'], 1)
        self.assertContains(r, '?ver=pendientes')
        self.assertContains(r, 'Todos los estados')


class NombreCortoTest(TestCase):
    """Filtro nombre_corto: las píldoras de comprobantes muestran el principio y el final del nombre (fecha y hoja)."""

    def test_acorta_por_el_medio_sin_extension(self):
        from employees.templatetags.archivos import nombre_corto
        self.assertEqual(nombre_corto('419_Artigas_Rodrigo_Ezequiel_2026_11_20_A.pdf'), '419_A…026_11_20_A')
        self.assertEqual(nombre_corto('certificado.pdf'), 'certificado')
        self.assertEqual(nombre_corto(None), '')
