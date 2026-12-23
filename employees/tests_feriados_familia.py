"""Pruebas de los feriados (modelo, comando de carga, días hábiles de los certificados, no regresión de lo ya armado)
y de la edición de familiares en la pantalla del legajo. Todos los datos son inventados.

Feriados: un feriado activo no cuenta como día hábil al armar las novedades de un certificado (`certificados.dias_del_periodo`)
ni corta un período de vacaciones en la ficha. La regla de «no regresión» es que cargar feriados nuevos NO cambia lo que
ya estaba guardado: solo afecta a lo que se cargue después. Se prueba también el comando `cargar_feriados`.
Familia: el grupo familiar se edita desde el mismo formulario del legajo (alta, cambio y baja en una sola operación) y la
columna «a cargo en la prepaga» es un dato reservado.

Correr:  DEBUG=True python manage.py test employees.tests_feriados_familia
"""
import datetime
import os
import shutil
import tempfile
import unittest
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import Permission, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import certificados
from .models import (AbsenceCertificate, AttendanceDocument, AttendanceRecord, Employee, FamilyMember, Holiday, LeaveType)

D = datetime.date


def referencia_sin_feriados(desde, hasta):
    """Cómo se calculaban los días hábiles antes de los feriados (para comprobar que sin feriados da exactamente lo mismo)."""
    if hasta < desde:
        return []
    dias = [desde + datetime.timedelta(days=i) for i in range((hasta - desde).days + 1)]
    return [d for d in dias if d.weekday() < 5] or dias


class BaseFeriados(TestCase):
    """Una persona, un tipo de licencia con certificado (enfermedad), vacaciones y un usuario con sesión iniciada."""

    @classmethod
    def setUpTestData(cls):
        cls.ana = Employee.objects.create(first_name='Ana', last_name='Pérez', email='ana@x.com', employee_leg='101',
                                          hire_date=D(2022, 3, 1), dni='30111222')
        cls.enf = LeaveType.objects.create(name='Licencia por Enfermedad', code=5, certificate_reason='ENFERMEDAD',
                                           marks_absence=True)
        cls.vacas = LeaveType.objects.create(name='Vacaciones', code=1, marks_absence=True)
        cls.user = User.objects.create_user('flor', password='x')

    def setUp(self):
        self.c = Client()
        self.c.force_login(self.user)

    def cert(self, desde, hasta, tipo=None):
        """Crea un certificado de Ana (por defecto de enfermedad) sin generar sus novedades."""
        tipo = tipo or self.enf
        return AbsenceCertificate.objects.create(employee=self.ana, reason=tipo.certificate_reason, leave_type=tipo,
                                                 start_date=desde, end_date=hasta)

    def fechas(self):
        """Las fechas de las novedades de Ana, en orden."""
        return [r.date for r in AttendanceRecord.objects.filter(employee=self.ana).order_by('date')]

    def huella(self):
        """Foto de todas las novedades y certificados: sirve para comprobar que algo NO cambió nada."""
        return (sorted(AttendanceRecord.objects.values_list('pk', 'employee_id', 'date', 'leave_type_id', 'certificate_id',
                                                            'auto_generated', 'absence', 'comments')),
                sorted(AbsenceCertificate.objects.values_list('pk', 'employee_id', 'start_date', 'end_date', 'leave_type_id')))


