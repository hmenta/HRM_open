"""Pruebas del comando `migrar_a_postgres` (pasar la base SQLite a PostgreSQL).

Correr:  python manage.py test employees.tests_migrar_a_postgres      (con DEBUG=True o SECRET_KEY definido en el entorno)

  * Las pruebas de la revisión de datos del origen corren con cualquier base: solo leen un SQLite armado para la prueba.
  * Las que copian de verdad necesitan que la base de la aplicación (DATABASE_URL) sea PostgreSQL; con SQLite se saltean.
    Para correrlas:  DATABASE_URL=postgres://usuario:clave@servidor/rrhh python manage.py test employees.tests_migrar_a_postgres

El «origen» es un SQLite nuevo, migrado con el código actual y con datos inventados (claves primarias salteadas a propósito).
"""
import datetime
import io
import os
import shutil
import sqlite3
import tempfile
import uuid
from decimal import Decimal
from unittest import mock, skipUnless

from django.contrib.admin.models import ADDITION, LogEntry
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from recruitment import models as reclutamiento

from . import importer
from . import models as rrhh
from .busqueda import sin_tildes
from .management.commands import migrar_a_postgres as comando
from .tests_pantallas import cliente, usuario

ALIAS = 'sqlite_de_prueba'
EN_POSTGRES = connection.vendor == 'postgresql'
SOLO_POSTGRES = skipUnless(EN_POSTGRES, 'Copia a PostgreSQL: hay que correr las pruebas con DATABASE_URL de PostgreSQL.')

_carpeta = None       # carpeta temporal con el SQLite «plantilla» (migrado y sin datos), compartida por todas las pruebas
_plantilla = None


def setUpModule():
    """Arma una sola vez un SQLite migrado con el código actual (migrar tarda unos segundos)."""
    global _carpeta, _plantilla
    _carpeta = tempfile.mkdtemp(prefix='rrhh-a-postgres-')
    _plantilla = os.path.join(_carpeta, 'plantilla.sqlite3')
    _registrar(_plantilla)
    try:
        call_command('migrate', database=ALIAS, verbosity=0, interactive=False)
    finally:
        _quitar()


def tearDownModule():
    """Borra la carpeta temporal con la plantilla y los orígenes de las pruebas."""
    _quitar()
    shutil.rmtree(_carpeta, ignore_errors=True)


def _registrar(ruta):
    comando.registrar_conexion_sqlite(ALIAS, ruta)


def _quitar():
    comando.quitar_conexion(ALIAS)


