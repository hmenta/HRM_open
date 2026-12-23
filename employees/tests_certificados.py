"""Pruebas de los certificados de ausencia conectados con las novedades del legajo y de la carga rápida.

Correr:  python manage.py test employees.tests_certificados      (con DEBUG=True o SECRET_KEY definido en el entorno)
Todos los datos son inventados.

Cuatro grupos (todos parten de `Base`, que crea dos personas y algunos tipos de novedad):
  * SincronizacionTests: certificados.sincronizar, o sea cómo un certificado genera, corrige y quita novedades.
  * HistorialTests: los certificados armados a partir de las novedades del sistema anterior.
  * PantallasTests: alta, edición y borrado de certificados desde las pantallas, y cómo se ven en el legajo.
  * CargaRapidaTests: la carga rápida de novedades (una fila por vez, respuesta en JSON).
"""
import datetime
import shutil
import tempfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import certificados
from .models import (AbsenceCertificate, AbsenceCertificateDocument, AttendanceDocument, AttendanceRecord, Employee, EmploymentPeriod,
                     LeaveType)

# Carpeta temporal de archivos para todo el módulo (así las pruebas no escriben en la carpeta real de archivos).
MEDIA = tempfile.mkdtemp(prefix='rrhh-cert-')
D = datetime.date       # atajo para escribir fechas


def tearDownModule():
    """Al terminar el módulo se borra la carpeta temporal de archivos."""
    shutil.rmtree(MEDIA, ignore_errors=True)


def pdf(nombre='cert.pdf'):
    """Un archivo PDF mínimo (solo la firma y unos bytes) que pasa la validación de adjuntos."""
    return SimpleUploadedFile(nombre, b'%PDF-1.4 prueba')