# =========================================================================
# Modelo y comando
# =========================================================================
class FeriadoModeloYComandoTests(BaseFeriados):
    """El modelo `Holiday` (fecha única) y el comando `cargar_feriados` (idempotente, con simulación y validaciones)."""

    def csv(self, texto, codificacion='utf-8'):
        """Escribe `texto` en un archivo temporal (con esa codificación) y devuelve su ruta."""
        carpeta = tempfile.mkdtemp(prefix='rrhh-fer-')
        self.addCleanup(shutil.rmtree, carpeta, True)
        ruta = os.path.join(carpeta, 'feriados.csv')
        with open(ruta, 'wb') as f:
            f.write(texto.encode(codificacion))
        return ruta

    def cargar(self, ruta, *args):
        """Corre el comando `cargar_feriados` sobre ese archivo y devuelve lo que imprimió."""
        salida = StringIO()
        call_command('cargar_feriados', ruta, *args, stdout=salida)
        return salida.getvalue()

    def test_la_fecha_es_unica(self):
        Holiday.objects.create(date=D(2026, 5, 25), name='Revolución de Mayo')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Holiday.objects.create(date=D(2026, 5, 25), name='Otro')
        self.assertTrue(Holiday.objects.get().active)

    def test_comando_carga_y_es_idempotente(self):
        ruta = self.csv('Fecha;Nombre\n25/05/2026;Día de la Revolución de Mayo\n2026-07-09;Día de la Independencia\n')
        self.assertIn('2 nuevos', self.cargar(ruta))
        self.assertEqual(list(Holiday.objects.values_list('date', 'name')),
                         [(D(2026, 5, 25), 'Día de la Revolución de Mayo'), (D(2026, 7, 9), 'Día de la Independencia')])
        self.assertIn('0 nuevos, 0 con el nombre actualizado, 2 sin cambios', self.cargar(ruta))
        self.assertEqual(Holiday.objects.count(), 2)

    def test_comando_actualiza_el_nombre_y_respeta_activo(self):
        Holiday.objects.create(date=D(2026, 5, 25), name='Viejo', active=False)
        self.assertIn('1 con el nombre actualizado', self.cargar(self.csv('25/05/2026;Revolución de Mayo\n')))
        h = Holiday.objects.get()
        self.assertEqual((h.name, h.active), ('Revolución de Mayo', False))          # no reactiva lo que RRHH desactivó

    def test_comando_con_errores_no_guarda_nada(self):
        ruta = self.csv('25/05/2026;Bien\nmañana;Mal\n01/01/2026;\n')
        with self.assertRaises(CommandError) as e:
            self.cargar(ruta)
        self.assertIn('línea 2', str(e.exception))
        self.assertIn('línea 3', str(e.exception))
        self.assertEqual(Holiday.objects.count(), 0)

    def test_comando_fecha_repetida_con_otro_nombre(self):
        with self.assertRaises(CommandError):
            self.cargar(self.csv('25/05/2026;Uno\n25/05/2026;Dos\n'))

    def test_comando_simular_y_codificacion_de_excel(self):
        ruta = self.csv('Fecha;Nombre\n24/03/2026;Día de la Memoria\n', 'cp1252')
        self.assertIn('SIMULACIÓN', self.cargar(ruta, '--simular'))
        self.assertEqual(Holiday.objects.count(), 0)
        self.cargar(ruta)
        self.assertEqual(Holiday.objects.get().name, 'Día de la Memoria')

    def test_comando_archivo_inexistente(self):
        with self.assertRaises(CommandError):
            self.cargar(os.path.join(tempfile.gettempdir(), 'no-existe-feriados.csv'))

    @unittest.skipUnless(os.path.exists(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'ejemplos',
                                                     'feriados_ejemplo.csv')),
                         'falta la carpeta ejemplos/ (la imagen de Docker no la incluye)')
    def test_el_ejemplo_del_repositorio_se_carga(self):
        ruta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'ejemplos', 'feriados_ejemplo.csv')
        self.cargar(ruta)
        self.assertGreaterEqual(Holiday.objects.count(), 8)

    def test_el_administrador_lo_registra(self):
        from django.contrib import admin
        self.assertIn(Holiday, admin.site._registry)