def poblar(alias):
    """Datos inventados en el origen. Las claves primarias no son 1, 2, 3...: tienen que viajar tal cual."""
    usuario = User(id=7, username='rrhh7', email='rrhh7@example.com', first_name='Ana', last_name='Pérez')
    usuario.set_password('clave-de-prueba-1234')
    usuario.save(using=alias)
    grupo = Group.objects.using(alias).create(id=50, name='Grupo de prueba')
    ver = Permission.objects.using(alias).get(codename='view_employee')
    grupo.permissions.add(ver)
    usuario.groups.add(grupo)
    usuario.user_permissions.add(Permission.objects.using(alias).get(codename='export_data'))
    rrhh.NoveltyReason.objects.using(alias).create(id=21, name='Enfermedad')

    area = rrhh.Area.objects.using(alias).create(id=30, name='Administración')
    sector = rrhh.Sector.objects.using(alias).create(id=31, name='Sueldos', area_rel=area)
    ana = rrhh.Employee.objects.using(alias).create(
        id=1000, employee_leg='101', dni='30111222', cuil='27-30111222-4', first_name='Ana', last_name='Núñez',
        email='ana@example.com', birth_date=datetime.date(1990, 5, 17), hire_date=datetime.date(2020, 3, 2),
        area_rel=area, sector_rel=sector, gross_salary=Decimal('1234567.50'), position='Técnica',
        legacy_data={'zeta': 1, 'alfa': [1, 2.5, {'c': None}], 'ñandú': 'ü'})
    luis = rrhh.Employee.objects.using(alias).create(
        id=2500, employee_leg='102', first_name='Luis', last_name='Muñoz', is_active=False,
        termination_date=datetime.date(2024, 6, 30), termination_notes='Renuncia')
    tipo = rrhh.LeaveType.objects.using(alias).create(id=12, code=3, name='Vacaciones', color='#112233')
    rrhh.AttendanceRecord.objects.using(alias).create(
        id=5000, employee=ana, date=datetime.date(2025, 1, 10), leave_type=tipo, time_in=datetime.time(9, 5, 30),
        hours='08:00', comments='Con comentario')
    rrhh.AttendanceRecord.objects.using(alias).create(id=5003, employee=luis, date=datetime.date(2025, 1, 11), absence=True)
    certificado = rrhh.AbsenceCertificate.objects.using(alias).create(
        id=40, employee=ana, reason='ENFERMEDAD', start_date=datetime.date(2025, 2, 3), end_date=datetime.date(2025, 2, 5),
        observations='Gripe', leave_type=tipo)
    rrhh.AbsenceCertificateDocument.objects.using(alias).create(id=41, certificate=certificado, file='legajos/101/cert.pdf')
    lote = rrhh.ExpenseBatch.objects.using(alias).create(id=60, number=9, date=datetime.date(2019, 5, 1), total=Decimal('99.99'))
    rrhh.ExpenseReport.objects.using(alias).create(id=61, batch=lote, employee=ana, amount=Decimal('1234.50'), detail='Viaje')
    rrhh.PaySlip.objects.using(alias).create(id=70, employee=ana, label='Sueldo 01/2025', period=datetime.date(2025, 1, 1),
                                             file='legajos/101/recibos/2025/r.pdf', uploaded_by=usuario)
    rrhh.PayslipBatch.objects.using(alias).create(
        id=uuid.UUID('12345678-1234-5678-1234-567812345678'), period=datetime.date(2025, 1, 1), label='Sueldo 01/2025',
        items=[{'nombre': 'a.pdf', 'employee_id': 1000}], summary={'ok': True}, created_by=usuario)
    rrhh.ImportJob.objects.using(alias).create(
        id=uuid.UUID('87654321-4321-8765-4321-876543218765'), kind='novelties', filename='n.csv', content='a;b\n1;2\n',
        headers=['a', 'b'], mapping={'a': 'x'}, created_by=usuario)
    rrhh.Holiday.objects.using(alias).create(id=80, date=datetime.date(2025, 5, 1), name='Día del Trabajador')
    LogEntry.objects.using(alias).create(
        id=90, user=usuario, content_type=ContentType.objects.db_manager(alias).get_for_model(rrhh.Employee), object_id='1000',
        object_repr='Núñez, Ana', action_flag=ADDITION, change_message='Alta')
    puesto = reclutamiento.Position.objects.using(alias).create(id=100, title='Analista', owner=usuario)
    candidato = reclutamiento.Candidate.objects.using(alias).create(id=110, first_name='Eva', last_name='Gómez', email='eva@example.com')
    aplicacion = reclutamiento.Application.objects.using(alias).create(id=120, candidate=candidato, position=puesto,
                                                                       stage_notes={'nuevo': 'ok'})
    reclutamiento.StageLog.objects.using(alias).create(id=130, application=aplicacion, to_stage='nuevo', changed_by=usuario)
    Session.objects.using(alias).create(session_key='abc123', session_data='x', expire_date=timezone.now())
    # Los id de los permisos y los tipos de contenido de este origen difieren de los que armó `migrate` en el destino.
    ContentType.objects.using(alias).create(id=900, app_label='viejo', model='modelo_viejo')
    Permission.objects.using(alias).get(codename='add_holiday').delete()
    nuevo = Permission.objects.using(alias).create(
        id=950, codename='add_holiday', name='Can add feriado', content_type=ContentType.objects.db_manager(alias).get_for_model(rrhh.Holiday))
    grupo.permissions.add(nuevo)


class BaseConOrigen:
    """Copia la plantilla a un archivo nuevo y deja registrada la conexión `ALIAS` para poblarlo y modificarlo."""

    def armar_origen(self, con_datos=True):
        """Crea un SQLite de origen nuevo a partir de la plantilla (con los datos inventados de `poblar` si con_datos) y devuelve su ruta."""
        self.ruta = os.path.join(_carpeta, f'origen-{uuid.uuid4().hex}.sqlite3')
        shutil.copy(_plantilla, self.ruta)
        if con_datos:
            _registrar(self.ruta)
            try:
                poblar(ALIAS)
            finally:
                _quitar()
        self.addCleanup(lambda: os.path.exists(self.ruta) and os.remove(self.ruta))
        return self.ruta

    def sql(self, *instrucciones):
        """Cambia el origen por fuera del ORM (para meter datos que Django nunca guardaría)."""
        cn = sqlite3.connect(self.ruta)
        try:
            for texto in instrucciones:
                cn.execute(texto)
            cn.commit()
        finally:
            cn.close()

    def correr(self, *argumentos):
        """Corre el comando y devuelve (salida, errores, excepción CommandError o None) para poder verificar los mensajes."""
        salida, errores = io.StringIO(), io.StringIO()
        try:
            call_command('migrar_a_postgres', *argumentos, stdout=salida, stderr=errores)
        except CommandError as error:
            return salida.getvalue(), errores.getvalue(), error
        return salida.getvalue(), errores.getvalue(), None


