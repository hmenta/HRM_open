"""Pruebas de las pantallas del legajo migrado: ficha por secciones, permisos de datos reservados y recibos,
archivos subidos, novedades, viáticos, listado, formulario, reingreso y administración.

Lo más importante que se cuida acá es la PRIVACIDAD: quien no tiene los permisos «datos reservados» (`view_sensitive`) o
«recibos» (`view_payslips`) no tiene que ver ese contenido en ninguna pantalla, ni leerlo de la base, ni alcanzar los archivos
por la dirección de `/media/`. También se prueba que las pantallas carguen con pocas consultas aunque el legajo tenga
cientos de filas.

Correr:  python manage.py test employees.tests_pantallas      (con DEBUG=True o SECRET_KEY definido en el entorno)
Todos los datos son inventados.
"""
import csv
import datetime
import io
import os
import shutil
import tempfile
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.core.signals import request_finished
from django.db import close_old_connections, connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from puestos.models import Puesto

from .models import (AttendanceDocument, AttendanceRecord, CaseEntry, EmployeeCase, Employee, EmployeeDocument,
                     EmploymentPeriod, ExpenseBatch, ExpenseReport, FamilyMember, LeaveType, PaySlip,
                     TerminationReasonCatalog)

CLAVE = 'clave-de-prueba-1234'
MEDIA = tempfile.mkdtemp(prefix='rrhh-pantallas-')

# Valores que solo puede ver quien tiene el permiso de datos reservados (si aparecen en el HTML de otro, es una fuga)
RESERVADOS = ['987.654,32', '987654', '0170099220000067890123', 'Banco Ficticio', 'Observacion medica reservada',
              'Prepaga Reservada', 'Beneficiario Secreto', 'XYZ-PREPAGA', 'CBU-VIEJO-555']


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


# Ayudantes: `archivo` crea un archivo real en la media de prueba, `usuario`/`cliente` arman usuarios con permisos
# y sesión, `legajo` crea una persona y `legajo_completo` una con todos los datos.
def archivo(relativa, contenido=b'%PDF-1.4 prueba'):
    """Crea un archivo de verdad dentro de la carpeta de media de las pruebas."""
    ruta = os.path.join(MEDIA, *relativa.split('/'))
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, 'wb') as f:
        f.write(contenido)
    return relativa


def usuario(nombre, *permisos, staff=False):
    """Usuario con solo esos permisos (por `codename`, p. ej. 'view_sensitive')."""
    u = User.objects.create_user(nombre, password=CLAVE, is_staff=staff)
    for codigo in permisos:
        u.user_permissions.add(Permission.objects.get(codename=codigo))
    return u


def cliente(user):
    """Cliente de pruebas con la sesión de `user` ya iniciada."""
    c = Client()
    c.force_login(user)
    return c


def cerrar(respuesta):
    """Cierra una respuesta de archivo sin que el «fin del pedido» cierre también la conexión a la base: el cliente de pruebas
    evita eso solo con las respuestas comunes. En PostgreSQL esa conexión es la de la transacción de la prueba y, si se
    cierra, todas las pruebas siguientes fallan (en SQLite en memoria cerrarla no hace nada)."""
    request_finished.disconnect(close_old_connections)
    try:
        respuesta.close()
    finally:
        request_finished.connect(close_old_connections)


def legajo(**extra):
    """Crea un legajo con datos mínimos válidos (Ana Pérez, legajo 101); `extra` pisa cualquier campo."""
    datos = {'first_name': 'Ana', 'last_name': 'Pérez', 'email': 'ana@x.com', 'position': 'Técnica',
             'hire_date': datetime.date(2022, 3, 1), 'employee_leg': '101', 'dni': '30111222', 'cuil': '27-30111222-4'}
    datos.update(extra)
    return Employee.objects.create(**datos)