# =========================================================================
# Días hábiles
# =========================================================================
class DiasHabilesTests(BaseFeriados):
    """`dias_del_periodo` y `son_consecutivos`: cómo los feriados cambian los días hábiles y la agrupación de la ficha."""

    def test_sin_feriados_es_identico_a_antes(self):
        for desde, hasta in ((D(2025, 3, 3), D(2025, 3, 5)), (D(2025, 3, 6), D(2025, 3, 11)), (D(2025, 3, 8), D(2025, 3, 9)),
                             (D(2025, 3, 8), D(2025, 3, 8)), (D(2025, 12, 29), D(2026, 1, 5)), (D(2025, 3, 5), D(2025, 3, 5)),
                             (D(2025, 3, 5), D(2025, 3, 1))):
            self.assertEqual(certificados.dias_del_periodo(desde, hasta), referencia_sin_feriados(desde, hasta), (desde, hasta))

    def test_un_feriado_en_el_medio_se_descuenta(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        self.assertEqual(certificados.dias_del_periodo(D(2025, 3, 3), D(2025, 3, 7)),
                         [D(2025, 3, 3), D(2025, 3, 4), D(2025, 3, 6), D(2025, 3, 7)])

    def test_feriado_inactivo_no_cuenta(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado', active=False)
        self.assertEqual(len(certificados.dias_del_periodo(D(2025, 3, 3), D(2025, 3, 7))), 5)

    def test_feriado_en_fin_de_semana_no_cambia_nada(self):
        Holiday.objects.create(date=D(2025, 3, 8), name='Sábado')
        self.assertEqual(certificados.dias_del_periodo(D(2025, 3, 3), D(2025, 3, 9)), referencia_sin_feriados(D(2025, 3, 3), D(2025, 3, 9)))

    def test_periodo_solo_de_feriados_no_tiene_dias_habiles(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        self.assertEqual(certificados.dias_del_periodo(D(2025, 3, 5), D(2025, 3, 5)), [])
        # fin de semana solo: se toma completo, como siempre
        self.assertEqual(certificados.dias_del_periodo(D(2025, 3, 8), D(2025, 3, 9)), [D(2025, 3, 8), D(2025, 3, 9)])

    def test_se_puede_pasar_el_conjunto_ya_consultado(self):
        with self.assertNumQueries(0):
            dias = certificados.dias_del_periodo(D(2025, 3, 3), D(2025, 3, 7), {D(2025, 3, 3)})
        self.assertEqual(len(dias), 4)

    def test_son_consecutivos_con_feriados(self):
        jueves, martes = D(2025, 3, 6), D(2025, 3, 11)                  # viernes 7 y lunes 10 en el medio (más el fin de semana)
        self.assertFalse(certificados.son_consecutivos(jueves, martes))
        self.assertFalse(certificados.son_consecutivos(jueves, martes, {D(2025, 3, 7)}))
        self.assertTrue(certificados.son_consecutivos(jueves, martes, {D(2025, 3, 7), D(2025, 3, 10)}))
        # lo de siempre
        self.assertTrue(certificados.son_consecutivos(D(2025, 3, 7), D(2025, 3, 10)))
        self.assertTrue(certificados.son_consecutivos(D(2025, 3, 3), D(2025, 3, 4)))
        self.assertFalse(certificados.son_consecutivos(D(2025, 3, 4), D(2025, 3, 3)))

    def test_vacaciones_con_feriados_en_el_medio_se_muestran_agrupadas(self):
        for dia in (D(2025, 3, 6), D(2025, 3, 11)):
            AttendanceRecord.objects.create(employee=self.ana, date=dia, leave_type=self.vacas, absence=True)
        url = reverse('employee_section', args=[self.ana.pk, 'asistencia']) + '?anio=2025'
        self.assertEqual(len(self.c.get(url).context['page']), 2)
        Holiday.objects.create(date=D(2025, 3, 7), name='Puente')
        Holiday.objects.create(date=D(2025, 3, 10), name='Feriado')
        self.assertEqual(len(self.c.get(url).context['page']), 1)

    def test_la_pantalla_de_asistencia_muestra_los_feriados_del_anio(self):
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 3), leave_type=self.vacas, absence=True)
        Holiday.objects.create(date=D(2025, 5, 1), name='Día del Trabajador')
        Holiday.objects.create(date=D(2025, 5, 2), name='Puente inactivo', active=False)
        Holiday.objects.create(date=D(2024, 12, 25), name='Navidad 2024')
        r = self.c.get(reverse('employee_section', args=[self.ana.pk, 'asistencia']) + '?anio=2025')
        self.assertContains(r, 'Día del Trabajador')
        self.assertNotContains(r, 'Puente inactivo')
        self.assertNotContains(r, 'Navidad 2024')


# =========================================================================
# Certificados nuevos y editados
# =========================================================================
class CertificadosYFeriadosTests(BaseFeriados):
    """Los feriados al cargar o editar certificados, y que cargarlos después no altere lo ya guardado."""

    def form(self, **extra):
        """Datos de un certificado de enfermedad de Ana del 03 al 07/03/2025; `extra` pisa campos."""
        datos = {'employee': self.ana.pk, 'leave_type': self.enf.pk, 'start_date': '2025-03-03', 'end_date': '2025-03-07',
                 'observations': ''}
        datos.update(extra)
        return datos

    def test_un_certificado_nuevo_no_genera_novedad_en_el_feriado(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        self.c.post(reverse('absence_create'), self.form())
        self.assertEqual(self.fechas(), [D(2025, 3, 3), D(2025, 3, 4), D(2025, 3, 6), D(2025, 3, 7)])

    def test_un_certificado_de_un_solo_dia_feriado_no_genera_novedades(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        self.c.post(reverse('absence_create'), self.form(start_date='2025-03-05', end_date='2025-03-05'))
        self.assertEqual(AbsenceCertificate.objects.count(), 1)
        self.assertEqual(self.fechas(), [])

    def test_la_carga_rapida_tambien_lo_respeta(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        texto = certificados.registrar(self.ana, self.enf, D(2025, 3, 3), D(2025, 3, 5))
        self.assertEqual(self.fechas(), [D(2025, 3, 3), D(2025, 3, 4)])
        self.assertEqual(texto, 'Certificado cargado.')
        texto = certificados.registrar(self.ana, self.enf, D(2025, 3, 5), D(2025, 3, 5))
        self.assertIn('Cae en feriados', texto)

    def test_el_choque_ignora_los_feriados(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 3, 5), leave_type=self.vacas, absence=True)
        r = self.c.post(reverse('absence_create'), self.form())
        self.assertEqual(r.status_code, 302)            # la novedad del feriado no es un choque: el certificado no la pisa
        self.assertEqual(AttendanceRecord.objects.get(date=D(2025, 3, 5)).leave_type, self.vacas)

    def test_cargar_feriados_no_cambia_nada_de_lo_ya_guardado(self):
        # un certificado generado antes de cargar feriados, otro "histórico" (novedades viejas enlazadas) y novedades sueltas
        nuevo = self.cert(D(2025, 3, 3), D(2025, 3, 7))
        certificados.sincronizar(nuevo)
        viejas = [AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 4, 1 + i), leave_type=self.enf, absence=True)
                  for i in range(5)]
        AttendanceDocument.objects.create(employee=self.ana, record=viejas[0], date=viejas[0].date, order=1,
                                          file='legajos/101/novedades/2025/a.pdf', original_name='a.pdf')
        resumen = certificados.armar_desde_novedades(aplicar=True)
        self.assertEqual(resumen['certificados'], 1)
        antes = self.huella()
        self.assertEqual(len(antes[0]), 10)
        # se cargan feriados que caen justo en los días de ambos certificados (a mano y con el comando)
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        Holiday.objects.create(date=D(2025, 4, 3), name='Feriado 2')
        carpeta = tempfile.mkdtemp(prefix='rrhh-fer-')
        self.addCleanup(shutil.rmtree, carpeta, True)
        ruta = os.path.join(carpeta, 'f.csv')
        with open(ruta, 'w', encoding='utf-8') as f:
            f.write('04/04/2025;Feriado 3\n')
        call_command('cargar_feriados', ruta, stdout=StringIO())
        self.assertEqual(self.huella(), antes)
        # ver las pantallas tampoco recalcula nada
        for seccion in ('asistencia', 'licencias'):
            self.c.get(reverse('employee_section', args=[self.ana.pk, seccion]) + '?anio=2025')
        self.c.get(reverse('attendance_list'))
        self.assertEqual(self.huella(), antes)
        # repetir el armado del historial tampoco cambia nada
        certificados.armar_desde_novedades(aplicar=True)
        self.assertEqual(self.huella(), antes)

    def test_editar_un_certificado_historico_conserva_sus_novedades_aunque_haya_feriados(self):
        # novedades del sistema anterior (no generadas) enlazadas a un certificado, como las dejó armar_certificados
        viejas = [AttendanceRecord.objects.create(employee=self.ana, date=D(2025, 4, 1 + i), leave_type=self.enf, absence=True)
                  for i in range(5)]
        AttendanceDocument.objects.create(employee=self.ana, record=viejas[0], date=viejas[0].date, order=1,
                                          file='legajos/101/novedades/2025/a.pdf', original_name='a.pdf')
        certificados.armar_desde_novedades(aplicar=True)
        cert = AbsenceCertificate.objects.get()
        antes = self.huella()
        Holiday.objects.create(date=D(2025, 4, 3), name='Feriado')
        # alguien lo edita (por ejemplo, agrega una observación): se recalcula ese certificado, no los demás
        r = self.c.post(reverse('absence_update', args=[cert.pk]), self.form(
            start_date='2025-04-01', end_date='2025-04-05', observations='corregido'))
        self.assertEqual(r.status_code, 302)
        despues = self.huella()
        self.assertEqual(despues[0], antes[0])                 # las 5 novedades del sistema anterior siguen, enlazadas
        self.assertEqual(self.fechas(), [D(2025, 4, d) for d in range(1, 6)])

    def test_editar_un_certificado_nuevo_si_aplica_los_feriados(self):
        cert = self.cert(D(2025, 3, 3), D(2025, 3, 7))
        certificados.sincronizar(cert)
        self.assertEqual(len(self.fechas()), 5)
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        self.assertEqual(len(self.fechas()), 5)                # cargar el feriado solo no toca nada
        r = self.c.post(reverse('absence_update', args=[cert.pk]), self.form(observations='editado'), follow=True)
        self.assertContains(r, '1 quitada')
        self.assertEqual(self.fechas(), [D(2025, 3, 3), D(2025, 3, 4), D(2025, 3, 6), D(2025, 3, 7)])

    def test_borrar_feriados_no_toca_certificados(self):
        h = Holiday.objects.create(date=D(2025, 3, 5), name='Feriado')
        certificados.sincronizar(self.cert(D(2025, 3, 3), D(2025, 3, 7)))
        antes = self.huella()
        h.delete()
        self.assertEqual(self.huella(), antes)


# =========================================================================
# Grupo familiar editable en la pantalla del legajo
# =========================================================================
def _usuario(nombre, *permisos):
    """Usuario con solo esos permisos (por `codename`)."""
    u = User.objects.create_user(nombre, password='x')
    for codigo in permisos:
        u.user_permissions.add(Permission.objects.get(codename=codigo))
    return u


class FamiliaTests(TestCase):
    """Edición del grupo familiar dentro del formulario del legajo (formset `family`): validación, permisos y datos de control."""

    @classmethod
    def setUpTestData(cls):
        cls.lector = _usuario('lector')
        cls.reservado = _usuario('reservado', 'view_sensitive')
        cls.eva = Employee.objects.create(first_name='Eva', last_name='Soto', email='eva@x.com', employee_leg='201',
                                          dni='30999888', hire_date=D(2022, 3, 1))
        cls.hijo = FamilyMember.objects.create(employee=cls.eva, order=1, full_name='Soto Hijo', relationship='Hijo/a',
                                               birth_date=D(2015, 1, 1), alive=True, anses=True, in_health_plan=True)
        cls.pareja = FamilyMember.objects.create(employee=cls.eva, order=2, full_name='Pérez Pareja', relationship='Cónyuge',
                                                 in_health_plan=False)

    def cliente(self, user):
        """Cliente de pruebas con la sesión de `user` ya iniciada."""
        c = Client()
        c.force_login(user)
        return c

    def url(self):
        """Dirección de la edición del legajo de Eva."""
        return reverse('employee_update', args=[self.eva.pk])

    def datos(self, filas=None, extra=0, **otros):
        """POST completo del formulario del legajo con el grupo familiar. `filas` = lista de dicts (None = los dos actuales)."""
        if filas is None:
            filas = [{'id': self.hijo.pk, 'full_name': 'Soto Hijo', 'relationship': 'Hijo/a', 'birth_date': '2015-01-01'},
                     {'id': self.pareja.pk, 'full_name': 'Pérez Pareja', 'relationship': 'Cónyuge'}]
        datos = {'employee_leg': '201', 'dni': '30999888', 'cuil': '', 'first_name': 'Eva', 'last_name': 'Soto',
                 'email': 'eva@x.com', 'position': '', 'hire_date': '2022-03-01', 'is_active': 'on',
                 'documents-TOTAL_FORMS': '0', 'documents-INITIAL_FORMS': '0', 'documents-MIN_NUM_FORMS': '0',
                 'documents-MAX_NUM_FORMS': '1000',
                 'family-TOTAL_FORMS': str(len(filas) + extra), 'family-INITIAL_FORMS': str(sum(1 for f in filas if 'id' in f)),
                 'family-MIN_NUM_FORMS': '0', 'family-MAX_NUM_FORMS': '1000'}
        for i, fila in enumerate(filas):
            for campo, valor in fila.items():
                datos[f'family-{i}-{campo}'] = valor
            datos.setdefault(f'family-{i}-employee', self.eva.pk)
        datos.update(otros)
        return datos

    def familiares(self):
        """Foto de los familiares guardados de Eva, para comparar antes y después."""
        return list(FamilyMember.objects.filter(employee=self.eva).order_by('order', 'pk')
                    .values_list('full_name', 'relationship', 'order', 'in_health_plan'))

    def test_la_pantalla_muestra_los_familiares_para_editar(self):
        r = self.cliente(self.lector).get(self.url())
        html = r.content.decode()
        self.assertContains(r, 'Grupo familiar')
        self.assertContains(r, 'name="family-TOTAL_FORMS"')
        self.assertIn('value="Soto Hijo"', html)
        self.assertIn('value="Pérez Pareja"', html)
        self.assertContains(r, 'id="parentescos"')
        self.assertContains(r, 'id="familia-vacio"')
        self.assertEqual(len(r.context['familia_formset'].forms), 4)          # 2 existentes + 2 vacíos
        self.assertContains(self.cliente(self.lector).get(reverse('employee_section', args=[self.eva.pk, 'familia'])),
                            'Editar grupo familiar')

    def test_alta_cambio_y_baja_en_una_sola_operacion(self):
        filas = [{'id': self.hijo.pk, 'full_name': 'Soto Hijo Mayor', 'relationship': 'Hijo/a'},
                 {'id': self.pareja.pk, 'full_name': 'Pérez Pareja', 'relationship': 'Cónyuge', 'DELETE': 'on'},
                 {'full_name': 'Soto Hija', 'relationship': 'Hijo/a', 'birth_date': '2019-05-05', 'document_number': '55111222',
                  'alive': 'true'}]
        r = self.cliente(self.lector).post(self.url(), self.datos(filas, last_name='Soto Cambiada'))
        self.assertRedirects(r, reverse('employee_detail', args=[self.eva.pk]))
        self.eva.refresh_from_db()
        self.assertEqual(self.eva.last_name, 'Soto Cambiada')
        self.assertEqual(self.familiares(), [('Soto Hijo Mayor', 'Hijo/a', 1, True), ('Soto Hija', 'Hijo/a', 2, None)])
        nueva = FamilyMember.objects.get(full_name='Soto Hija')
        self.assertEqual((nueva.birth_date, nueva.document_number, nueva.alive), (D(2019, 5, 5), '55111222', True))
        # y se ve en la sección Familia
        self.assertContains(self.cliente(self.lector).get(reverse('employee_section', args=[self.eva.pk, 'familia'])), 'Soto Hija')

    def test_filas_vacias_se_ignoran(self):
        r = self.cliente(self.lector).post(self.url(), self.datos(extra=2))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(FamilyMember.objects.filter(employee=self.eva).count(), 2)

    def test_con_errores_no_se_guarda_nada_y_no_hay_500(self):
        antes = self.familiares()
        filas = [{'id': self.hijo.pk, 'full_name': 'Cambiado', 'relationship': 'Hijo/a'},
                 {'id': self.pareja.pk, 'full_name': 'Pérez Pareja', 'relationship': 'Cónyuge'},
                 {'full_name': 'Del Futuro', 'birth_date': '2999-01-01'},
                 {'relationship': 'Hijo/a', 'document_number': '123'}]                  # tiene datos pero falta el nombre
        r = self.cliente(self.lector).post(self.url(), self.datos(filas, last_name='NoSeGuarda'))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'no puede ser futura')
        self.assertContains(r, 'Revisá los campos marcados')
        self.eva.refresh_from_db()
        self.assertEqual(self.eva.last_name, 'Soto')               # ni el legajo ni los familiares: todo o nada
        self.assertEqual(self.familiares(), antes)

    def test_alta_de_legajo_con_familiar_invalido_no_deja_legajo_huerfano(self):
        datos = self.datos([{'full_name': 'Del Futuro', 'birth_date': '2999-01-01'}], employee_leg='900', dni='40111222',
                           email='nuevo@x.com', first_name='Nuevo')
        datos.pop('family-0-employee')
        r = self.cliente(self.lector).post(reverse('employee_create'), datos)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Employee.objects.filter(employee_leg='900').exists())
        self.assertEqual(FamilyMember.objects.count(), 2)

    def test_alta_de_legajo_con_familiares(self):
        datos = self.datos([{'full_name': 'Hijo Nuevo', 'relationship': 'Hijo/a'}, {'full_name': 'Otro', 'relationship': 'Madre'}],
                           employee_leg='901', dni='40111333', email='nuevo2@x.com', first_name='Nuevo')
        for i in range(2):
            datos.pop(f'family-{i}-employee')
        r = self.cliente(self.lector).post(reverse('employee_create'), datos)
        nuevo = Employee.objects.get(employee_leg='901')
        self.assertRedirects(r, reverse('employee_detail', args=[nuevo.pk]))
        self.assertEqual(list(nuevo.family.values_list('full_name', 'order')), [('Hijo Nuevo', 1), ('Otro', 2)])

    def test_datos_de_control_manipulados_no_dan_500(self):
        # Los «datos de control» del formset (TOTAL_FORMS, INITIAL_FORMS, ids) vienen del navegador y se pueden falsificar.
        antes = self.familiares()
        for roto in ({'family-TOTAL_FORMS': 'abc'}, {'family-TOTAL_FORMS': '9999999'}, {'family-INITIAL_FORMS': 'x'},
                     {'family-0-id': 'abc'}):
            r = self.cliente(self.lector).post(self.url(), self.datos(last_name='NoSeGuarda', **roto))
            self.assertEqual(r.status_code, 200, roto)
            self.eva.refresh_from_db()
            self.assertEqual(self.eva.last_name, 'Soto', roto)
            self.assertEqual(self.familiares(), antes, roto)

    def test_sin_la_seccion_familia_en_el_envio_no_se_toca_la_familia(self):
        datos = self.datos()
        for clave in [k for k in datos if k.startswith('family-')]:
            del datos[clave]
        r = self.cliente(self.lector).post(self.url(), datos)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(len(self.familiares()), 2)

    def test_familiar_de_otro_legajo_no_se_puede_tocar(self):
        otra = Employee.objects.create(first_name='Ota', last_name='Ruiz', email='o@x.com', employee_leg='202', hire_date=D(2022, 1, 1))
        ajeno = FamilyMember.objects.create(employee=otra, order=1, full_name='Ruiz Hijo')
        filas = [{'id': ajeno.pk, 'full_name': 'Secuestrado', 'relationship': 'Hijo/a'}]
        self.cliente(self.lector).post(self.url(), self.datos(filas))
        ajeno.refresh_from_db()
        self.assertEqual((ajeno.full_name, ajeno.employee), ('Ruiz Hijo', otra))       # el de la otra persona no se toca
        self.assertEqual(FamilyMember.objects.filter(employee=otra).count(), 1)

    def test_a_cargo_en_la_prepaga_solo_con_el_permiso_de_reservados(self):
        # sin permiso: no se ve ni viaja y, aunque lo manden, no se modifica
        html = self.cliente(self.lector).get(self.url()).content.decode()
        self.assertNotIn('in_health_plan', html)
        filas = [{'id': self.hijo.pk, 'full_name': 'Soto Hijo', 'relationship': 'Hijo/a', 'in_health_plan': 'false'},
                 {'id': self.pareja.pk, 'full_name': 'Pérez Pareja', 'relationship': 'Cónyuge', 'in_health_plan': 'true'},
                 {'full_name': 'Nuevo Familiar', 'in_health_plan': 'true'}]
        r = self.cliente(self.lector).post(self.url(), self.datos(filas))
        self.assertEqual(r.status_code, 302)
        self.assertEqual([f[3] for f in self.familiares()], [True, False, None])        # igual que antes; el nuevo, sin dato
        # con permiso: se ve y se guarda
        html = self.cliente(self.reservado).get(self.url()).content.decode()
        self.assertIn('family-0-in_health_plan', html)
        r = self.cliente(self.reservado).post(self.url(), self.datos(filas[:2]))
        self.assertEqual(r.status_code, 302)
        self.assertEqual([f[3] for f in self.familiares()], [False, True, None])

    def test_la_prepaga_no_se_filtra_en_la_pantalla_sin_permiso(self):
        r = self.cliente(self.lector).get(self.url())
        self.assertNotContains(r, 'A cargo en la prepaga')
        self.assertContains(self.cliente(self.reservado).get(self.url()), 'A cargo en la prepaga')


class FeriadosAuditoriaTests(BaseFeriados):
    """Casos que salieron de la auditoría de feriados."""

    def test_novedad_de_varios_dias_todos_feriados_da_un_error_claro(self):
        Holiday.objects.create(date=D(2025, 3, 5), name='Feriado 1')
        Holiday.objects.create(date=D(2025, 3, 6), name='Feriado 2')
        with self.assertRaises(certificados.ErrorDeCarga) as e:
            certificados.registrar(self.ana, self.vacas, D(2025, 3, 5), D(2025, 3, 6))
        self.assertIn('feriados', e.exception.mensaje)
        self.assertEqual(self.fechas(), [])