# ====================================================================================================
# Revisión del origen (corre con cualquier base)
# ====================================================================================================
class RevisionDelOrigenTests(BaseConOrigen, SimpleTestCase):
    """La revisión solo lee el SQLite: no hace falta ninguna base de la aplicación."""

    def revisar(self):
        cn = sqlite3.connect(f'file:{self.ruta}?mode=ro', uri=True)
        try:
            return comando.revisar_origen(cn, comando.modelos_a_copiar())
        finally:
            cn.close()

    def texto(self, revision):
        return '\n'.join(revision.lineas())

    def test_un_origen_sano_no_tiene_problemas(self):
        self.armar_origen()
        self.assertFalse(self.revisar())

    def test_un_origen_vacio_tampoco(self):
        self.armar_origen(con_datos=False)
        self.assertFalse(self.revisar())

    def test_textos_largos_nul_y_fechas_invalidas(self):
        self.armar_origen()
        self.sql("UPDATE employees_employee SET last_name = '" + 'x' * 101 + "' WHERE id = 1000",
                 "UPDATE employees_employee SET first_name = 'A' || char(0) || 'B' WHERE id = 2500",
                 "UPDATE employees_employee SET birth_date = '2020-13-45' WHERE id = 1000",
                 "UPDATE employees_employee SET hire_date = 'ayer' WHERE id = 2500",
                 "UPDATE employees_attendancerecord SET time_in = '25:99' WHERE id = 5000")
        revision = self.revisar()
        texto = self.texto(revision)
        self.assertIn('employees_employee.last_name: 1 fila: texto de más de 100 caracteres', texto)
        self.assertIn('(clave primaria: 1000)', texto)
        self.assertIn('employees_employee.first_name', texto)
        self.assertIn('carácter NUL', texto)
        self.assertIn('employees_employee.birth_date: 1 fila: fecha inexistente', texto)
        self.assertIn('employees_employee.hire_date: 1 fila: fecha inválida', texto)
        self.assertIn('employees_attendancerecord.time_in: 1 fila: hora inválida', texto)
        self.assertNotIn('xxxxxxxx', texto)          # los valores nunca se muestran
        self.assertEqual(revision.total(), 5)

    def test_claves_foraneas_huerfanas(self):
        self.armar_origen()
        self.sql("UPDATE employees_attendancerecord SET employee_id = 99999 WHERE id = 5000")
        texto = self.texto(self.revisar())
        self.assertIn('employees_attendancerecord.employee_id: 1 fila: apunta a una fila que no existe en employees_employee', texto)
        self.assertIn('(clave primaria: 5000)', texto)

    def test_numeros_y_json_que_no_entran(self):
        self.armar_origen()
        self.sql("PRAGMA ignore_check_constraints = 1",             # Django pone un CHECK de JSON válido en SQLite
                 "UPDATE employees_employee SET gross_salary = 1e15 WHERE id = 1000",
                 "UPDATE employees_employee SET legacy_data = '{\"a\": \"x\\u0000y\"}' WHERE id = 2500",
                 "UPDATE employees_importjob SET headers = 'esto no es json'",
                 "UPDATE employees_expensebatch SET item_count = 5000000000 WHERE id = 60")
        texto = self.texto(self.revisar())
        self.assertIn('employees_employee.gross_salary: 1 fila: no entra en numeric(14,2)', texto)
        self.assertIn('employees_employee.legacy_data: 1 fila: el JSON contiene el carácter NUL', texto)
        self.assertIn('employees_importjob.headers: 1 fila: JSON inválido', texto)
        self.assertIn('employees_expensebatch.item_count: 1 fila: entero fuera del rango admitido', texto)

    def test_valores_de_otro_tipo_y_nulos_en_columnas_obligatorias(self):
        self.armar_origen()
        self.sql("UPDATE employees_holiday SET name = x'4142' WHERE id = 80")      # un BLOB donde va un texto
        texto = self.texto(self.revisar())
        self.assertIn('employees_holiday.name: 1 fila: no es un texto (es bytes)', texto)

    def test_unicos_repetidos(self):
        """Una base armada a mano, sin el índice único: PostgreSQL no admitiría el valor repetido."""
        cn = sqlite3.connect(':memory:')
        cn.execute('CREATE TABLE employees_holiday (id integer PRIMARY KEY, date date NOT NULL, name varchar(100) NOT NULL, '
                   'active bool NOT NULL)')
        cn.executemany('INSERT INTO employees_holiday VALUES (?, ?, ?, ?)',
                       [(1, '2025-05-01', 'Uno', 1), (2, '2025-05-01', 'Dos', 1), (3, '2025-05-02', 'Tres', 1)])
        revision = comando.revisar_origen(cn, [rrhh.Holiday])
        cn.close()
        texto = self.texto(revision)
        self.assertIn('employees_holiday.date: 1 fila: valores repetidos en un campo que tiene que ser único', texto)

    def test_falta_una_tabla(self):
        self.armar_origen(con_datos=False)
        self.sql('DROP TABLE employees_holiday')
        self.assertIn('employees_holiday: 1 fila: la tabla no existe en el origen', self.texto(self.revisar()))

    def test_el_listado_dice_cuantas_filas_y_junta_las_claves(self):
        revision = comando.Revision()
        for pk in range(1, 9):
            revision.agregar('t', 'c', 'motivo', pk)
        linea = next(revision.lineas())
        self.assertIn('8 filas: motivo', linea)
        self.assertIn('(clave primaria: 1, 2, 3, 4, 5, ...)', linea)

    def test_modelos_a_copiar(self):
        etiquetas = [m._meta.label_lower for m in comando.modelos_a_copiar()]
        for esperado in ('auth.user', 'auth.group', 'auth.permission', 'contenttypes.contenttype', 'admin.logentry',
                         'auth.user_groups', 'auth.user_user_permissions', 'auth.group_permissions', 'employees.employee',
                         'employees.payslipbatch', 'recruitment.application'):
            self.assertIn(esperado, etiquetas)
        self.assertNotIn('sessions.session', etiquetas)                 # las sesiones no se copian
        self.assertNotIn('core.reportes', etiquetas)                    # sin tabla (managed = False)
        self.assertEqual(len(etiquetas), len(set(etiquetas)))
        # los padres van antes que los hijos
        self.assertLess(etiquetas.index('contenttypes.contenttype'), etiquetas.index('auth.permission'))
        self.assertLess(etiquetas.index('employees.employee'), etiquetas.index('employees.attendancerecord'))


