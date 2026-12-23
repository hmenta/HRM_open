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
        url = reverse('attendance_list')
        self.assertEqual(self.c.get(url).context['page'].paginator.count, 3)
        r = self.c.get(url, {'cond': 'pendientes'})
        self.assertEqual([f['desde'] for f in r.context['page']], [LUN])
        self.assertContains(r, 'Pendiente')
        self.assertEqual(self.c.get(url, {'cond': 'parcial'}).context['page'].paginator.count, 1)
        self.assertEqual(self.c.get(url, {'motivo': self.m_enf.pk}).context['page'].paginator.count, 2)
        self.assertEqual(self.c.get(url, {'tipo': self.tarde.pk}).context['page'].paginator.count, 1)
        self.assertEqual(self.c.get(url, {'desde': '2026-03-04', 'hasta': '2026-03-05'}).context['page'].paginator.count, 1)
        # El acceso directo a pendientes está siempre a la vista, con el total, aunque haya otros filtros.
        r = self.c.get(url, {'cond': 'parcial'})
        self.assertEqual(r.context['n_pendientes'], 1)
        self.assertContains(r, '?cond=pendientes')
        self.assertContains(r, 'Pendientes de certificado')


class UnSoloListadoTests(Base):
    """Novedades y Certificados son un solo módulo: cada ausencia aparece una vez, junto con las novedades sin certificado."""

    def lista(self, **filtros):
        return self.c.get(reverse('attendance_list'), filtros)

    def test_cada_ausencia_es_un_renglon_con_su_periodo_y_sus_archivos(self):
        certificados.registrar(self.ana, self.dia, LUN, VIE, motivo=self.m_enf, comentario='Reposo', archivos=[pdf()])
        certificados.registrar(self.ana, self.tarde, VIE + datetime.timedelta(days=3), motivo=self.m_sin)
        vacas = LeaveType.objects.create(name='Vacaciones prueba', marks_absence=True)
        certificados.registrar(self.ana, vacas, VIE + datetime.timedelta(days=4))
        r = self.lista()
        filas = list(r.context['page'])
        self.assertEqual([(f['n_dias'], bool(f['cert']), len(f['comprobantes'])) for f in filas], [(1, False, 0), (1, True, 0), (5, True, 1)])
        self.assertEqual((filas[2]['desde'], filas[2]['hasta'], filas[2]['motivo'], filas[2]['comentario']), (LUN, VIE, 'Enfermedad', 'Reposo'))
        self.assertEqual((r.context['page'].paginator.count, r.context['n_dias']), (3, 7))
        self.assertContains(r, '3 novedades · 7 días')
        self.assertContains(r, reverse('absence_update', args=[filas[2]['cert'].pk]) + '?volver=lista')
        # los totales por tipo cuentan renglones: lo mismo que lista cada tipo al tocarlo
        for total in r.context['totales']:
            self.assertEqual(self.lista(tipo=total['id']).context['page'].paginator.count, total['n'], total['nombre'])

    def test_las_fechas_encuentran_una_ausencia_que_empezo_antes(self):
        certificados.registrar(self.ana, self.dia, LUN, VIE, motivo=self.m_enf)
        r = self.lista(desde=MIE.isoformat(), hasta=MIE.isoformat())
        self.assertEqual([(f['desde'], f['hasta']) for f in r.context['page']], [(LUN, VIE)])

    def test_todas_las_opciones_de_mostrar_filtran_igual_el_listado_y_la_exportacion(self):
        certificados.registrar(self.ana, self.dia, LUN, MIE, motivo=self.m_enf)
        certificados.registrar(self.ana, self.tarde, VIE, motivo=self.m_sin, archivos=[pdf()])
        esperado = {'': (2, 4), 'pendientes': (1, 3), 'ausencias': (1, 3), 'total': (1, 3), 'parcial': (1, 1), 'tarde': (1, 1),
                    'temprano': (0, 0), 'comprobante': (1, 1), 'sin_archivos': (1, 3), 'cualquiera': (2, 4)}
        for cond, (renglones, dias) in esperado.items():
            with self.subTest(cond):
                self.assertEqual(self.lista(cond=cond).context['page'].paginator.count, renglones)
                csv = b''.join(self.lista(cond=cond, formato='csv').streaming_content).decode('utf-8-sig')
                self.assertEqual(len(csv.splitlines()) - 1, dias)          # exporta una fila por día

    def test_la_direccion_vieja_de_certificados_lleva_al_listado_con_los_mismos_filtros(self):
        url = reverse('attendance_list')
        for viejos, nuevos in (({}, ''), ({'ver': 'pendientes', 'q': 'pérez ana'}, '?q=p%C3%A9rez+ana&cond=pendientes'),
                               ({'clase': 'TOTAL', 'desde': '2026-03-01'}, '?desde=2026-03-01&cond=total'),
                               ({'clase': 'PARCIAL'}, '?cond=parcial'), ({'ver': 'pendientes', 'clase': 'PARCIAL'}, '?cond=pendientes_parcial'), ({'ver': 'sin_archivos', 'motivo': '3'}, '?motivo=3&cond=sin_archivos')):
            self.assertRedirects(self.c.get(reverse('absence_list'), viejos), url + nuevos)

    def test_despues_de_editar_o_borrar_vuelve_a_los_filtros_que_habia(self):
        certificados.registrar(self.ana, self.dia, LUN, motivo=self.m_enf)
        cert = AbsenceCertificate.objects.get()
        self.lista(cond='pendientes')
        volver = reverse('attendance_list') + '?cond=pendientes'
        self.assertEqual(self.c.get(reverse('absence_update', args=[cert.pk]) + '?volver=lista').context['volver'][0], volver)
        # desde el legajo vuelve al legajo, no a los filtros de otra búsqueda
        legajo = reverse('employee_section', args=[self.ana.pk, 'licencias'])
        self.assertEqual(self.c.get(reverse('absence_update', args=[cert.pk])).context['volver'][0], legajo)
        self.assertEqual(self.c.get(reverse('absence_delete', args=[cert.pk])).context['volver'][0], legajo)
        self.assertRedirects(self.c.post(reverse('absence_delete', args=[cert.pk]) + '?volver=lista'), volver)

    def certificado(self, tipo, *dias, hasta=None, **extra):
        """Un certificado armado a mano con sus novedades: `dias` son diccionarios con `date` y lo que haga falta."""
        cert = AbsenceCertificate.objects.create(employee=self.ana, leave_type=tipo, start_date=dias[0]['date'] if dias else LUN,
                                                 end_date=hasta or (dias[-1]['date'] if dias else LUN), **extra)
        for d in dias:
            AttendanceRecord.objects.create(employee=self.ana, leave_type=tipo, certificate=cert, **d)
        return cert

    def cuentas(self, **filtros):
        """(renglones del listado, filas de la exportación) con esos filtros."""
        csv = b''.join(self.lista(formato='csv', **filtros).streaming_content).decode('utf-8-sig')
        return self.lista(**filtros).context['page'].paginator.count, len(csv.splitlines()) - 1

    def test_se_ven_las_marcas_que_no_dice_el_tipo_y_los_horarios(self):
        self.certificado(self.parcial, {'date': LUN, 'late_arrival': True, 'time_in': datetime.time(9, 40)},
                         {'date': MAR, 'time_in': datetime.time(9, 5)})
        self.certificado(self.tarde, {'date': JUE, 'late_arrival': True})
        r = self.lista()
        tarde, parcial = r.context['page']
        self.assertTrue(parcial['marcas']['late_arrival'])
        self.assertFalse(tarde['marcas']['late_arrival'])          # el tipo ya dice «Llegada Tarde»
        self.assertEqual((parcial['horario'].time_in, parcial['mas_horarios']), (datetime.time(9, 40), 1))
        self.assertContains(r, 'y 1 día más')

    def test_sin_motivo_no_muestra_el_de_la_lista_vieja_como_motivo(self):
        self.certificado(self.dia, {'date': LUN}, reason='ENFERMEDAD')
        fila = self.lista(motivo='sin').context['page'][0]
        self.assertEqual((fila['motivo'], bool(fila['detalle'])), ('', True))

    def test_pendiente_es_lo_mismo_en_el_contador_el_filtro_y_el_renglon(self):
        cert = self.certificado(self.dia, {'date': LUN, 'reason': self.m_enf}, motivo=self.m_enf)
        self.assertEqual(self.cuentas(cond='pendientes'), (1, 1))
        self.assertTrue(self.lista().context['page'][0]['pendiente'])
        AttendanceDocument.objects.create(employee=self.ana, record=cert.records.get(), date=LUN, file=pdf())          # el archivo está en la novedad
        r = self.lista()
        self.assertEqual((r.context['n_pendientes'], r.context['page'][0]['pendiente'], cert.pendiente()), (0, False, False))
        for cond in ('pendientes', 'pendientes_total', 'sin_archivos'):
            self.assertEqual(self.cuentas(cond=cond), (0, 0), cond)

    def test_pendientes_se_puede_separar_en_dia_completo_y_parciales(self):
        self.certificado(self.dia, {'date': LUN}, motivo=self.m_enf)
        self.certificado(self.tarde, {'date': MIE}, motivo=self.m_cita)
        for cond, n in (('pendientes', 2), ('pendientes_total', 1), ('pendientes_parcial', 1)):
            self.assertEqual(self.cuentas(cond=cond), (n, n), cond)

    def test_el_comentario_no_se_repite_y_se_puede_leer_entero(self):
        largo = 'Avisó por teléfono ' * 9
        self.certificado(self.dia, {'date': LUN, 'comments': 'Fiebre'}, {'date': MAR, 'comments': largo.strip()},
                         observations=f'Fiebre; {largo.strip()}')
        r = self.lista()
        self.assertEqual(r.context['page'][0]['comentario'], f'Fiebre; {largo.strip()}')
        self.assertContains(r, f'title="Fiebre; {largo.strip()}"')

    def test_marca_motivo_y_fechas_se_cumplen_en_un_mismo_dia(self):
        self.certificado(self.dia, {'date': LUN, 'late_arrival': True, 'reason': self.m_enf}, {'date': MAR}, {'date': VIE})
        self.assertEqual(self.cuentas(cond='tarde'), (1, 1))
        self.assertEqual(self.cuentas(cond='tarde', desde=JUE.isoformat()), (0, 0))
        self.assertEqual(self.cuentas(motivo='sin'), (1, 2))
        self.assertEqual(self.cuentas(motivo=self.m_enf.pk), (1, 1))
        self.assertEqual(self.cuentas(motivo=self.m_enf.pk, desde=MAR.isoformat()), (0, 0))

    def test_un_certificado_sin_dias_tambien_se_encuentra(self):
        self.certificado(self.dia, motivo=self.m_enf)
        self.assertEqual([self.cuentas(**f)[0] for f in ({}, {'motivo': self.m_enf.pk}, {'motivo': 'sin'}, {'cond': 'tarde'})], [1, 1, 0, 0])

    def test_un_solo_modulo_en_el_menu_y_en_el_inicio(self):
        certificados.registrar(self.ana, self.dia, LUN, motivo=self.m_enf)
        r = self.c.get(reverse('dashboard'))
        self.assertContains(r, 'Novedades y certificados')
        self.assertNotContains(r, reverse('absence_list') + '"')
        self.assertEqual(r.context['n_pendientes'], 1)

    def test_la_cantidad_de_consultas_no_crece_con_los_certificados(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        certificados.registrar(self.ana, self.tarde, LUN, motivo=self.m_sin, archivos=[pdf()])
        self.lista()
        with CaptureQueriesContext(connection) as pocas:
            self.lista()
        for i in (1, 2, 3, 4, 7, 8, 9):
            certificados.registrar(self.ana, self.tarde, LUN + datetime.timedelta(days=i), motivo=self.m_sin, archivos=[pdf(f'c{i}.pdf')])
        with CaptureQueriesContext(connection) as muchas:
            self.lista()
        self.assertEqual(len(pocas), len(muchas))


class NombreCortoTest(TestCase):
    """Filtro nombre_corto: las píldoras de comprobantes muestran el principio y el final del nombre (fecha y hoja)."""

    def test_acorta_por_el_medio_sin_extension(self):
        from employees.templatetags.archivos import nombre_corto
        self.assertEqual(nombre_corto('419_Artigas_Rodrigo_Ezequiel_2026_11_20_A.pdf'), '419_A…026_11_20_A')
        self.assertEqual(nombre_corto('certificado.pdf'), 'certificado')
        self.assertEqual(nombre_corto(None), '')