class Base(TestCase):
    """Base de las pruebas: carpeta de media temporal y cuatro usuarios con distintos permisos
    (sin ninguno, solo reservados, solo recibos y todo). Los datos son inventados."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = override_settings(MEDIA_ROOT=MEDIA)
        cls._media.enable()
        cls.addClassCleanup(cls._media.disable)

    @classmethod
    def setUpTestData(cls):
        cls.lector = usuario('lector')
        cls.con_reservados = usuario('reservados', 'view_sensitive')
        cls.con_recibos = usuario('recibos', 'view_payslips')
        cls.todo = usuario('todo', 'view_sensitive', 'view_payslips', 'change_employee', 'add_employee')

    def setUp(self):
        cache.clear()

    def ficha(self, user, emp, seccion=None, **parametros):
        """Pide al servidor una sección de la ficha de `emp` como `user`."""
        url = (reverse('employee_detail', args=[emp.pk]) if seccion in (None, 'resumen')
               else reverse('employee_section', args=[emp.pk, seccion]))
        return cliente(user).get(url, parametros)


def legajo_completo():
    """Ana Pérez con datos reservados, recibos, documentos, familia, novedades..."""
    ana = legajo(
        gross_salary=Decimal('987654.32'), bank_name='Banco Ficticio', cbu='0170099220000067890123',
        blood_type='0 negativo', medical_notes='Observacion medica reservada', health_plan='Prepaga Reservada',
        beneficiary_name='Beneficiario Secreto', sex='F', birth_date=datetime.date(1990, 5, 17), marital_status='Soltero/a',
        legacy_data={'carnetart': 'ART-123', 'leg_prepaga': 'XYZ-PREPAGA', 'leg_cbu': 'CBU-VIEJO-555', 'aspecto': 'normal'})
    for anio, mes in ((2022, 1), (2023, 6), (2024, 1), (2024, 2)):
        ruta = archivo(f'legajos/101/recibos/{anio}/recibo-{anio}-{mes:02d}.pdf')
        PaySlip.objects.create(employee=ana, label=f'Sueldo {mes:02d}/{anio}', period=datetime.date(anio, mes, 1), file=ruta)
    PaySlip.objects.create(employee=ana, label='Liquidacion sin fecha', file=archivo('legajos/101/recibos/sin-fecha/x.pdf'))
    EmployeeDocument.objects.create(employee=ana, title='DNI frente', doc_type='DNI', document_date=datetime.date(2022, 3, 1),
                                    document=archivo('legajos/101/documentos/1-dni.pdf'))
    EmployeeDocument.objects.create(employee=ana, title='Titulo escaneado', doc_type='Otros',
                                    document=archivo('legajos/101/documentos/2-titulo.tif', b'II*\x00'))
    EmployeeDocument.objects.create(employee=ana, title='Foto carnet', doc_type='Otros',
                                    document=archivo('legajos/101/documentos/3-foto.jpg', b'\xff\xd8\xff\xe0'))
    FamilyMember.objects.create(employee=ana, full_name='Hijo Ficticio', relationship='Hijo/a', alive=True, in_health_plan=True,
                                birth_date=datetime.date(2015, 1, 1))
    return ana


# =========================================================================
# FICHA: secciones y permisos
# =========================================================================
class FichaTests(Base):
    """Cada sección de la ficha y, sobre todo, que lo reservado y los recibos solo los vea quien tiene permiso."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ana = legajo_completo()

    def test_sin_permisos_nada_reservado_ni_recibos_en_ninguna_seccion(self):
        for seccion in ('resumen', 'familia', 'formacion', 'documentos', 'asistencia', 'licencias', 'viaticos', 'casos',
                        'puestos', 'ingresos', 'sistema'):
            r = self.ficha(self.lector, self.ana, seccion)
            self.assertEqual(r.status_code, 200, seccion)
            html = r.content.decode()
            for valor in RESERVADOS:
                self.assertNotIn(valor, html, f'«{valor}» se filtró en la sección {seccion}')
            self.assertNotIn('/recibos/', html, seccion)
            self.assertNotIn('Datos reservados', html, seccion)
            self.assertNotIn('Recibos de sueldo', html, seccion)
        self.assertEqual(self.ficha(self.lector, self.ana, 'reservado').status_code, 403)
        self.assertEqual(self.ficha(self.lector, self.ana, 'recibos').status_code, 403)

    def test_los_datos_reservados_ni_se_leen_de_la_base_sin_permiso(self):
        # No alcanza con esconderlos en el HTML: las consultas SQL ni siquiera deben pedir esas columnas.
        with CaptureQueriesContext(connection) as consultas:
            self.ficha(self.lector, self.ana, 'resumen')
        sql = ' '.join(c['sql'] for c in consultas)
        self.assertNotIn('gross_salary', sql)
        self.assertNotIn('"cbu"', sql)

    def test_con_permiso_de_reservados(self):
        r = self.ficha(self.con_reservados, self.ana, 'reservado')
        self.assertEqual(r.status_code, 200)
        for valor in ('987.654,32', 'Banco Ficticio', '0170099220000067890123', 'Observacion medica reservada',
                      'Prepaga Reservada', 'Beneficiario Secreto'):
            self.assertContains(r, valor)
        self.assertContains(r, 'Datos reservados')
        self.assertNotContains(r, 'Recibos de sueldo')                  # no tiene el permiso de recibos
        self.assertEqual(self.ficha(self.con_reservados, self.ana, 'recibos').status_code, 403)

    def test_con_permiso_de_recibos(self):
        r = self.ficha(self.con_recibos, self.ana, 'recibos')
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Sueldo 06/2023')
        self.assertContains(r, '/media/legajos/101/recibos/2023/recibo-2023-06.pdf')
        self.assertEqual(self.ficha(self.con_recibos, self.ana, 'reservado').status_code, 403)
        self.assertNotContains(self.ficha(self.con_recibos, self.ana, 'resumen'), 'Datos reservados')
        self.assertContains(self.ficha(self.con_recibos, self.ana, 'resumen'), 'Recibos de sueldo')

    def test_sistema_anterior_oculta_las_columnas_reservadas_sin_permiso(self):
        r = self.ficha(self.lector, self.ana, 'sistema')
        self.assertContains(r, 'carnetart')
        self.assertContains(r, 'aspecto')
        self.assertNotContains(r, 'leg_prepaga')
        self.assertNotContains(r, 'leg_cbu')
        r = self.ficha(self.con_reservados, self.ana, 'sistema')
        self.assertContains(r, 'leg_prepaga')
        self.assertContains(r, 'XYZ-PREPAGA')

    def test_la_columna_de_prepaga_de_la_familia_es_reservada(self):
        self.assertContains(self.ficha(self.con_reservados, self.ana, 'familia'), 'A cargo en la prepaga')
        r = self.ficha(self.lector, self.ana, 'familia')
        self.assertContains(r, 'Hijo Ficticio')
        self.assertNotContains(r, 'A cargo en la prepaga')

    def test_seccion_inexistente_y_sin_sesion(self):
        self.assertEqual(self.ficha(self.todo, self.ana, 'nada').status_code, 404)
        r = Client().get(reverse('employee_detail', args=[self.ana.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertIn('/accounts/login/', r['Location'])
        self.assertEqual(cliente(self.todo).get(reverse('employee_detail', args=[99999])).status_code, 404)

    def test_recibos_por_anio_mas_nuevos_arriba_y_sin_fecha_al_final(self):
        html = self.ficha(self.con_recibos, self.ana, 'recibos').content.decode()
        posiciones = [html.index(f'<b>{t}</b>') for t in ('2024', '2023', '2022', 'Sin fecha')]
        self.assertEqual(posiciones, sorted(posiciones))
        self.assertLess(html.index('Sueldo 02/2024'), html.index('Sueldo 01/2024'))      # dentro del año, el mes más nuevo primero
        self.assertEqual(html.count('<details class="anio" open>'), 1)                    # solo el año más nuevo abierto

    def test_documentacion_agrupada_y_formatos(self):
        r = self.ficha(self.lector, self.ana, 'documentos')
        html = r.content.decode()
        self.assertLess(html.index('>DNI <'), html.index('>Otros <'))                      # grupos por tipo, orden alfabético
        pdf = EmployeeDocument.objects.get(title='DNI frente').document.url
        tif = EmployeeDocument.objects.get(title='Titulo escaneado').document.url
        jpg = EmployeeDocument.objects.get(title='Foto carnet').document.url
        self.assertIn(f'href="{pdf}" target="_blank"', html)          # PDF e imagen se abren en el navegador
        self.assertIn(f'href="{jpg}" target="_blank"', html)
        self.assertIn(f'href="{tif}" download', html)                  # TIFF y otros se descargan
        self.assertNotIn(f'href="{tif}" target="_blank"', html)
        self.assertContains(r, '01/03/2022')                           # fecha del documento

    def test_ingresos_muestra_el_periodo_actual_y_los_anteriores(self):
        baja = TerminationReasonCatalog.objects.create(name='Renuncia')
        EmploymentPeriod.objects.create(employee=self.ana, employee_leg='88', hire_date=datetime.date(2015, 2, 2),
                                        termination_date=datetime.date(2019, 8, 1), termination_reason_rel=baja,
                                        termination_notes='se fue a estudiar', position='Pasante', notes='buena relación')
        r = self.ficha(self.lector, self.ana, 'ingresos')
        self.assertContains(r, 'Ingreso actual')
        self.assertContains(r, 'Ingresos anteriores')
        for texto in ('Pasante', '02/02/2015', '01/08/2019', 'Renuncia', 'se fue a estudiar', 'buena relación', '>88<'):
            self.assertContains(r, texto)
        self.assertNotContains(r, 'Registrar reingreso')              # está activa
        self.assertContains(self.ficha(self.lector, self.ana, 'resumen'), 'ingresó 2 veces')


class FichaConMuchosDatosTests(Base):
    """Un legajo con el volumen real (cientos de novedades y recibos): una sección por pantalla, sin consultas de más.
    Los datos: 400 novedades (365 en 2023 y 35 en 2024), 102 recibos, 23 documentos, 8 familiares y 5 casos."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ana = legajo_completo()
        cls.vacaciones = LeaveType.objects.create(name='Vacaciones', code=1, color='#112233')
        cls.enfermedad = LeaveType.objects.create(name='Enfermedad', code=2, color='#aa0000')
        cls.remoto = LeaveType.objects.create(name='Teletrabajo', code=3, color='azul')
        tipos = [cls.vacaciones, cls.enfermedad, cls.remoto]
        inicio = datetime.date(2023, 1, 1)
        AttendanceRecord.objects.bulk_create([
            AttendanceRecord(employee=cls.ana, date=inicio + datetime.timedelta(days=i), leave_type=tipos[i % 3],
                             late_arrival=(i % 7 == 0), absence=(i % 11 == 0), comments=f'dia-{i}')
            for i in range(400)])          # 365 de 2023 y 35 de 2024
        elegida = AttendanceRecord.objects.get(employee=cls.ana, date=datetime.date(2023, 12, 30))
        AttendanceDocument.objects.create(employee=cls.ana, record=elegida, date=elegida.date, order=1,
                                          file=archivo('legajos/101/novedades/2023/2023-12-30-1.pdf'),
                                          original_name='certificado.pdf')
        AttendanceDocument.objects.create(employee=cls.ana, record=None, date=datetime.date(2023, 3, 3), order=1,
                                          file=archivo('legajos/101/novedades/2023/2023-03-03-1.tif', b'II*\x00'),
                                          original_name='suelto.tif')
        PaySlip.objects.bulk_create([
            PaySlip(employee=cls.ana, label=f'Liquidacion extra {i}', period=datetime.date(2010 + i // 12, i % 12 + 1, 1),
                    file=f'legajos/101/recibos/x/{i}.pdf') for i in range(97)])
        EmployeeDocument.objects.bulk_create([
            EmployeeDocument(employee=cls.ana, title=f'Doc {i}', doc_type=f'Tipo {i % 6}', document=f'legajos/101/documentos/{i}.pdf')
            for i in range(20)])
        FamilyMember.objects.bulk_create([FamilyMember(employee=cls.ana, order=i, full_name=f'Familiar {i}') for i in range(8)])
        for n in range(1, 6):
            caso = EmployeeCase.objects.create(employee=cls.ana, number=n, title=f'Caso {n}', opened_on=datetime.date(2023, n, 1))
            CaseEntry.objects.bulk_create([CaseEntry(case=caso, date=timezone.now(), detail=f'anotacion {n}-{i}') for i in range(4)])

    def test_cada_seccion_con_pocas_consultas(self):
        # Si una sección hace una consulta por fila, con estos volúmenes se pasa del tope enseguida. (El tope subió de 45 a 50
        # cuando el menú sumó el conteo de «Competencias»: una consulta más en todas las secciones.)
        for seccion in ('resumen', 'familia', 'formacion', 'documentos', 'recibos', 'asistencia', 'licencias', 'viaticos',
                        'casos', 'puestos', 'ingresos', 'reservado', 'sistema'):
            with CaptureQueriesContext(connection) as consultas:
                r = self.ficha(self.todo, self.ana, seccion)
            self.assertEqual(r.status_code, 200, seccion)
            self.assertLess(len(consultas), 50, f'{seccion}: {len(consultas)} consultas (¿consultas repetidas por fila?)')

    def test_asistencia_pagina_por_anio(self):
        r = self.ficha(self.lector, self.ana, 'asistencia')
        self.assertEqual(r.context['anio'], 2024)                       # abre en el año más nuevo con novedades
        self.assertEqual(r.context['page'].paginator.count, 35)
        r = self.ficha(self.lector, self.ana, 'asistencia', anio=2023)
        self.assertEqual(r.context['page'].paginator.count, 365)
        self.assertEqual(len(r.context['page']), 100)
        self.assertContains(r, 'Página 1 de 4')
        self.assertContains(self.ficha(self.lector, self.ana, 'asistencia', anio=2023, p=4), 'dia-0')
        self.assertEqual(self.ficha(self.lector, self.ana, 'asistencia', anio='basura').context['anio'], 2024)

    def test_asistencia_totales_por_tipo_y_filtro(self):
        r = self.ficha(self.lector, self.ana, 'asistencia', anio=2023)
        totales = {t['nombre']: t['n'] for t in r.context['totales']}
        self.assertEqual(sum(totales.values()), 365)
        self.assertEqual(totales['Vacaciones'], 122)                    # i % 3 == 0 entre 0 y 364
        r = self.ficha(self.lector, self.ana, 'asistencia', anio=2023, tipo=self.enfermedad.pk)
        self.assertEqual(r.context['page'].paginator.count, totales['Enfermedad'])
        self.assertTrue(all(x['tipo'].pk == self.enfermedad.pk for x in r.context['page']))      # vista agrupada: una fila por período
        r = self.ficha(self.lector, self.ana, 'asistencia', anio=2023, tipo=self.enfermedad.pk, vista='dia')
        self.assertEqual(r.context['page'].paginator.count, totales['Enfermedad'])
        self.assertTrue(all(x.leave_type_id == self.enfermedad.pk for x in r.context['page']))    # día por día: una fila por novedad
        self.assertEqual(r.context['cifras']['total'], 365)             # las cifras del año no cambian con el filtro
        self.assertEqual(self.ficha(self.lector, self.ana, 'asistencia', anio=2023, tipo='sin').context['page'].paginator.count, 0)

    def test_asistencia_comprobantes_enlazados_y_colores_seguros(self):
        r = self.ficha(self.lector, self.ana, 'asistencia', anio=2023)
        self.assertContains(r, '/media/legajos/101/novedades/2023/2023-12-30-1.pdf')
        self.assertContains(r, 'target="_blank"')
        self.assertContains(r, 'Comprobantes de 2023 sin novedad asociada')
        self.assertContains(r, 'suelto.tif')
        self.assertContains(r, 'background:#112233')
        self.assertNotContains(r, 'no-es-un-color')                      # un color mal escrito no llega a un estilo

    def test_recibos_con_todo_el_volumen(self):
        r = self.ficha(self.con_recibos, self.ana, 'recibos')
        self.assertEqual(r.context['total'], 97 + 5)
        self.assertEqual(r.content.decode().count('class="file"'), 97 + 5)

    def test_documentos_con_todo_el_volumen(self):
        r = self.ficha(self.lector, self.ana, 'documentos')
        self.assertEqual(r.context['total'], 23)
        self.assertEqual(len(r.context['grupos']), 8)                    # Tipo 0..5, DNI y Otros

    def test_casos_con_anotaciones(self):
        r = self.ficha(self.lector, self.ana, 'casos')
        self.assertContains(r, 'anotacion 3-2')
        self.assertContains(r, 'Caso 5')


# =========================================================================
# ARCHIVOS SUBIDOS
# =========================================================================
class MediaTests(Base):
    """`media_view`: los archivos subidos solo se entregan con sesión; los recibos, además con el permiso de recibos;
    nada fuera de la carpeta de media."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ana = legajo_completo()

    RECIBO = '/media/legajos/101/recibos/2024/recibo-2024-01.pdf'

    def get(self, user, url):
        return cliente(user).get(url)

    def test_recibos_exigen_permiso_de_recibos(self):
        self.assertEqual(self.get(self.lector, self.RECIBO).status_code, 403)
        self.assertEqual(self.get(self.con_reservados, self.RECIBO).status_code, 403)    # otro permiso no alcanza
        r = self.get(self.con_recibos, self.RECIBO)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/pdf')
        self.assertIn('no-store', r['Cache-Control'])                                    # un recibo no queda en la caché del navegador
        self.assertTrue(r['Content-Disposition'].startswith('inline'))
        self.assertEqual(self.get(self.todo, self.RECIBO).status_code, 200)

    def test_recibos_no_se_alcanzan_con_rodeos(self):
        # Variantes de la misma ruta (con «./», «..», barras dobles, mayúsculas) no deben saltear el chequeo de permiso.
        rodeos = [
            '/media/legajos/101/./recibos/2024/recibo-2024-01.pdf',
            '/media/legajos/101/recibos/../recibos/2024/recibo-2024-01.pdf',
            '/media/legajos/101/documentos/../recibos/2024/recibo-2024-01.pdf',
            '/media/legajos//101/recibos/2024/recibo-2024-01.pdf',
            '/media/legajos/101/Recibos/2024/recibo-2024-01.pdf',
            '/media/LEGAJOS/101/RECIBOS/2024/recibo-2024-01.pdf',
        ]
        for url in rodeos:
            self.assertEqual(self.get(self.lector, url).status_code, 403, url)

    def test_un_recibo_que_no_existe_no_revela_nada(self):
        # Sin permiso siempre 403 (exista o no); con permiso, un archivo que falta da 404.
        self.assertEqual(self.get(self.lector, '/media/legajos/101/recibos/1999/nada.pdf').status_code, 403)
        self.assertEqual(self.get(self.con_recibos, '/media/legajos/101/recibos/1999/nada.pdf').status_code, 404)

    def test_sin_sesion_va_al_ingreso(self):
        r = Client().get(self.RECIBO)
        self.assertEqual(r.status_code, 302)
        self.assertIn('/accounts/login/', r['Location'])

    def test_documentos_se_abren_o_se_descargan_segun_el_formato(self):
        pdf = self.get(self.lector, '/media/legajos/101/documentos/1-dni.pdf')
        self.assertEqual((pdf.status_code, pdf['Content-Type']), (200, 'application/pdf'))
        self.assertTrue(pdf['Content-Disposition'].startswith('inline'))
        jpg = self.get(self.lector, '/media/legajos/101/documentos/3-foto.jpg')
        self.assertEqual(jpg['Content-Type'], 'image/jpeg')
        self.assertTrue(jpg['Content-Disposition'].startswith('inline'))
        tif = self.get(self.lector, '/media/legajos/101/documentos/2-titulo.tif')
        self.assertEqual(tif.status_code, 200)
        self.assertTrue(tif['Content-Disposition'].startswith('attachment'))
        self.assertEqual(tif['Content-Type'], 'application/octet-stream')
        self.assertIn('no-store', pdf['Cache-Control'])        # un documento del legajo no queda en la caché (PC compartida)

    def test_no_sale_de_la_carpeta_de_media(self):
        for url in ('/media/../db.sqlite3', '/media/legajos/101/documentos/../../../../manage.py', '/media/nada.pdf'):
            self.assertEqual(self.get(self.todo, url).status_code, 404, url)


# =========================================================================
# LISTADOS: legajos, novedades, viáticos, panel
# =========================================================================
class ListadosTests(Base):
    """Listado de legajos (buscador), novedades de asistencia (filtros, paginado, CSV), viáticos y panel principal."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ana = legajo(employee_leg='101')
        motivo = TerminationReasonCatalog.objects.create(name='Renuncia')
        cls.luis = legajo(first_name='Luis', last_name='Gómez', email='luis@x.com', employee_leg='102', dni='28333444',
                          cuil='20-28333444-1', is_active=False, termination_date=datetime.date(2024, 12, 31),
                          termination_reason_rel=motivo, position='Analista')
        cls.eva = legajo(first_name='Eva', last_name='Soto', email='eva@x.com', employee_leg='320', dni='27555666',
                         cuil='27-27555666-9', position='Compras')
        EmploymentPeriod.objects.create(employee=cls.eva, employee_leg='318', hire_date=datetime.date(2010, 1, 1),
                                        termination_date=datetime.date(2012, 1, 1))
        cls.vacaciones = LeaveType.objects.create(name='Vacaciones', code=1, color='#112233')
        cls.enfermedad = LeaveType.objects.create(name='Enfermedad', code=2)

    def lista(self, nombre, **parametros):
        """Pide una lista por el nombre de su URL, con filtros en la dirección, como un usuario sin permisos especiales."""
        return cliente(self.lector).get(reverse(nombre), parametros)

    # ---- legajos ----
    def test_listado_muestra_el_legajo_y_busca_por_cuil_con_y_sin_guiones(self):
        r = self.lista('employee_list')
        self.assertContains(r, '<th>Legajo</th>', html=False)
        self.assertEqual(r.context['page'].paginator.count, 3)
        for busqueda in ('27-30111222-4', '27301112224', '30111222', '301112'):
            r = self.lista('employee_list', q=busqueda)
            self.assertEqual([e.pk for e in r.context['page']], [self.ana.pk], busqueda)

    def test_listado_busca_por_varias_palabras_legajo_y_estado(self):
        self.assertEqual([e.pk for e in self.lista('employee_list', q='pérez ana').context['page']], [self.ana.pk])
        self.assertEqual([e.pk for e in self.lista('employee_list', q='102').context['page']], [self.luis.pk])
        self.assertEqual([e.pk for e in self.lista('employee_list', estado='bajas').context['page']], [self.luis.pk])
        self.assertEqual(self.lista('employee_list', estado='activos').context['page'].paginator.count, 2)
        orden = [e.employee_leg for e in self.lista('employee_list', orden='legajo').context['page']]
        self.assertEqual(orden, ['101', '102', '320'])

    def test_listado_encuentra_por_legajo_anterior_y_lo_avisa(self):
        r = self.lista('employee_list', q='318')
        self.assertEqual([e.pk for e in r.context['page']], [self.eva.pk])
        self.assertContains(r, 'legajo anterior: 318')
        self.assertNotContains(self.lista('employee_list', q='320'), 'legajo anterior')

    def test_listado_no_manda_datos_reservados(self):
        self.ana.gross_salary = Decimal('987654.32')
        self.ana.save()
        r = cliente(self.todo).get(reverse('employee_list'))
        self.assertNotContains(r, '987')

    # ---- novedades ----
    def _novedades(self):
        """Cinco novedades de Ana y Luis (con y sin tipo, ausencia, llegada tarde), para probar los filtros."""
        ana, luis = self.ana, self.luis
        AttendanceRecord.objects.bulk_create([
            AttendanceRecord(employee=ana, date=datetime.date(2024, 1, 10), leave_type=self.vacaciones, comments='nota-ana-vac'),
            AttendanceRecord(employee=ana, date=datetime.date(2024, 2, 10), leave_type=self.enfermedad, absence=True,
                             comments='nota-ana-enf'),
            AttendanceRecord(employee=ana, date=datetime.date(2024, 3, 10), leave_type=None, late_arrival=True, comments='nota-ana-tarde'),
            AttendanceRecord(employee=luis, date=datetime.date(2024, 2, 20), leave_type=self.vacaciones, comments='nota-luis-vac'),
            AttendanceRecord(employee=luis, date=datetime.date(2024, 5, 20), leave_type=self.enfermedad, comments='=CMD|calc'),
        ])

    def textos(self, respuesta):
        """Los comentarios de las novedades de la página: sirven para identificar qué filas devolvió el filtro."""
        return {f['comentario'] for f in respuesta.context['page']}

    def test_novedades_filtros(self):
        self._novedades()
        todas = self.lista('attendance_list')
        self.assertEqual(todas.context['page'].paginator.count, 5)
        self.assertContains(todas, 'Novedades y certificados')
        self.assertEqual(self.textos(self.lista('attendance_list', q='gómez')), {'nota-luis-vac', '=CMD|calc'})
        self.assertEqual(self.textos(self.lista('attendance_list', q='101')), {'nota-ana-vac', 'nota-ana-enf', 'nota-ana-tarde'})
        self.assertEqual(self.textos(self.lista('attendance_list', tipo=self.vacaciones.pk)), {'nota-ana-vac', 'nota-luis-vac'})
        self.assertEqual(self.textos(self.lista('attendance_list', tipo='sin')), {'nota-ana-tarde'})
        self.assertEqual(self.textos(self.lista('attendance_list', desde='2024-02-01', hasta='2024-02-28')),
                         {'nota-ana-enf', 'nota-luis-vac'})
        self.assertEqual(self.textos(self.lista('attendance_list', cond='ausencias')), {'nota-ana-enf'})
        self.assertEqual(self.textos(self.lista('attendance_list', cond='tarde')), {'nota-ana-tarde'})
        self.assertEqual(self.textos(self.lista('attendance_list', estado='bajas')), {'nota-luis-vac', '=CMD|calc'})
        self.assertEqual(self.textos(self.lista('attendance_list', q='ana', tipo=self.enfermedad.pk, desde='2024-01-01')),
                         {'nota-ana-enf'})

    def test_novedades_totales_por_tipo_respetan_los_otros_filtros(self):
        self._novedades()
        r = self.lista('attendance_list', q='ana')
        totales = {t['nombre']: t['n'] for t in r.context['totales']}
        self.assertEqual(totales, {'Vacaciones': 1, 'Enfermedad': 1, 'Sin tipo': 1})
        r = self.lista('attendance_list', q='ana', tipo=self.vacaciones.pk)          # el filtro de tipo no esconde los demás tipos
        self.assertEqual(len(r.context['totales']), 3)
        self.assertEqual([t['nombre'] for t in r.context['totales'] if t['activo']], ['Vacaciones'])

    def test_novedades_fecha_mal_escrita_se_avisa_y_se_ignora(self):
        self._novedades()
        r = self.lista('attendance_list', desde='ayer')
        self.assertEqual(r.context['page'].paginator.count, 5)
        self.assertContains(r, 'no es una fecha válida')

    def test_novedades_paginadas(self):
        AttendanceRecord.objects.bulk_create([
            AttendanceRecord(employee=self.ana, date=datetime.date(2023, 1, 1) + datetime.timedelta(days=i)) for i in range(60)])
        r = self.lista('attendance_list')
        self.assertEqual(len(r.context['page']), 50)
        self.assertContains(r, 'Página 1 de 2')
        self.assertEqual(len(self.lista('attendance_list', p=2).context['page']), 10)

    def test_novedades_exportan_a_csv_con_los_filtros(self):
        self._novedades()
        AttendanceDocument.objects.create(employee=self.ana, record=AttendanceRecord.objects.get(comments='nota-ana-enf'),
                                          date=datetime.date(2024, 2, 10), file='legajos/101/novedades/2024/a.pdf')
        r = cliente(self.lector).get(reverse('attendance_list'), {'formato': 'csv', 'q': 'ana'})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r['Content-Type'].startswith('text/csv'))
        self.assertIn('attachment; filename="novedades_', r['Content-Disposition'])
        texto = b''.join(r.streaming_content).decode('utf-8-sig')
        filas = list(csv.reader(io.StringIO(texto), delimiter=';'))
        self.assertEqual(filas[0][:5], ['Legajo', 'Apellido', 'Nombre', 'Fecha', 'Tipo de novedad'])
        self.assertEqual(filas[0][5:7], ['Motivo', 'Detalle del motivo'])
        self.assertEqual(len(filas), 1 + 3)                                         # solo lo de Ana
        enfermedad = [f for f in filas if f[14] == 'nota-ana-enf'][0]
        self.assertEqual((enfermedad[0], enfermedad[3], enfermedad[4], enfermedad[12], enfermedad[15]),
                         ('101', '10/02/2024', 'Enfermedad', 'Sí', '1'))
        # Un comentario que empieza con «=» lo tomaría Excel como fórmula: tiene que salir con apóstrofo.
        # el CSV completo neutraliza lo que Excel tomaría como fórmula
        r = cliente(self.lector).get(reverse('attendance_list'), {'formato': 'csv'})
        texto = b''.join(r.streaming_content).decode('utf-8-sig')
        self.assertIn("'=CMD|calc", texto)
        self.assertNotIn(';=CMD|calc', texto)

    def test_novedades_encuentra_por_legajo_anterior(self):
        AttendanceRecord.objects.create(employee=self.eva, date=datetime.date(2024, 4, 1), comments='nota-eva')
        self.assertEqual(self.textos(self.lista('attendance_list', q='318')), {'nota-eva'})

    # ---- viáticos ----
    def test_viaticos_lotes_con_sus_rendiciones(self):
        lote7 = ExpenseBatch.objects.create(number=7, date=datetime.date(2024, 3, 1), detail='Viaje a Rosario', total=Decimal('1500.00'))
        ExpenseReport.objects.create(batch=lote7, employee=self.ana, amount=Decimal('1000.00'), detail='peajes',
                                     date_from=datetime.date(2024, 2, 1), date_to=datetime.date(2024, 2, 5))
        ExpenseReport.objects.create(batch=lote7, employee=self.luis, amount=Decimal('400.00'))
        lote8 = ExpenseBatch.objects.create(number=8, date=datetime.date(2024, 4, 1), detail='Capacitación', total=Decimal('250.00'))
        ExpenseReport.objects.create(batch=lote8, employee=self.eva, amount=Decimal('250.00'))
        r = self.lista('expense_list')
        self.assertEqual([b.number for b in r.context['page']], [8, 7])             # el más nuevo primero
        self.assertContains(r, 'Gómez, Luis')
        self.assertContains(r, '1.500,00')
        self.assertContains(r, 'la suma de sus rendiciones es $ 1.400,00')          # total del lote que no coincide
        self.assertEqual((r.context['lotes'], r.context['rendiciones'], r.context['total']), (2, 3, Decimal('1650.00')))
        self.assertEqual([b.number for b in self.lista('expense_list', q='7').context['page']], [7])
        self.assertEqual([b.number for b in self.lista('expense_list', q='capacit').context['page']], [8])
        r = self.lista('expense_list', q='soto')
        self.assertEqual([b.number for b in r.context['page']], [8])
        self.assertEqual([b.number for b in self.lista('expense_list', q='318').context['page']], [8])
        self.assertEqual([b.number for b in self.lista('expense_list', desde='2024-03-15').context['page']], [8])
        self.assertEqual(self.lista('expense_list', q='nadie-con-ese-nombre').context['lotes'], 0)

    def test_viaticos_en_la_ficha(self):
        lote = ExpenseBatch.objects.create(number=9, date=datetime.date(2024, 5, 1))
        ExpenseReport.objects.create(batch=lote, employee=self.ana, amount=Decimal('300.00'))
        r = cliente(self.lector).get(reverse('employee_section', args=[self.ana.pk, 'viaticos']))
        self.assertContains(r, 'Lote 9')
        self.assertContains(r, '300,00')

    # ---- panel y menú ----
    def test_panel_con_cifras_nuevas(self):
        hoy = timezone.localdate()
        AttendanceRecord.objects.create(employee=self.ana, date=hoy, leave_type=self.vacaciones)
        AttendanceRecord.objects.create(employee=self.luis, date=hoy, absence=True, late_arrival=True)
        AttendanceRecord.objects.create(employee=self.ana, date=hoy.replace(year=hoy.year - 2))
        r = self.lista('dashboard')
        c = r.context
        self.assertEqual((c['activos'], c['bajas'], c['total']), (2, 1, 3))
        self.assertEqual((c['novedades_mes'], c['faltas_mes'], c['tardes_mes']), (2, 1, 1))
        self.assertEqual(c['por_tipo'][0]['n'], 1)
        for texto in ('Novedades y certificados', 'Viáticos'):
            self.assertContains(r, texto)

    def test_menu_con_las_pantallas_nuevas(self):
        r = self.lista('dashboard')
        self.assertContains(r, reverse('attendance_list'))
        self.assertContains(r, reverse('expense_list'))
        self.assertNotContains(r, 'Importar datos')                                  # sigue exigiendo su permiso


# =========================================================================
# FORMULARIO
# =========================================================================
def datos_form(emp, **extra):
    """Datos de un POST válido del formulario de legajo (con la sección de documentos vacía); `extra` agrega o pisa campos."""
    datos = {'employee_leg': emp.employee_leg or '', 'dni': emp.dni or '', 'cuil': emp.cuil or '', 'first_name': emp.first_name,
             'last_name': emp.last_name, 'email': emp.email or '', 'hire_date': emp.hire_date.isoformat(),
             'is_active': 'on', 'documents-TOTAL_FORMS': '0', 'documents-INITIAL_FORMS': '0', 'documents-MIN_NUM_FORMS': '0',
             'documents-MAX_NUM_FORMS': '1000'}
    datos.update(extra)
    return datos


# Campos que solo ve y edita quien tiene el permiso de datos reservados.
RESERVADOS_FORM = {'gross_salary': '1500000.50', 'bank_name': 'Banco Ficticio', 'bank_account_type': 'Caja de ahorro',
                   'bank_account_number': '123', 'cbu': '0170099220000067890123', 'blood_type': 'A+',
                   'medical_notes': 'nota medica', 'health_plan': 'Prepaga X', 'health_plan_tier': '210',
                   'beneficiary_name': 'Persona Beneficiaria', 'beneficiary_document': '20111222'}


class FormularioTests(Base):
    """Formulario de alta y edición de legajo: campos reservados según permiso, validaciones y mensajes de repetidos."""

    def setUp(self):
        super().setUp()
        self.eva = legajo(first_name='Eva', last_name='Soto', email='eva@x.com', employee_leg='201', dni='30999888',
                          cuil='27-30999888-4', gross_salary=Decimal('777000.00'), cbu='0000003100012345678901',
                          bank_name='Banco Original', medical_notes='original')

    def url(self):
        return reverse('employee_update', args=[self.eva.pk])

    def test_sin_permiso_los_reservados_no_estan_en_el_formulario_y_no_se_pierden_al_guardar(self):
        c = cliente(self.lector)
        r = c.get(self.url())
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        for campo in RESERVADOS_FORM:
            self.assertNotIn(f'name="{campo}"', html)
        for valor in ('777000', '0000003100012345678901', 'Banco Original'):
            self.assertNotIn(valor, html)
        self.assertNotIn('Datos reservados', html)
        self.assertNotIn('gross_salary', r.context['form'].fields)
        # aunque alguien arme una petición con esos campos, no se aceptan
        r = c.post(self.url(), datos_form(self.eva, phone='11 5555-1111', gross_salary='1', cbu='9' * 22, medical_notes='pisado'))
        self.assertRedirects(r, reverse('employee_detail', args=[self.eva.pk]))
        self.eva.refresh_from_db()
        self.assertEqual(self.eva.phone, '11 5555-1111')
        self.assertEqual(self.eva.gross_salary, Decimal('777000.00'))
        self.assertEqual((self.eva.cbu, self.eva.bank_name, self.eva.medical_notes), ('0000003100012345678901', 'Banco Original', 'original'))

    def test_con_permiso_los_reservados_se_ven_y_se_guardan(self):
        c = cliente(self.con_reservados)
        html = c.get(self.url()).content.decode()
        for campo in RESERVADOS_FORM:
            self.assertIn(f'name="{campo}"', html)
        self.assertIn('Datos reservados', html)
        r = c.post(self.url(), datos_form(self.eva, **RESERVADOS_FORM))
        self.assertRedirects(r, reverse('employee_detail', args=[self.eva.pk]))
        self.eva.refresh_from_db()
        self.assertEqual((self.eva.gross_salary, self.eva.bank_name, self.eva.medical_notes),
                         (Decimal('1500000.50'), 'Banco Ficticio', 'nota medica'))

    def test_campos_nuevos_agrupados_y_guardados(self):
        c = cliente(self.lector)
        html = c.get(reverse('employee_create')).content.decode()
        for titulo in ('Datos personales', 'Contacto', 'Estudios', 'Egreso'):
            self.assertIn(titulo, html)
        r = c.post(self.url(), datos_form(
            self.eva, sex='F', birth_date='1991-02-03', birth_country='Argentina', marital_status='Casado/a',
            driver_license='true', driver_license_class='B1', emergency_contact='Madre, 11 5555-0000',
            mobile_phone='11 4444-3333', education_level='Universitario completo', education_completed='true', studying='false',
            hiring_type='Relación de dependencia', termination_notes='nada'))
        self.assertRedirects(r, reverse('employee_detail', args=[self.eva.pk]))
        self.eva.refresh_from_db()
        self.assertEqual((self.eva.sex, self.eva.birth_date, self.eva.marital_status), ('F', datetime.date(1991, 2, 3), 'Casado/a'))
        self.assertEqual((self.eva.driver_license, self.eva.education_completed, self.eva.studying), (True, True, False))
        self.assertEqual((self.eva.mobile_phone, self.eva.driver_license_class, self.eva.hiring_type), ('11 4444-3333', 'B1', 'Relación de dependencia'))
        ficha = c.get(reverse('employee_detail', args=[self.eva.pk]))
        for texto in ('Femenino', '03/02/1991', 'Casado/a', '11 4444-3333', 'clase B1', 'Madre, 11 5555-0000'):
            self.assertContains(ficha, texto)

    def test_correo_y_puesto_opcionales_pero_el_ingreso_se_pide(self):
        c = cliente(self.lector)
        r = c.post(self.url(), datos_form(self.eva, email=''))
        self.assertRedirects(r, reverse('employee_detail', args=[self.eva.pk]))
        self.eva.refresh_from_db()
        self.assertEqual((self.eva.email, self.eva.position), (None, 'Técnica'))      # el puesto escrito de antes no se pierde
        r = c.post(self.url(), datos_form(self.eva, hire_date=''))
        self.assertEqual(r.status_code, 200)
        self.assertIn('hire_date', r.context['form'].errors)

    def test_dni_cuil_legajo_y_correo_repetidos_se_explican_en_castellano(self):
        ana = legajo()
        c = cliente(self.lector)
        casos = [({'dni': '30.111.222'}, 'dni', 'Ya existe un legajo con ese DNI: Pérez, Ana (legajo 101)'),
                 ({'cuil': '27301112224'}, 'cuil', 'Ya existe un legajo con ese CUIL: Pérez, Ana'),
                 ({'employee_leg': '101'}, 'employee_leg', 'Ya existe un legajo con el número 101: Pérez, Ana'),
                 ({'email': 'ANA@x.com'}, 'email', 'Ya existe un legajo con ese correo: Pérez, Ana')]
        for cambio, campo, mensaje in casos:
            r = c.post(self.url(), datos_form(self.eva, **cambio))
            self.assertEqual(r.status_code, 200, campo)
            self.assertIn(mensaje, ' '.join(r.context['form'].errors[campo]), campo)
            self.assertContains(r, 'registrá el reingreso')
        # el alta también
        r = c.post(reverse('employee_create'), datos_form(ana, employee_leg='555', email='otra@x.com'))
        self.assertEqual(Employee.objects.filter(dni='30111222').count(), 1)
        self.assertIn('dni', r.context['form'].errors)
        # y editar un legajo con su propio DNI/CUIL no molesta
        r = c.post(reverse('employee_update', args=[ana.pk]), datos_form(ana, phone='11 5555-2222'))
        self.assertRedirects(r, reverse('employee_detail', args=[ana.pk]))

    def test_cuil_sin_guiones_se_normaliza(self):
        r = cliente(self.lector).post(self.url(), datos_form(self.eva, cuil='27309998884'))
        self.assertEqual(r.status_code, 302)
        self.eva.refresh_from_db()
        self.assertEqual(self.eva.cuil, '27-30999888-4')

    def test_documentos_nuevos_con_tipo_y_fecha(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        datos = datos_form(self.eva, **{'documents-TOTAL_FORMS': '1', 'documents-0-title': 'Alta frente',
                                         'documents-0-doc_type': 'Alta Temprana', 'documents-0-document_date': '2024-01-02',
                                         'documents-0-document': SimpleUploadedFile('alta.pdf', b'%PDF-1.4 x')})
        r = cliente(self.lector).post(self.url(), datos)
        self.assertRedirects(r, reverse('employee_detail', args=[self.eva.pk]))
        doc = EmployeeDocument.objects.get(employee=self.eva)
        self.assertEqual((doc.doc_type, doc.document_date), ('Alta Temprana', datetime.date(2024, 1, 2)))
        self.assertContains(cliente(self.lector).get(self.url()), 'value="Alta Temprana"')       # se ofrece en la lista de tipos


# =========================================================================
# REINGRESO
# =========================================================================
class ReingresoTests(Base):
    """Reingreso de una persona dada de baja: permiso, historial de ingresos y que no quede nada a medias si falla."""

    def setUp(self):
        super().setUp()
        self.motivo = TerminationReasonCatalog.objects.create(name='Renuncia')
        self.baja = legajo(first_name='Luis', last_name='Gómez', email='luis@x.com', employee_leg='102', dni='28333444',
                           cuil='20-28333444-1', is_active=False, termination_date=datetime.date(2024, 12, 31),
                           termination_reason_rel=self.motivo, termination_notes='se mudó', position='Analista')
        self.url = reverse('employee_rehire', args=[self.baja.pk])

    def test_requiere_permiso_de_edicion(self):
        self.assertEqual(cliente(self.lector).get(self.url).status_code, 403)
        self.assertEqual(cliente(self.lector).post(self.url, {'hire_date': '2025-02-01'}).status_code, 403)
        self.assertEqual(EmploymentPeriod.objects.count(), 0)
        self.assertEqual(cliente(self.todo).get(self.url).status_code, 200)

    def test_el_boton_solo_aparece_con_la_baja_y_el_permiso(self):
        seccion = reverse('employee_section', args=[self.baja.pk, 'ingresos'])
        self.assertContains(cliente(self.todo).get(seccion), 'Registrar reingreso')
        self.assertNotContains(cliente(self.lector).get(seccion), 'Registrar reingreso')
        activo = legajo(first_name='Eva', last_name='Soto', email='eva@x.com', employee_leg='201', dni='1', cuil=None)
        self.assertNotContains(cliente(self.todo).get(reverse('employee_section', args=[activo.pk, 'ingresos'])), 'Registrar reingreso')

    def test_registra_el_reingreso_y_deja_el_historial(self):
        puesto = Puesto.objects.create(nombre='Jefe de compras')
        r = cliente(self.todo).post(self.url, {'hire_date': '2025-02-01', 'employee_leg': '400', 'puesto': puesto.pk,
                                                'notes': 'volvió por una mejor oferta'})
        self.assertRedirects(r, reverse('employee_detail', args=[self.baja.pk]))
        self.baja.refresh_from_db()
        self.assertTrue(self.baja.is_active)
        self.assertEqual((self.baja.employee_leg, self.baja.position, self.baja.hire_date), ('400', 'Jefe de compras', datetime.date(2025, 2, 1)))
        self.assertEqual((self.baja.puesto_asignado.puesto, self.baja.puesto_asignado.desde), (puesto, datetime.date(2025, 2, 1)))
        self.assertIsNone(self.baja.termination_date)
        periodo = EmploymentPeriod.objects.get()
        self.assertEqual((periodo.employee_leg, periodo.position, periodo.termination_date, periodo.termination_notes),
                         ('102', 'Analista', datetime.date(2024, 12, 31), 'se mudó'))
        self.assertEqual(periodo.termination_reason_rel, self.motivo)
        self.assertEqual(periodo.notes, 'volvió por una mejor oferta')
        # la persona se sigue encontrando por el número viejo
        r = cliente(self.todo).get(reverse('employee_list'), {'q': '102'})
        self.assertContains(r, 'legajo anterior: 102')
        self.assertContains(cliente(self.todo).get(reverse('employee_section', args=[self.baja.pk, 'ingresos'])), 'volvió por una mejor oferta')

    def test_sin_cambiar_legajo_ni_puesto(self):
        cliente(self.todo).post(self.url, {'hire_date': '2025-02-01'})
        self.baja.refresh_from_db()
        self.assertEqual((self.baja.employee_leg, self.baja.position), ('102', 'Analista'))

    def test_fecha_anterior_al_egreso(self):
        r = cliente(self.todo).post(self.url, {'hire_date': '2024-06-01'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'posterior a la fecha de egreso')
        self.assertEqual(EmploymentPeriod.objects.count(), 0)
        self.baja.refresh_from_db()
        self.assertFalse(self.baja.is_active)

    def test_legajo_nuevo_repetido_no_deja_nada_a_medias(self):
        legajo(first_name='Eva', last_name='Soto', email='eva@x.com', employee_leg='500', dni='27555666', cuil='27-27555666-9')
        r = cliente(self.todo).post(self.url, {'hire_date': '2025-02-01', 'employee_leg': '500'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(EmploymentPeriod.objects.count(), 0)          # el período archivado se deshizo con el error
        self.baja.refresh_from_db()
        self.assertFalse(self.baja.is_active)
        self.assertEqual(self.baja.employee_leg, '102')

    def test_un_legajo_activo_no_se_reingresa(self):
        activo = legajo(first_name='Eva', last_name='Soto', email='eva@x.com', employee_leg='201', dni='27555666', cuil=None)
        r = cliente(self.todo).post(reverse('employee_rehire', args=[activo.pk]), {'hire_date': '2025-02-01'})
        self.assertRedirects(r, reverse('employee_detail', args=[activo.pk]))
        self.assertEqual(EmploymentPeriod.objects.count(), 0)


# =========================================================================
# ADMINISTRACIÓN
# =========================================================================
class AdminTests(Base):
    """Administración de Django: lo reservado y los recibos siguen protegidos por permiso también ahí."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ana = legajo_completo()
        cls.super = User.objects.create_superuser('admin', 'a@x.com', CLAVE)
        base = ('view_employee', 'change_employee', 'view_payslip')
        cls.staff = usuario('staff', *base, staff=True)
        cls.staff_reservados = usuario('staff2', *base, 'view_sensitive', staff=True)
        cls.staff_recibos = usuario('staff3', *base, 'view_payslips', staff=True)

    def test_el_admin_del_legajo_oculta_los_reservados_sin_permiso(self):
        url = reverse('admin:employees_employee_change', args=[self.ana.pk])
        r = cliente(self.staff).get(url)
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        for campo in ('gross_salary', 'cbu', 'medical_notes', 'beneficiary_name', 'legacy_data'):
            self.assertNotIn(f'name="{campo}"', html)
        for valor in RESERVADOS:
            self.assertNotIn(valor, html)
        r = cliente(self.staff_reservados).get(url)
        for campo in ('gross_salary', 'cbu', 'medical_notes', 'legacy_data'):
            self.assertContains(r, f'name="{campo}"')

    def test_el_admin_de_recibos_exige_el_permiso_de_recibos(self):
        lista = reverse('admin:employees_payslip_changelist')
        self.assertEqual(cliente(self.staff).get(lista).status_code, 403)
        self.assertNotContains(cliente(self.staff).get(reverse('admin:index')), 'Recibos de sueldo')
        r = cliente(self.staff_recibos).get(lista)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Sueldo 06/2023')
        self.assertEqual(cliente(self.super).get(lista).status_code, 200)

    def test_todas_las_listas_del_admin_abren(self):
        LeaveType.objects.create(name='Vacaciones', code=1, color='#112233')
        AttendanceRecord.objects.create(employee=self.ana, date=datetime.date(2024, 1, 10), leave_type=LeaveType.objects.get(code=1))
        lote = ExpenseBatch.objects.create(number=7, date=datetime.date(2024, 3, 1))
        ExpenseReport.objects.create(batch=lote, employee=self.ana, amount=Decimal('10.00'))
        c = cliente(self.super)
        modelos = ['employee', 'leavetype', 'attendancerecord', 'attendancedocument', 'payslip', 'expensebatch', 'employeecase',
                   'employeedocument', 'area', 'sector', 'socialwork', 'collectiveagreement', 'terminationreasoncatalog',
                   'absencecertificate']
        for modelo in modelos:
            r = c.get(reverse(f'admin:employees_{modelo}_changelist'))
            self.assertEqual(r.status_code, 200, modelo)
        for modelo in ('employee', 'leavetype', 'attendancerecord', 'payslip', 'expensebatch', 'employeecase', 'employeedocument'):
            self.assertEqual(c.get(reverse(f'admin:employees_{modelo}_add')).status_code, 200, modelo)
        # búsquedas y filtros útiles
        self.assertEqual(c.get(reverse('admin:employees_attendancerecord_changelist'), {'q': 'pérez'}).status_code, 200)
        self.assertEqual(c.get(reverse('admin:employees_attendancerecord_changelist'), {'anio': 2024, 'leave_type__id__exact': 1}).status_code, 200)
        self.assertEqual(c.get(reverse('admin:employees_employee_changelist'), {'ingreso': 2022, 'is_active__exact': 1}).status_code, 200)

    def test_el_legajo_trae_sus_inlines_y_el_lote_sus_rendiciones(self):
        c = cliente(self.super)
        r = c.get(reverse('admin:employees_employee_change', args=[self.ana.pk]))
        for texto in ('Grupo familiar', 'Idiomas', 'Títulos', 'Certificaciones', 'Historial de puestos', 'Historial de ingresos'):
            self.assertContains(r, texto)
        lote = ExpenseBatch.objects.create(number=7)
        r = c.get(reverse('admin:employees_expensebatch_change', args=[lote.pk]))
        self.assertContains(r, 'Rendiciones de viáticos')

    def test_tipos_de_novedad_se_editan_desde_la_lista(self):
        tipo = LeaveType.objects.create(name='Vacaciones', code=1, color='#112233')
        c = cliente(self.super)
        r = c.get(reverse('admin:employees_leavetype_changelist'))
        self.assertContains(r, 'name="form-0-color"')
        self.assertContains(r, 'name="form-0-active"')
        self.assertContains(r, f'/employees/leavetype/{tipo.pk}/change/')