# ====================================================================================================
# Copia a PostgreSQL (solo con PostgreSQL)
# ====================================================================================================
@SOLO_POSTGRES
class CopiaAPostgresTests(BaseConOrigen, TestCase):
    """Copia real SQLite → PostgreSQL: claves, campos, secuencias, controles previos, todo-o-nada y verificación.

    Solo corre con PostgreSQL como base de la aplicación.
    """

    def setUp(self):
        self.addCleanup(_quitar)

    def test_copia_todo_conservando_las_claves(self):
        self.armar_origen()
        Session.objects.create(session_key='vieja', session_data='x', expire_date=timezone.now() + datetime.timedelta(days=1))
        salida, errores, error = self.correr(self.ruta)
        self.assertIsNone(error, errores)
        self.assertIn('Migraciones: origen y destino coinciden', salida)
        self.assertIn('se reemplazan por las del origen', salida)
        self.assertIn('auth_group', salida)
        self.assertFalse(Session.objects.exists())              # el destino nunca queda con sesiones
        self.assertIn('TOTAL', salida)
        self.assertNotIn('diferencia', salida)
        # claves y valores
        ana = rrhh.Employee.objects.get(pk=1000)
        self.assertEqual((ana.last_name, ana.gross_salary, ana.birth_date), ('Núñez', Decimal('1234567.50'), datetime.date(1990, 5, 17)))
        self.assertEqual(ana.legacy_data, {'zeta': 1, 'alfa': [1, 2.5, {'c': None}], 'ñandú': 'ü'})
        self.assertEqual(ana.area_rel_id, 30)
        self.assertEqual(rrhh.Employee.objects.get(pk=2500).termination_date, datetime.date(2024, 6, 30))
        self.assertEqual(rrhh.AttendanceRecord.objects.get(pk=5000).time_in, datetime.time(9, 5, 30))
        self.assertEqual(rrhh.PayslipBatch.objects.get(pk=uuid.UUID('12345678-1234-5678-1234-567812345678')).items,
                         [{'nombre': 'a.pdf', 'employee_id': 1000}])
        self.assertTrue(rrhh.ImportJob.objects.filter(pk=uuid.UUID('87654321-4321-8765-4321-876543218765')).exists())
        self.assertEqual(rrhh.PaySlip.objects.get(pk=70).uploaded_by_id, 7)
        # usuarios, grupos y permisos, con sus relaciones
        usuario = User.objects.get(pk=7)
        self.assertTrue(usuario.check_password('clave-de-prueba-1234'))
        self.assertEqual(list(usuario.groups.values_list('pk', flat=True)), [50])
        self.assertEqual(list(usuario.user_permissions.values_list('codename', flat=True)), ['export_data'])
        self.assertTrue(usuario.has_perm('employees.view_employee'))             # por el grupo
        # los permisos y los tipos de contenido son los del ORIGEN (id incluidos), no los que armó migrate en el destino
        self.assertEqual(Permission.objects.get(codename='add_holiday').pk, 950)
        self.assertTrue(ContentType.objects.filter(pk=900, model='modelo_viejo').exists())
        self.assertEqual(LogEntry.objects.get(pk=90).content_type, ContentType.objects.get_for_model(rrhh.Employee))
        self.assertEqual(Group.objects.get(pk=50).permissions.filter(codename='add_holiday').count(), 1)
        # los motivos y los perfiles que sembraron las migraciones en el destino se reemplazan, no se duplican
        self.assertEqual(list(rrhh.NoveltyReason.objects.values_list('pk', 'name')), [(21, 'Enfermedad')])
        self.assertEqual(Group.objects.filter(name__startswith='RRHH').count(), 4)
        # las sesiones no viajan
        self.assertFalse(Session.objects.filter(session_key='abc123').exists())

    def test_la_cantidad_de_filas_coincide_en_todas_las_tablas(self):
        self.armar_origen()
        _registrar(self.ruta)
        try:
            esperadas = {m._meta.label: m._base_manager.using(ALIAS).count() for m in comando.modelos_a_copiar()}
        finally:
            _quitar()
        _salida, errores, error = self.correr(self.ruta)
        self.assertIsNone(error, errores)
        for m in comando.modelos_a_copiar():
            self.assertEqual(m._base_manager.count(), esperadas[m._meta.label], m._meta.label)
        self.assertGreater(esperadas['auth.Permission'], 10)

    def test_las_secuencias_quedan_listas(self):
        self.armar_origen()
        _salida, errores, error = self.correr(self.ruta)
        self.assertIsNone(error, errores)
        nueva = rrhh.Employee.objects.create(first_name='Nueva', last_name='Persona')
        self.assertEqual(nueva.pk, 2501)
        self.assertGreater(User.objects.create_user('otro').pk, 7)
        self.assertGreater(Permission.objects.create(
            codename='otro', name='Otro', content_type=ContentType.objects.get_for_model(rrhh.Holiday)).pk, 950)
        self.assertGreater(ContentType.objects.create(app_label='x', model='y').pk, 900)
        self.assertGreater(Group.objects.create(name='Otro grupo').pk, 50)

    def test_los_campos_automaticos_no_se_pisan(self):
        """created_at (auto_now_add) viaja con la fecha del origen y no con la de hoy."""
        self.armar_origen()
        self.sql("UPDATE employees_employee SET created_at = '2019-01-02 03:04:05.678901' WHERE id = 1000",
                 "UPDATE recruitment_candidate SET updated_at = '2018-05-06 07:08:09.123456' WHERE id = 110")
        _salida, errores, error = self.correr(self.ruta)
        self.assertIsNone(error, errores)
        self.assertEqual(rrhh.Employee.objects.get(pk=1000).created_at,
                         datetime.datetime(2019, 1, 2, 3, 4, 5, 678901, tzinfo=datetime.timezone.utc))
        self.assertEqual(reclutamiento.Candidate.objects.get(pk=110).updated_at,
                         datetime.datetime(2018, 5, 6, 7, 8, 9, 123456, tzinfo=datetime.timezone.utc))

    def test_con_datos_del_usuario_en_el_destino_se_niega(self):
        self.armar_origen()
        rrhh.Employee.objects.create(first_name='Ya', last_name='Estaba', employee_leg='999')
        _salida, errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('ya tiene datos', str(error))
        self.assertIn('--vaciar', str(error))
        self.assertEqual(rrhh.Employee.objects.count(), 1)
        self.assertFalse(rrhh.Employee.objects.filter(pk=1000).exists())

    def test_vaciar_reemplaza_lo_que_haya(self):
        self.armar_origen()
        rrhh.Employee.objects.create(first_name='Ya', last_name='Estaba', employee_leg='999')
        User.objects.create_user('previo')
        Group.objects.create(name='Perfil armado a mano')
        Session.objects.create(session_key='vieja', session_data='x', expire_date=timezone.now() + datetime.timedelta(days=1))
        _salida, errores, error = self.correr(self.ruta, '--vaciar')
        self.assertIsNone(error, errores)
        self.assertFalse(Session.objects.exists())
        self.assertFalse(Group.objects.filter(name='Perfil armado a mano').exists())
        self.assertEqual(sorted(rrhh.Employee.objects.values_list('pk', flat=True)), [1000, 2500])
        self.assertEqual(list(User.objects.values_list('username', flat=True)), ['rrhh7'])

    def test_las_tablas_sembradas_cambiadas_a_mano_no_se_pierden_sin_aviso(self):
        self.armar_origen()
        Group.objects.create(name='Perfil armado a mano')
        rrhh.NoveltyReason.objects.create(name='Motivo propio')
        _salida, _errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('auth_group', str(error))
        self.assertIn('employees_noveltyreason', str(error))
        self.assertIn('--vaciar', str(error))
        self.assertNotIn('auth_permission', str(error))
        self.assertTrue(Group.objects.filter(name='Perfil armado a mano').exists())
        self.assertFalse(rrhh.Employee.objects.exists())

    def test_un_permiso_de_un_perfil_cambiado_a_mano_tambien_se_detecta(self):
        self.armar_origen()
        perfil = Group.objects.get(name='RRHH · Consulta')
        perfil.permissions.add(Permission.objects.get(codename='add_employee'))
        self.assertEqual(comando.sembradas_que_difieren('default'), ['auth_group_permissions'])
        Group.objects.get(name='RRHH · Consulta').permissions.remove(Permission.objects.get(codename='add_employee'))
        self.assertEqual(comando.sembradas_que_difieren('default'), [])

    def test_los_controles_se_repiten_dentro_de_la_transaccion(self):
        """Si alguien carga datos entre el control previo y el comienzo de la copia, no se pisan."""
        self.armar_origen()
        registrar = comando.Command._registrar_alias_origen

        def registrar_y_cargar(comando_, ruta):
            rrhh.Employee.objects.create(first_name='Llegó', last_name='Tarde', employee_leg='888')
            registrar(comando_, ruta)

        with mock.patch.object(comando.Command, '_registrar_alias_origen', registrar_y_cargar):
            _salida, _errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('ya tiene datos', str(error))
        self.assertEqual(list(rrhh.Employee.objects.values_list('employee_leg', flat=True)), ['888'])

    def test_solo_revisar_no_escribe_nada(self):
        self.armar_origen()
        salida, errores, error = self.correr(self.ruta, '--solo-revisar')
        self.assertIsNone(error, errores)
        self.assertIn('No se escribió nada', salida)
        self.assertEqual(rrhh.Employee.objects.count(), 0)
        self.assertFalse(User.objects.exists())

    def test_con_problemas_en_el_origen_no_copia_nada_y_lista_todo(self):
        self.armar_origen()
        self.sql("UPDATE employees_employee SET last_name = '" + 'x' * 101 + "' WHERE id = 1000",
                 "UPDATE employees_employee SET birth_date = '2020-13-45' WHERE id = 2500",
                 "UPDATE employees_attendancerecord SET employee_id = 99999 WHERE id = 5003")
        _salida, errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('3 problema(s)', errores)
        self.assertIn('employees_employee.last_name', errores)
        self.assertIn('employees_employee.birth_date', errores)
        self.assertIn('employees_attendancerecord.employee_id', errores)
        self.assertEqual(rrhh.Employee.objects.count(), 0)

    def test_migraciones_distintas_abortan(self):
        self.armar_origen()
        self.sql("DELETE FROM django_migrations WHERE app = 'employees' AND name = '0026_orden_con_vacios_al_final'")
        _salida, _errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('no coinciden', str(error))
        self.assertIn('employees.0026_orden_con_vacios_al_final', str(error))
        self.assertEqual(rrhh.Employee.objects.count(), 0)

    def test_origen_inexistente_o_que_no_es_sqlite(self):
        _salida, _errores, error = self.correr(os.path.join(_carpeta, 'no-existe.sqlite3'))
        self.assertIn('No existe el archivo', str(error))
        falso = os.path.join(_carpeta, 'falso.sqlite3')
        with open(falso, 'wb') as f:
            f.write(b'esto no es una base de datos' * 100)
        _salida, _errores, error = self.correr(falso)
        self.assertIsNotNone(error)
        self.assertIn('no es una base SQLite', str(error))

    def test_si_la_verificacion_encuentra_una_diferencia_se_revierte_todo(self):
        self.armar_origen()
        copiar_de_verdad = comando.copiar_modelo

        def copiar_mal(modelo, alias_origen, destino):
            n = copiar_de_verdad(modelo, alias_origen, destino)
            if modelo is rrhh.Employee:           # un dato que cambia en el camino
                with destino.cursor() as cursor:
                    cursor.execute("UPDATE employees_employee SET last_name = 'Alterado' WHERE id = 1000")
            return n

        with mock.patch.object(comando, 'copiar_modelo', copiar_mal):
            salida, errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('diferencia', str(error))
        self.assertIn('se revirtió todo', str(error))
        self.assertIn('pk=1000: difieren los campos last_name', errores)
        self.assertNotIn('Alterado', errores + salida)                    # no se muestran valores
        self.assertEqual(rrhh.Employee.objects.count(), 0)               # nada quedó guardado
        self.assertFalse(User.objects.exists())

    def test_la_verificacion_detecta_filas_que_faltan_y_sobran(self):
        self.armar_origen()
        copiar_de_verdad = comando.copiar_modelo

        def copiar_mal(modelo, alias_origen, destino):
            n = copiar_de_verdad(modelo, alias_origen, destino)
            if modelo is rrhh.Area:
                with destino.cursor() as cursor:
                    cursor.execute("INSERT INTO employees_area (id, name) VALUES (777, 'Fantasma')")
            if modelo is rrhh.Holiday:
                with destino.cursor() as cursor:
                    cursor.execute('DELETE FROM employees_holiday')
            return n

        with mock.patch.object(comando, 'copiar_modelo', copiar_mal):
            _salida, errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('la cantidad de filas no coincide: origen 1, destino 2', errores)
        self.assertIn('pk=80: la fila no está en el destino', errores)

    def test_una_clave_foranea_rota_se_detecta_antes_de_confirmar(self):
        """Aunque el origen no se haya revisado bien, PostgreSQL controla las claves foráneas dentro de la misma transacción."""
        self.armar_origen()
        self.sql("UPDATE employees_attendancerecord SET employee_id = 99999 WHERE id = 5000")
        with mock.patch.object(comando, 'revisar_origen', lambda *a, **k: comando.Revision()):
            _salida, _errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('PostgreSQL rechazó los datos', str(error))
        self.assertIn('se revirtió todo', str(error))
        self.assertEqual(rrhh.Employee.objects.count(), 0)

    def test_si_el_destino_no_es_postgres_avisa(self):
        self.armar_origen(con_datos=False)
        with mock.patch.object(connections['default'].__class__, 'vendor', 'sqlite'):
            _salida, _errores, error = self.correr(self.ruta)
        self.assertIn('no es PostgreSQL', str(error))