class Base(TestCase):
    """Datos y ayudas comunes: Ana (legajo 101) y Luis (102); tipos de licencia (enfermedad, examen) y de novedad
    (llegada tarde, cita médica, vacaciones); un usuario con sesión iniciada en `self.c`."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Todas las pruebas de la clase guardan archivos en la carpeta temporal MEDIA.
        cls._media = override_settings(MEDIA_ROOT=MEDIA)
        cls._media.enable()
        cls.addClassCleanup(cls._media.disable)

    @classmethod
    def setUpTestData(cls):
        cls.ana = Employee.objects.create(first_name='Ana', last_name='Pérez', email='ana@x.com', employee_leg='101',
                                          hire_date=D(2022, 3, 1), dni='30111222')
        cls.luis = Employee.objects.create(first_name='Luis', last_name='Gómez', email='luis@x.com', employee_leg='102',
                                           hire_date=D(2022, 3, 1))
        cls.enf = LeaveType.objects.create(name='Licencia por Enfermedad', code=5, certificate_reason='ENFERMEDAD',
                                           marks_absence=True, color='#aa0000')
        cls.exa = LeaveType.objects.create(name='Licencia por Examen', code=2, certificate_reason='ESTUDIO', marks_absence=True)
        cls.tarde = LeaveType.objects.create(name='Llegada Tarde', code=19, marks_late=True)
        cls.cita = LeaveType.objects.create(name='Cita Médica', code=39, marks_early=True)
        cls.vacas = LeaveType.objects.create(name='Vacaciones', code=1, marks_absence=True)
        cls.user = User.objects.create_user('flor', password='x')

    def setUp(self):
        self.c = Client()
        self.c.force_login(self.user)

    def cert(self, tipo=None, desde=D(2025, 3, 3), hasta=D(2025, 3, 5), emp=None, **extra):
        tipo = tipo or self.enf
        return AbsenceCertificate.objects.create(employee=emp or self.ana, reason=tipo.certificate_reason, leave_type=tipo,
                                                 start_date=desde, end_date=hasta, **extra)

    def fechas(self, emp=None):
        """Fechas de las novedades de la persona (Ana por defecto), ordenadas."""
        return [r.date for r in AttendanceRecord.objects.filter(employee=emp or self.ana).order_by('date')]


# =========================================================================
# Certificado -> novedades
# =========================================================================
class SincronizacionTests(Base):
    """Un certificado mantiene las novedades de su período: una por día hábil (ver certificados.sincronizar)."""

    def test_un_certificado_genera_una_novedad_por_dia_habil(self):
        cert = self.cert()          # lunes 3 a miércoles 5
        self.assertEqual(certificados.sincronizar(cert), (3, 0, 0))
        self.assertEqual(self.fechas(), [D(2025, 3, 3), D(2025, 3, 4), D(2025, 3, 5)])
        r = AttendanceRecord.objects.get(date=D(2025, 3, 4))
        self.assertEqual((r.leave_type, r.certificate, r.auto_generated, r.absence, r.working_day), (self.enf, cert, True, True, True))
        self.assertFalse(r.late_arrival)

    def test_fin_de_semana_no_genera_novedades(self):
        cert = self.cert(desde=D(2025, 3, 6), hasta=D(2025, 3, 11))        # jueves a martes
        certificados.sincronizar(cert)
        self.assertEqual(self.fechas(), [D(2025, 3, 6), D(2025, 3, 7), D(2025, 3, 10), D(2025, 3, 11)])

    def test_un_dia_de_fin_de_semana_se_toma(self):
        cert = self.cert(desde=D(2025, 3, 8), hasta=D(2025, 3, 8))          # sábado
        certificados.sincronizar(cert)
        self.assertEqual(self.fechas(), [D(2025, 3, 8)])

    def test_repetir_no_duplica(self):
        cert = self.cert()
        certificados.sincronizar(cert)
        self.assertEqual(certificados.sincronizar(cert), (0, 3, 0))
        self.assertEqual(AttendanceRecord.objects.count(), 3)

    def test_acortar_el_periodo_quita_las_generadas_y_suelta_las_viejas(self):
        legada = AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 5), leave_type=self.enf, absence=True)
        cert = self.cert()
        certificados.sincronizar(cert)                       # adopta la del 5 (misma licencia, sin certificado)
        legada.refresh_from_db()
        self.assertEqual((legada.certificate, legada.auto_generated), (cert, False))
        cert.end_date = D(2025, 3, 3)
        cert.save()
        self.assertEqual(certificados.sincronizar(cert), (0, 1, 2))
        self.assertEqual(self.fechas(), [D(2025, 3, 3), D(2025, 3, 5)])      # la generada del 4 se fue; la vieja del 5 queda
        legada.refresh_from_db()
        self.assertIsNone(legada.certificate)

    def test_alargar_el_periodo_agrega_dias(self):
        cert = self.cert()
        certificados.sincronizar(cert)
        cert.end_date = D(2025, 3, 7)
        cert.save()
        self.assertEqual(certificados.sincronizar(cert), (2, 3, 0))
        self.assertEqual(len(self.fechas()), 5)

    def test_cambiar_el_tipo_actualiza_las_novedades(self):
        cert = self.cert()
        certificados.sincronizar(cert)
        cert.leave_type = self.exa
        cert.save()
        certificados.sincronizar(cert)
        self.assertEqual(set(AttendanceRecord.objects.values_list('leave_type__name', flat=True)), {'Licencia por Examen'})

    def test_conflicto_con_otra_novedad_no_pisa_sin_permiso(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 4), leave_type=self.tarde, late_arrival=True, comments='46 min')
        cert = self.cert()
        malos = certificados.conflictos(self.ana.pk, self.enf, cert.start_date, cert.end_date)
        self.assertEqual([(c.fecha, c.tipo) for c in malos], [(D(2025, 3, 4), 'Llegada Tarde')])
        with self.assertRaises(ValueError):
            certificados.sincronizar(cert)
        self.assertEqual(AttendanceRecord.objects.count(), 1)                 # no tocó nada, ni siquiera los días libres
        self.assertEqual(AttendanceRecord.objects.get().leave_type, self.tarde)

    def test_reemplazar_pisa_la_otra_novedad(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 4), leave_type=self.tarde, late_arrival=True, comments='46 min')
        cert = self.cert()
        self.assertEqual(certificados.sincronizar(cert, reemplazar=True), (2, 1, 0))
        r = AttendanceRecord.objects.get(date=D(2025, 3, 4))
        # lo que era una novedad cargada a mano no pasa a «generada»: si se borra el certificado, la novedad no desaparece
        self.assertEqual((r.leave_type, r.late_arrival, r.auto_generated, r.comments), (self.enf, False, False, ''))
        self.assertEqual((r.time_in, r.time_out, r.hours), (None, None, ''))

    def test_otro_certificado_en_los_mismos_dias_es_conflicto(self):
        primero = self.cert()
        certificados.sincronizar(primero)
        segundo = self.cert(desde=D(2025, 3, 4), hasta=D(2025, 3, 4), tipo=self.exa)
        self.assertTrue(certificados.conflictos(self.ana.pk, self.exa, D(2025, 3, 4), D(2025, 3, 4)))
        with self.assertRaises(ValueError):
            certificados.sincronizar(segundo)

    def test_las_novedades_de_otra_persona_no_molestan(self):
        AttendanceRecord.objects.create(employee=self.luis, date=D(2025, 3, 4), leave_type=self.tarde)
        certificados.sincronizar(self.cert())
        self.assertEqual(len(self.fechas(self.ana)), 3)
        self.assertEqual(len(self.fechas(self.luis)), 1)

    def test_periodo_demasiado_largo(self):
        cert = self.cert(desde=D(2025, 1, 1), hasta=D(2125, 1, 1))
        with self.assertRaises(ValueError):
            certificados.sincronizar(cert)
        self.assertEqual(AttendanceRecord.objects.count(), 0)

    def test_reemplazar_y_despues_borrar_el_certificado_no_borra_la_novedad(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 4), leave_type=self.tarde, late_arrival=True,
                                        time_in=datetime.time(9, 46), comments='46 min')
        cert = self.cert()
        certificados.sincronizar(cert, reemplazar=True)
        cert.delete()
        self.assertEqual(self.fechas(), [D(2025, 3, 4)])                    # solo se fueron las que había generado el certificado
        self.assertIsNone(AttendanceRecord.objects.get().certificate)

    def test_editar_un_certificado_del_historial_respeta_las_marcas_viejas(self):
        viernes = AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 7), leave_type=self.enf, absence=False)
        sabado = AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 8), leave_type=self.enf, absence=False,
                                                 working_day=None)
        lunes = AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 10), leave_type=self.enf, absence=True)
        cert = self.cert(desde=D(2025, 3, 7), hasta=D(2025, 3, 10))
        AttendanceRecord.objects.filter(pk__in=[viernes.pk, sabado.pk, lunes.pk]).update(certificate=cert)     # como el comando
        certificados.sincronizar(cert)
        for r in (viernes, sabado, lunes):
            r.refresh_from_db()
        self.assertEqual((viernes.absence, sabado.absence, sabado.working_day), (False, False, None))        # no se pisaron
        self.assertEqual((viernes.certificate, sabado.certificate, lunes.certificate), (cert, cert, cert))   # el sábado sigue enlazado
        self.assertFalse(any(r.auto_generated for r in (viernes, sabado, lunes)))

    def test_cambiar_la_persona_no_deja_novedades_en_la_anterior(self):
        vieja = AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 5), leave_type=self.enf, absence=True)
        cert = self.cert()
        certificados.sincronizar(cert)                                     # genera el 3 y el 4 y toma la vieja del 5
        cert.employee = self.luis                                          # (el formulario no lo permite; es la red de seguridad)
        cert.save()
        certificados.sincronizar(cert)
        self.assertEqual(self.fechas(self.ana), [D(2025, 3, 5)])           # solo queda la que ya era de ella, sin certificado
        self.assertEqual(len(self.fechas(self.luis)), 3)
        vieja.refresh_from_db()
        self.assertIsNone(vieja.certificate)
        cert.delete()
        self.assertEqual(self.fechas(self.ana), [D(2025, 3, 5)])
        self.assertEqual(self.fechas(self.luis), [])

    def test_borrar_el_certificado_quita_solo_lo_que_genero(self):
        vieja = AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 5), leave_type=self.enf, absence=True)
        cert = self.cert()
        certificados.sincronizar(cert)
        cert.delete()
        self.assertEqual(self.fechas(), [D(2025, 3, 5)])
        vieja.refresh_from_db()
        self.assertIsNone(vieja.certificate)

    def test_borrar_en_bloque_tambien_limpia(self):            # como hace el administrador con «borrar seleccionados»
        certificados.sincronizar(self.cert())
        AbsenceCertificate.objects.all().delete()
        self.assertEqual(AttendanceRecord.objects.count(), 0)

    def test_borrar_el_legajo_no_deja_huerfanos(self):
        certificados.sincronizar(self.cert())
        self.ana.delete()
        self.assertEqual((AttendanceRecord.objects.count(), AbsenceCertificate.objects.count()), (0, 0))


# =========================================================================
# Tipos de novedad e historial
# =========================================================================
class HistorialTests(Base):
    """Migración del historial: configurar_tipos y armar_desde_novedades (agrupa novedades con comprobante en certificados)."""

    def novedad(self, emp, dia, tipo, **extra):
        """Crea una novedad suelta (sin certificado), como las que vienen del sistema anterior."""
        return AttendanceRecord.objects.create(employee=emp, date=dia, leave_type=tipo, **extra)

    def comprobante(self, r, nombre):
        """Le cuelga a la novedad `r` un comprobante cuyo archivo se llama `nombre`."""
        return AttendanceDocument.objects.create(employee=r.employee, record=r, date=r.date, order=1, file=nombre,
                                                 original_name='escaneo.pdf')

    def test_configurar_tipos_lee_el_historial_y_respeta_lo_cambiado(self):
        # el tipo no tiene marcas (como quedó la migración): se deducen de cómo se usó
        nuevo = LeaveType.objects.create(name='Tarde por Sistema', code=46)
        for i in range(4):
            self.novedad(self.ana, D(2025, 1, 6 + i), nuevo, late_arrival=True)
        enfermedad = LeaveType.objects.create(name='M Enfermedad', code=40)
        self.novedad(self.ana, D(2025, 2, 3), enfermedad, absence=True)
        sin_uso = LeaveType.objects.create(name='Salida Temprano', code=20)
        manual = LeaveType.objects.create(name='Remoto', code=51, marks_absence=True)           # ya tocado a mano: no se cambia
        self.novedad(self.ana, D(2025, 2, 4), manual, late_arrival=True)
        certificados.configurar_tipos()
        for t in (nuevo, enfermedad, sin_uso, manual):
            t.refresh_from_db()
        self.assertEqual((nuevo.marks_late, nuevo.marks_absence), (True, False))
        self.assertEqual((enfermedad.certificate_reason, enfermedad.marks_absence), ('ENFERMEDAD', True))
        self.assertEqual((sin_uso.marks_early, sin_uso.marks_late), (True, False))
        self.assertEqual((manual.marks_absence, manual.marks_late), (True, False))
        self.assertEqual(certificados.configurar_tipos(), 0)                                    # repetir no cambia nada

    def test_armar_certificados_desde_novedades(self):
        # lunes a miércoles con comprobantes en dos días + viernes-lunes seguidos + un período sin comprobante + una cita
        a = [self.novedad(self.ana, D(2025, 3, 3 + i), self.enf, absence=True, comments='gripe' if i == 0 else '') for i in range(3)]
        self.comprobante(a[0], 'legajos/101/novedades/2025/a.pdf')
        self.comprobante(a[2], 'legajos/101/novedades/2025/b.pdf')
        b = [self.novedad(self.ana, D(2025, 4, 4), self.exa, absence=True), self.novedad(self.ana, D(2025, 4, 7), self.exa, absence=True)]
        self.comprobante(b[1], 'legajos/101/novedades/2025/c.pdf')
        sin = self.novedad(self.ana, D(2025, 5, 5), self.enf, absence=True)
        otra = self.novedad(self.luis, D(2025, 3, 4), self.enf, absence=True)           # otra persona: certificado aparte
        self.comprobante(otra, 'legajos/102/novedades/2025/d.pdf')
        cita = self.novedad(self.ana, D(2025, 6, 2), self.cita)
        self.comprobante(cita, 'legajos/101/novedades/2025/e.pdf')

        simulacion = certificados.armar_desde_novedades(aplicar=False)
        self.assertEqual((simulacion['certificados'], simulacion['sin_comprobante'], simulacion['archivos']), (3, 1, 4))
        self.assertEqual(AbsenceCertificate.objects.count(), 0)                         # la simulación no guarda nada

        r = certificados.armar_desde_novedades(aplicar=True)
        self.assertEqual((r['certificados'], r['archivos'], r['por_motivo']), (3, 4, {'ENFERMEDAD': 2, 'ESTUDIO': 1}))
        self.assertEqual(AbsenceCertificate.objects.count(), 3)
        c1 = AbsenceCertificate.objects.get(employee=self.ana, leave_type=self.enf)
        self.assertEqual((c1.start_date, c1.end_date, c1.reason, c1.observations), (D(2025, 3, 3), D(2025, 3, 5), 'ENFERMEDAD', 'gripe'))
        self.assertEqual(sorted(d.file.name for d in c1.documents.all()),
                         ['legajos/101/novedades/2025/a.pdf', 'legajos/101/novedades/2025/b.pdf'])
        self.assertEqual(c1.created_at.date(), D(2025, 3, 3))                           # «Cargado» = el día de la licencia
        c2 = AbsenceCertificate.objects.get(employee=self.ana, leave_type=self.exa)
        self.assertEqual((c2.start_date, c2.end_date), (D(2025, 4, 4), D(2025, 4, 7)))   # viernes a lunes: un solo certificado
        self.assertEqual(AttendanceRecord.objects.filter(certificate=c1).count(), 3)
        self.assertFalse(AttendanceRecord.objects.filter(certificate=c1, auto_generated=True).exists())
        for r_ in (sin, cita):
            r_.refresh_from_db()
            self.assertIsNone(r_.certificate)
        # los comprobantes originales siguen donde estaban
        self.assertEqual(AttendanceDocument.objects.count(), 5)
        # repetir no duplica
        self.assertEqual(certificados.armar_desde_novedades(aplicar=True)['certificados'], 0)
        self.assertEqual(AbsenceCertificate.objects.count(), 3)

    def test_armar_no_duplica_un_periodo_que_ya_tiene_certificado(self):
        a = self.novedad(self.ana, D(2025, 3, 3), self.enf, absence=True)
        self.comprobante(a, 'legajos/101/novedades/2025/a.pdf')
        AbsenceCertificate.objects.create(employee=self.ana, reason='OTRO', start_date=D(2025, 3, 1), end_date=D(2025, 3, 10))   # de LegLicencias
        r = certificados.armar_desde_novedades(aplicar=True)
        self.assertEqual((r['certificados'], r['ya_tenian_certificado']), (0, 1))
        self.assertEqual(AbsenceCertificate.objects.count(), 1)

    def test_borrar_un_certificado_armado_del_historial_deja_las_novedades(self):
        a = [self.novedad(self.ana, D(2025, 3, 3 + i), self.enf, absence=True) for i in range(2)]
        self.comprobante(a[0], 'legajos/101/novedades/2025/a.pdf')
        certificados.armar_desde_novedades(aplicar=True)
        AbsenceCertificate.objects.get().delete()
        self.assertEqual(AttendanceRecord.objects.count(), 2)                           # son del sistema anterior: no se borran
        self.assertEqual(AttendanceDocument.objects.count(), 1)

    def test_el_certificado_del_historial_comparte_el_archivo_sin_duplicarlo(self):
        a = self.novedad(self.ana, D(2025, 3, 3), self.enf, absence=True)
        self.comprobante(a, 'legajos/101/novedades/2025/a.pdf')
        certificados.armar_desde_novedades(aplicar=True)
        self.assertEqual(AbsenceCertificateDocument.objects.get().file.name, AttendanceDocument.objects.get().file.name)


# =========================================================================
# Pantallas
# =========================================================================
class PantallasTests(Base):
    """Pantallas de certificados (listado, alta, edición, borrado) y cómo se reflejan en el legajo y en novedades."""

    def form(self, **extra):
        """Datos POST de un certificado de enfermedad de Ana del 3 al 5/3/2025; `extra` los pisa."""
        datos = {'employee': self.ana.pk, 'leave_type': self.enf.pk, 'start_date': '2025-03-03', 'end_date': '2025-03-05',
                 'observations': 'gripe'}
        datos.update(extra)
        return datos

    def test_cargar_un_certificado_genera_las_novedades(self):
        r = self.c.post(reverse('absence_create'), {**self.form(), 'archivos': [pdf('a.pdf'), pdf('b.pdf')]}, follow=True)
        self.assertRedirects(r, reverse('attendance_list'))
        self.assertContains(r, '3 novedades nuevas')
        cert = AbsenceCertificate.objects.get()
        self.assertEqual((cert.reason, cert.leave_type, cert.documents.count()), ('ENFERMEDAD', self.enf, 2))
        self.assertEqual(len(self.fechas()), 3)

    def test_guardar_y_cargar_otro_conserva_persona_y_tipo(self):
        r = self.c.post(reverse('absence_create'), {**self.form(), 'otro': '1'})
        self.assertRedirects(r, f'{reverse("absence_create")}?employee_id={self.ana.pk}&tipo={self.enf.pk}', fetch_redirect_response=False)
        r = self.c.get(f'{reverse("absence_create")}?employee_id={self.ana.pk}&tipo={self.enf.pk}')
        self.assertContains(r, 'selected')

    def test_el_motivo_sale_del_tipo_de_licencia(self):
        self.c.post(reverse('absence_create'), self.form(leave_type=self.exa.pk))
        self.assertEqual(AbsenceCertificate.objects.get().reason, 'ESTUDIO')

    def test_solo_se_ofrecen_tipos_de_licencia(self):
        r = self.c.get(reverse('absence_create'))
        tipos = {t.name for t in r.context['form'].fields['leave_type'].queryset}
        self.assertEqual(tipos, {'Licencia por Enfermedad', 'Licencia por Examen'})
        r = self.c.post(reverse('absence_create'), self.form(leave_type=self.tarde.pk))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(AbsenceCertificate.objects.count(), 0)

    def test_archivo_invalido_no_deja_nada_a_medias(self):
        r = self.c.post(reverse('absence_create'), {**self.form(), 'archivos': SimpleUploadedFile('x.html', b'<script>')})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((AbsenceCertificate.objects.count(), AttendanceRecord.objects.count()), (0, 0))

    def test_conflicto_avisa_y_se_puede_reemplazar(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 4), leave_type=self.tarde, late_arrival=True)
        r = self.c.post(reverse('absence_create'), self.form())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'ya tiene otras novedades')
        self.assertContains(r, 'Llegada Tarde')
        self.assertEqual(AbsenceCertificate.objects.count(), 0)
        r = self.c.post(reverse('absence_create'), self.form(reemplazar='on'))
        self.assertRedirects(r, reverse('attendance_list'))
        self.assertEqual(AttendanceRecord.objects.get(date=D(2025, 3, 4)).leave_type, self.enf)

    def test_editar_corrige_las_novedades(self):
        self.c.post(reverse('absence_create'), {**self.form(), 'archivos': pdf('para-editar.pdf')})
        cert = AbsenceCertificate.objects.get()
        r = self.c.get(reverse('absence_update', args=[cert.pk]))
        self.assertContains(r, 'Editar certificado')
        self.assertContains(r, 'para-editar')
        r = self.c.post(reverse('absence_update', args=[cert.pk]), self.form(end_date='2025-03-04'), follow=True)
        self.assertContains(r, '1 quitada')
        self.assertEqual(self.fechas(), [D(2025, 3, 3), D(2025, 3, 4)])
        # quitar el archivo
        doc = cert.documents.get()
        self.c.post(reverse('absence_update', args=[cert.pk]), {**self.form(end_date='2025-03-04'), 'quitar': doc.pk})
        self.assertEqual(cert.documents.count(), 0)

    def test_al_editar_no_se_puede_cambiar_la_persona(self):
        self.c.post(reverse('absence_create'), self.form())
        cert = AbsenceCertificate.objects.get()
        self.assertTrue(self.c.get(reverse('absence_update', args=[cert.pk])).context['form'].fields['employee'].disabled)
        self.c.post(reverse('absence_update', args=[cert.pk]), self.form(employee=self.luis.pk))          # se ignora la persona nueva
        cert.refresh_from_db()
        self.assertEqual(cert.employee, self.ana)
        self.assertEqual((len(self.fechas(self.ana)), len(self.fechas(self.luis))), (3, 0))

    def test_licencia_que_cruza_de_anio_muestra_cuantos_dias_son_de_cada_anio(self):
        c = self.cert(desde=D(2025, 12, 29), hasta=D(2026, 1, 2))
        certificados.sincronizar(c)
        r = self.c.get(reverse('employee_section', args=[self.ana.pk, 'asistencia']) + '?anio=2026')
        self.assertContains(r, '2 de 5 días')
        r = self.c.get(reverse('employee_section', args=[self.ana.pk, 'asistencia']) + '?anio=2025')
        self.assertContains(r, '3 de 5 días')

    def test_borrar_pide_confirmacion_y_limpia(self):
        self.c.post(reverse('absence_create'), self.form())
        cert = AbsenceCertificate.objects.get()
        r = self.c.get(reverse('absence_delete', args=[cert.pk]))
        self.assertContains(r, '3 novedades')
        self.assertEqual(AbsenceCertificate.objects.count(), 1)             # un GET no borra
        r = self.c.post(reverse('absence_delete', args=[cert.pk]), follow=True)
        self.assertContains(r, 'junto con 3 novedades')
        self.assertEqual((AbsenceCertificate.objects.count(), AttendanceRecord.objects.count()), (0, 0))

    def test_hay_que_iniciar_sesion(self):
        anonimo = Client()
        for nombre, args in (('absence_create', []), ('absence_update', [1]), ('absence_delete', [1]), ('attendance_load', []),
                             ('attendance_load_row', [])):
            self.assertEqual(anonimo.get(reverse(nombre, args=args)).status_code, 302, nombre)
        self.assertEqual(anonimo.post(reverse('attendance_load_row'), {}).status_code, 302)

    def test_el_listado_muestra_tipo_y_filtra_los_que_no_tienen_archivo(self):
        c1 = self.cert()
        c2 = self.cert(desde=D(2025, 4, 1), hasta=D(2025, 4, 1))
        AbsenceCertificateDocument.objects.create(certificate=c1, file='legajos/101/licencias/a.pdf')
        r = self.c.get(reverse('attendance_list'))
        self.assertContains(r, 'Licencia por Enfermedad')
        self.assertEqual([f['cert'].pk for f in r.context['page']], [c2.pk, c1.pk])          # lo más reciente arriba
        r = self.c.get(reverse('attendance_list') + '?cond=sin_archivos')
        self.assertEqual([f['cert'].pk for f in r.context['page']], [c2.pk])

    def test_la_ficha_muestra_la_licencia_agrupada_con_su_certificado(self):
        c = self.cert(desde=D(2025, 3, 3), hasta=D(2025, 3, 7))
        certificados.sincronizar(c)
        AbsenceCertificateDocument.objects.create(certificate=c, file='legajos/101/licencias/cert-gripe.pdf')
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 20), leave_type=self.tarde, late_arrival=True, comments='46 min')
        url = reverse('employee_section', args=[self.ana.pk, 'asistencia'])
        r = self.c.get(url + '?anio=2025')
        filas = list(r.context['page'])
        self.assertEqual(len(filas), 2)                                  # la licencia (5 días) y la llegada tarde
        lic = next(f for f in filas if f['certificado'])
        self.assertEqual((lic['n'], lic['inicio'], lic['fin']), (5, D(2025, 3, 3), D(2025, 3, 7)))
        self.assertContains(r, '5 días')
        self.assertContains(r, 'cert-gripe.pdf')                         # el archivo del certificado se ve en la ficha
        self.assertEqual(r.context['cifras']['total'], 6)                # las cifras siguen contando días
        r = self.c.get(url + '?anio=2025&vista=dia')
        self.assertEqual(r.context['page'].paginator.count, 6)
        self.assertContains(r, 'cert-gripe.pdf')

    def test_la_ficha_agrupa_dias_seguidos_de_ausencia_sin_certificado(self):
        for i in range(3):
            AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 1, 6 + i), leave_type=self.vacas, absence=True)
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 1, 10), leave_type=self.cita, early_departure=True)
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 1, 13), leave_type=self.cita, early_departure=True)   # no se juntan
        r = self.c.get(reverse('employee_section', args=[self.ana.pk, 'asistencia']))
        filas = list(r.context['page'])
        self.assertEqual(sorted(f['n'] for f in filas), [1, 1, 3])

    def test_novedades_generales_muestran_y_filtran_por_comprobante_del_certificado(self):
        c = self.cert()
        certificados.sincronizar(c)
        AbsenceCertificateDocument.objects.create(certificate=c, file='legajos/101/licencias/x.pdf')
        AttendanceRecord.objects.create(employee=self.luis, date=D(2025, 3, 4), leave_type=self.tarde)
        r = self.c.get(reverse('attendance_list') + '?cond=comprobante')
        self.assertEqual((r.context['page'].paginator.count, r.context['n_dias']), (1, 3))      # una ausencia de 3 días
        self.assertContains(r, 'x.pdf')
        csv = b''.join(self.c.get(reverse('attendance_list') + '?formato=csv').streaming_content).decode('utf-8-sig')
        self.assertEqual(csv.count('\n'), 5)       # encabezado + 4 novedades
        fila_licencia = [linea for linea in csv.splitlines() if 'Licencia por Enfermedad' in linea][0]
        self.assertTrue(fila_licencia.rstrip().endswith(';1'), fila_licencia)         # cuenta el archivo del certificado

    def test_el_importador_csv_de_ausencias_tambien_genera_novedades(self):
        from . import importer
        from .models import ImportJob
        job = ImportJob(kind='absences', delimiter=';', mapping={'employee_leg': 'Legajo', 'reason': 'Motivo', 'start_date': 'Desde',
                                                                  'end_date': 'Hasta'},
                        content='Legajo;Motivo;Desde;Hasta\r\n101;Enfermedad;03/03/2025;05/03/2025\r\n', options={})
        importer.aplicar(job)
        cert = AbsenceCertificate.objects.get()
        self.assertEqual(cert.leave_type, self.enf)
        self.assertEqual(len(self.fechas()), 3)


# =========================================================================
# Carga rápida
# =========================================================================
class CargaRapidaTests(Base):
    """Pantalla de carga rápida de novedades: cada fila se manda sola (POST) y la respuesta es un JSON con `ok` y un mensaje."""

    def fila(self, **extra):
        """Manda una fila de carga (por defecto, llegada tarde de Ana el 27/8/2025) y devuelve la respuesta ya decodificada."""
        datos = {'persona': '101', 'tipo': self.tarde.pk, 'desde': '2025-08-27', 'hasta': '', 'comentario': '46 min'}
        datos.update(extra)
        return self.c.post(reverse('attendance_load_row'), datos).json()

    def test_la_pantalla_trae_personas_y_tipos(self):
        r = self.c.get(reverse('attendance_load'))
        self.assertContains(r, '101 · Pérez, Ana')
        self.assertContains(r, 'Licencias con certificado')
        self.assertContains(r, 'Llegada Tarde')

    def test_llegada_tarde_con_comentario(self):
        d = self.fila()
        self.assertTrue(d['ok'], d)
        self.assertIn('1 novedad cargada', d['mensaje'])
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.employee, r.date, r.leave_type, r.late_arrival, r.absence, r.comments),
                         (self.ana, D(2025, 8, 27), self.tarde, True, False, '46 min'))
        self.assertIn('/employee/', d['url'])

    def test_se_reconoce_a_la_persona_de_varias_formas(self):
        for texto in ('101', ' 101 ', '101 · Pérez, Ana', '101 · Pérez, Ana (baja)', 'Gómez Luis', 'luis', '30111222'):
            AttendanceRecord.objects.all().delete()
            d = self.fila(persona=texto)
            self.assertTrue(d['ok'], (texto, d))
        self.assertEqual(self.fila(persona='999')['error'][:24], 'No encontré el legajo «9')
        self.assertIn('varias personas', self.fila(persona='z')['error'])          # «z» está en Pérez y en Gómez
        self.assertEqual(self.fila(persona='')['error'], 'Falta la persona.')

    def test_legajo_de_un_ingreso_anterior_reconoce_a_la_persona(self):
        EmploymentPeriod.objects.create(employee=self.luis, employee_leg='55', hire_date=D(2018, 1, 1))
        self.assertTrue(self.fila(persona='55')['ok'])
        self.assertEqual(AttendanceRecord.objects.get().employee, self.luis)

    def test_sin_legajo_se_elige_por_el_nombre_de_la_lista(self):
        Employee.objects.create(first_name='Eva', last_name='Soto', email='eva@x.com', hire_date=D(2022, 1, 1))
        d = self.fila(persona='S/N · Soto, Eva')
        self.assertTrue(d['ok'], d)

    def test_licencia_con_escaneo_crea_certificado_y_novedades(self):
        datos = {'persona': '101', 'tipo': self.enf.pk, 'desde': '2025-03-03', 'hasta': '2025-03-05', 'comentario': 'gripe',
                 'archivos': [pdf('p1.pdf'), pdf('p2.pdf')]}
        d = self.c.post(reverse('attendance_load_row'), datos).json()
        self.assertTrue(d['ok'], d)
        self.assertIn('Certificado cargado (2 archivos)', d['mensaje'])
        cert = AbsenceCertificate.objects.get()
        self.assertEqual((cert.leave_type, cert.documents.count(), cert.observations), (self.enf, 2, 'gripe'))
        self.assertEqual(len(self.fechas()), 3)

    def test_cargar_de_nuevo_el_mismo_certificado_suma_archivos_y_no_duplica(self):
        datos = {'persona': '101', 'tipo': self.enf.pk, 'desde': '2025-03-03', 'hasta': '2025-03-05'}
        self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': pdf('p1.pdf')})
        d = self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': pdf('p2.pdf')}).json()
        self.assertTrue(d['ok'], d)
        self.assertIn('Archivos agregados', d['mensaje'])
        self.assertEqual((AbsenceCertificate.objects.count(), AbsenceCertificateDocument.objects.count()), (1, 2))
        d = self.c.post(reverse('attendance_load_row'), datos).json()            # sin archivos: no hace nada
        self.assertEqual(d['mensaje'], 'Ya estaba cargado.')

    def test_novedad_suelta_con_comprobante(self):
        d = self.c.post(reverse('attendance_load_row'), {'persona': '101', 'tipo': self.cita.pk, 'desde': '2025-05-06',
                                                         'archivos': pdf('turno.pdf')}).json()
        self.assertTrue(d['ok'], d)
        doc = AttendanceDocument.objects.get()
        self.assertEqual((doc.record, doc.employee, doc.original_name), (AttendanceRecord.objects.get(), self.ana, 'turno.pdf'))
        self.assertIn('legajos/101/novedades/2025/', doc.file.name)

    def test_periodo_de_vacaciones_carga_solo_dias_habiles(self):
        d = self.fila(tipo=self.vacas.pk, desde='2025-01-02', hasta='2025-01-08', comentario='')      # jueves a miércoles
        self.assertTrue(d['ok'], d)
        self.assertEqual(self.fechas(), [D(2025, 1, 2), D(2025, 1, 3), D(2025, 1, 6), D(2025, 1, 7), D(2025, 1, 8)])
        self.assertTrue(all(r.absence for r in AttendanceRecord.objects.all()))

    def test_fechas_en_formato_argentino(self):
        self.assertTrue(self.fila(desde='27/08/2025')['ok'])
        self.assertEqual(AttendanceRecord.objects.get().date, D(2025, 8, 27))

    def test_errores_de_la_fila(self):
        self.assertEqual(self.fila(tipo='')['error'], 'Elegí el tipo de novedad.')
        self.assertIn('Falta la fecha', self.fila(desde='')['error'])
        self.assertIn('no es válida', self.fila(desde='31/02/2025')['error'])
        self.assertIn('anterior', self.fila(desde='2025-08-27', hasta='2025-08-20')['error'])
        self.assertIn('demasiado largo', self.fila(desde='2020-01-01', hasta='2025-01-01')['error'])
        self.assertIn('no existe', self.fila(tipo=99999)['error'])
        self.assertEqual(AttendanceRecord.objects.count(), 0)

    def test_tipo_dado_de_baja_no_se_puede_usar(self):
        self.tarde.active = False
        self.tarde.save()
        self.assertIn('no existe o ya no está en uso', self.fila()['error'])

    def test_archivo_invalido_no_deja_nada(self):
        d = self.c.post(reverse('attendance_load_row'), {'persona': '101', 'tipo': self.enf.pk, 'desde': '2025-03-03',
                                                         'archivos': SimpleUploadedFile('x.html', b'<script>')}).json()
        self.assertFalse(d['ok'])
        self.assertIn('x.html', d['error'])
        self.assertEqual((AbsenceCertificate.objects.count(), AttendanceRecord.objects.count(), AbsenceCertificateDocument.objects.count()),
                         (0, 0, 0))
        d = self.c.post(reverse('attendance_load_row'), {'persona': '101', 'tipo': self.cita.pk, 'desde': '2025-03-03',
                                                         'archivos': SimpleUploadedFile('x.exe', b'MZ')}).json()
        self.assertFalse(d['ok'])
        self.assertEqual((AttendanceRecord.objects.count(), AttendanceDocument.objects.count()), (0, 0))

    def test_conflicto_pide_reemplazar(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 4), leave_type=self.tarde, late_arrival=True)
        datos = {'persona': '101', 'tipo': self.enf.pk, 'desde': '2025-03-03', 'hasta': '2025-03-05', 'archivos': pdf()}
        d = self.c.post(reverse('attendance_load_row'), datos).json()
        self.assertFalse(d['ok'])
        self.assertTrue(d['conflicto'])
        self.assertIn('Llegada Tarde', d['error'])
        self.assertEqual((AbsenceCertificate.objects.count(), AttendanceRecord.objects.count()), (0, 1))
        d = self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': pdf(), 'reemplazar': '1'}).json()
        self.assertTrue(d['ok'], d)
        self.assertEqual(AttendanceRecord.objects.get(date=D(2025, 3, 4)).leave_type, self.enf)

    def test_novedad_suelta_en_conflicto_y_reemplazo(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 8, 27), leave_type=self.cita, early_departure=True)
        self.assertTrue(self.fila()['conflicto'])
        self.assertTrue(self.fila(reemplazar='1')['ok'])
        r = AttendanceRecord.objects.get()
        self.assertEqual((r.leave_type, r.late_arrival, r.early_departure), (self.tarde, True, False))

    def test_la_misma_novedad_dos_veces_no_se_duplica(self):
        self.assertTrue(self.fila()['ok'])
        self.assertEqual(self.fila()['mensaje'], 'Ya estaba cargada.')
        self.assertEqual(AttendanceRecord.objects.count(), 1)

    def test_demasiados_archivos(self):
        d = self.c.post(reverse('attendance_load_row'), {'persona': '101', 'tipo': self.cita.pk, 'desde': '2025-03-03',
                                                         'archivos': [pdf(f'{i}.pdf') for i in range(11)]}).json()
        self.assertIn('demasiados', d['error'])

    def test_un_legajo_mal_tipeado_no_cae_en_otra_persona(self):
        # Un legajo parcial («49», «104») no debe resolverse a otra persona (1049): solo la búsqueda por nombre es aproximada.
        Employee.objects.create(first_name='Eva', last_name='Soto', email='eva@x.com', employee_leg='1049', hire_date=D(2022, 1, 1))
        for texto in ('49', '104', '1', '10'):
            d = self.fila(persona=texto)
            self.assertFalse(d['ok'], texto)
            self.assertIn('No encontré el legajo', d['error'])
        self.assertEqual(AttendanceRecord.objects.count(), 0)
        self.assertTrue(self.fila(persona='1049')['ok'])
        self.assertTrue(self.fila(persona='Soto', desde='2025-08-28')['ok'])         # por nombre sí se busca parecido

    def test_reintentar_la_misma_fila_con_archivo_no_duplica_el_comprobante(self):
        datos = {'persona': '101', 'tipo': self.cita.pk, 'desde': '2025-05-06'}
        self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': pdf('turno-reintento.pdf')})
        d = self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': pdf('turno-reintento.pdf')}).json()
        self.assertTrue(d['ok'], d)
        self.assertEqual(d['mensaje'], 'Ya estaba cargada.')
        self.assertEqual(AttendanceDocument.objects.count(), 1)
        # y con un certificado
        datos = {'persona': '101', 'tipo': self.enf.pk, 'desde': '2025-03-03', 'hasta': '2025-03-05'}
        self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': pdf('cert-reintento.pdf')})
        d = self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': pdf('cert-reintento.pdf')}).json()
        self.assertEqual(d['mensaje'], 'Ya estaba cargado.')
        self.assertEqual(AbsenceCertificateDocument.objects.count(), 1)
        # otro archivo distinto sí se suma
        d = self.c.post(reverse('attendance_load_row'), {**datos, 'archivos': SimpleUploadedFile('otra-hoja.pdf', b'%PDF-1.4 otra hoja')}).json()
        self.assertIn('Archivos agregados', d['mensaje'])
        self.assertEqual(AbsenceCertificateDocument.objects.count(), 2)

    def test_un_archivo_malo_entre_varios_no_deja_ninguno_en_el_disco(self):
        # Se valida todo antes de guardar: si un archivo está mal no queda el bueno huérfano en la carpeta.
        import os
        carpeta = os.path.join(MEDIA, 'legajos', '101', 'licencias')
        antes = set(os.listdir(carpeta)) if os.path.isdir(carpeta) else set()
        d = self.c.post(reverse('attendance_load_row'), {'persona': '101', 'tipo': self.enf.pk, 'desde': '2025-03-03',
                                                         'archivos': [pdf('bueno-1.pdf'), SimpleUploadedFile('malo.html', b'<b>')]}).json()
        self.assertFalse(d['ok'])
        despues = set(os.listdir(carpeta)) if os.path.isdir(carpeta) else set()
        self.assertEqual(antes, despues)

    def test_dos_personas_cargando_a_la_vez_no_da_error_500(self):
        # Simula la carrera de dos cargas simultáneas (la segunda choca con el unique): debe avisar «probá de nuevo», no dar 500.
        from unittest import mock
        from django.db import IntegrityError
        with mock.patch('employees.certificados.registrar', side_effect=IntegrityError('UNIQUE constraint failed')):
            r = self.c.post(reverse('attendance_load_row'), {'persona': '101', 'tipo': self.tarde.pk, 'desde': '2025-08-27'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('probá de nuevo', r.json()['error'])

    def test_solo_post(self):
        self.assertEqual(self.c.get(reverse('attendance_load_row')).status_code, 405)