@skipUnless(not EN_POSTGRES, 'Con SQLite como base de la aplicación el comando se niega a correr.')
class ConSqliteComoDestinoTests(BaseConOrigen, TestCase):
    """Con SQLite como base de la aplicación (la configuración por defecto) el comando tiene que negarse a correr."""
    def test_se_niega_a_copiar_si_la_base_no_es_postgres(self):
        self.armar_origen(con_datos=False)
        _salida, _errores, error = self.correr(self.ruta)
        self.assertIsNotNone(error)
        self.assertIn('no es PostgreSQL', str(error))


# ====================================================================================================
# Que la aplicación se comporte igual con SQLite y con PostgreSQL
# ====================================================================================================
class CompatibilidadConPostgresTests(TestCase):
    """Cosas que SQLite toleraba o resolvía distinto y que tienen que dar el mismo resultado en las dos bases."""

    def persona(self, n, **extra):
        """Crea un legajo de prueba con datos distintos según `n`."""
        datos = {'first_name': f'Nombre{n}', 'last_name': f'Apellido{n}', 'employee_leg': str(100 + n), 'dni': f'3011{n:04d}'}
        datos.update(extra)
        return rrhh.Employee.objects.create(**datos)

    def orden(self, orden):
        """Apellidos en el orden en que el listado de legajos los muestra para ese criterio (`?orden=`)."""
        r = cliente(usuario('lector_' + orden)).get(reverse('employee_list'), {'orden': orden})
        return [e.last_name for e in r.context['page']]

    def test_las_fechas_vacias_van_al_final_en_el_orden_descendente(self):
        self.persona(1, last_name='Antigua', hire_date=datetime.date(2020, 1, 1), termination_date=datetime.date(2022, 1, 1))
        self.persona(2, last_name='SinFechas')
        self.persona(3, last_name='Nueva', hire_date=datetime.date(2021, 1, 1), termination_date=datetime.date(2023, 1, 1))
        self.assertEqual(self.orden('ingreso'), ['Nueva', 'Antigua', 'SinFechas'])
        self.assertEqual(self.orden('egreso'), ['Nueva', 'Antigua', 'SinFechas'])

    def test_el_legajo_vacio_va_primero_y_los_numeros_por_largo(self):
        self.persona(1, last_name='A', employee_leg=None, dni=None)
        self.persona(2, last_name='B', employee_leg='10')
        self.persona(3, last_name='C', employee_leg='9')
        self.persona(4, last_name='D', employee_leg='2')
        self.assertEqual(self.orden('legajo'), ['A', 'D', 'C', 'B'])

    def test_el_orden_por_apellido_compara_byte_a_byte(self):
        """Sin COLLATE «C» PostgreSQL (en_US) ignora los espacios y «De la Cruz» quedaría después de «Delgado»."""
        for n, apellido in enumerate(['Delgado', 'De la Cruz', 'Álvarez', 'Zárate', 'de Marco'], start=1):
            self.persona(n, last_name=apellido)
        self.assertEqual(self.orden('apellido'), ['Álvarez', 'De la Cruz', 'de Marco', 'Delgado', 'Zárate'])

    def test_los_modelos_ordenan_los_vacios_al_final(self):
        ana = self.persona(1)
        rrhh.EmploymentPeriod.objects.create(employee=ana, hire_date=None, position='sin fecha')
        rrhh.EmploymentPeriod.objects.create(employee=ana, hire_date=datetime.date(2010, 1, 1), position='vieja')
        rrhh.EmploymentPeriod.objects.create(employee=ana, hire_date=datetime.date(2015, 1, 1), position='nueva')
        self.assertEqual([p.position for p in ana.employment_history.all()], ['nueva', 'vieja', 'sin fecha'])
        rrhh.PaySlip.objects.create(employee=ana, label='a', period=None, file='a.pdf')
        rrhh.PaySlip.objects.create(employee=ana, label='b', period=datetime.date(2024, 1, 1), file='b.pdf')
        self.assertEqual(list(ana.payslips.values_list('label', flat=True)), ['b', 'a'])
        lote_sin_fecha = rrhh.ExpenseBatch.objects.create(number=1)
        lote = rrhh.ExpenseBatch.objects.create(number=2, date=datetime.date(2020, 1, 1))
        self.assertEqual(list(rrhh.ExpenseBatch.objects.all()), [lote, lote_sin_fecha])

    def test_un_csv_con_caracteres_nulos_se_rechaza(self):
        """PostgreSQL no guarda NUL en un texto: se avisa al subir el archivo y no al guardar (error 500)."""
        with self.assertRaises(importer.ErrorArchivo):
            importer.leer_archivo(b'Legajo;Nombre\n1;Ana\x00Maria\n', 100)
        with self.assertRaises(importer.ErrorArchivo):
            importer.leer_archivo('Legajo;Nombre\n1;Ana\x00Maria\n'.encode('utf-16'), 100)

    def test_la_busqueda_sin_tildes_encuentra_con_cualquier_grafia(self):
        jose = self.persona(1, last_name='Núñez', first_name='José').pk
        angeles = self.persona(2, last_name='Gómez', first_name='ÁNGELES').pk
        encontrados = lambda campo, texto: list(rrhh.Employee.objects.filter(
            **{f'{campo}__sin_tildes__contains': sin_tildes(texto)}).values_list('pk', flat=True))
        self.assertEqual(encontrados('last_name', 'NUNEZ'), [jose])
        self.assertEqual(encontrados('last_name', 'núñ'), [jose])
        self.assertEqual(encontrados('first_name', 'angeles'), [angeles])
        self.assertEqual(encontrados('first_name', 'jose'), [jose])
        self.assertEqual(encontrados('last_name', 'zzz'), [])

    @SOLO_POSTGRES
    def test_sin_tildes_de_postgresql_da_lo_mismo_que_la_de_python(self):
        muestras = ['Núñez', '  ÁÉÍÓÚ Üü Ñandú  ', 'Martín', '', ' ', 'Straße', 'STRASSE', 'ẞ', 'Σίσυφος', 'ΟΔΟΣ', 'İstanbul', 'ıi',
                    'ﬁn', '²', 'Ａｂｃ', 'e\u0301', 'a\u00a0b', 'a\t\n  b', '\u2003x\u2003', 'đurđević', 'Łódź', 'Ørsted',
                    "O'Brien", 'O\u2019Brien', 'Åström', 'Çelik', 'François', 'Bj\u00f6rk', 'Nguyễn', 'García-Márquez', '1ro. A',
                    'a\x1cb\x85c\x1f', 'ǅ', 'ŉ', 'ǆ', 'ǈ', 'Ĳ', 'ſ', 'K', 'Å', 'ñ' * 5]
        with connection.cursor() as cursor:
            for texto in muestras:
                cursor.execute('SELECT sin_tildes(%s)', [texto])
                self.assertEqual(cursor.fetchone()[0], sin_tildes(texto), repr(texto))
            cursor.execute('SELECT sin_tildes(NULL)')
            self.assertIsNone(cursor.fetchone()[0])
