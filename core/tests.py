"""Pruebas de `core`: perfiles de permisos (core/perfiles.py), cálculo de reportes (core/reportes.py), vistas y Excel.

Los reportes se prueban con datos chicos de resultado conocido (enero a marzo de 2026), por eso las fechas son fijas.
Correr:  python manage.py test core
"""
import datetime
import io
from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from core import perfiles, reportes
from core.reportes_excel import texto_seguro
from employees.models import Area, AttendanceRecord, Employee, EmploymentPeriod, LeaveType, Sector
from recruitment.models import Application, Candidate, Position

D = datetime.date


def claves(grupo):
    """Conjunto de permisos del grupo, como «app.codename»."""
    return {f'{p.content_type.app_label}.{p.codename}' for p in grupo.permissions.select_related('content_type')}


class PerfilesTests(TestCase):
    """Perfiles de permisos de RRHH (core/perfiles.py): qué incluye cada uno y cómo se sincronizan."""
    def test_los_cinco_perfiles_se_crean_al_migrar(self):
        self.assertEqual(set(Group.objects.filter(name__startswith='RRHH · ').values_list('name', flat=True)), set(perfiles.NOMBRES_PERFILES))

    def test_permiso_ver_reportes(self):
        p = Permission.objects.get(content_type__app_label='core', codename='view_reports')
        self.assertEqual(p.name, 'Puede ver reportes')

    def test_administracion_tiene_todo_rrhh_y_nada_de_usuarios(self):
        c = claves(Group.objects.get(name=perfiles.PERFIL_ADMINISTRACION))
        for esperado in ('employees.view_sensitive', 'employees.view_payslips', 'employees.export_data', 'employees.add_employee',
                         'employees.delete_employee', 'recruitment.delete_candidate', 'core.view_reports'):
            self.assertIn(esperado, c)
        self.assertFalse([k for k in c if k.split('.')[0] not in ('employees', 'recruitment', 'core', 'puestos')])
        self.assertIn('puestos.change_puesto', c)
        self.assertFalse([k for k in c if k.startswith('compensaciones.')])         # los datos de compensaciones tienen su propio perfil
        self.assertNotIn('auth.change_user', c)
        total = Permission.objects.filter(content_type__app_label__in=('employees', 'recruitment', 'core', 'puestos')).count()
        self.assertEqual(len(c), total)

    def test_operacion_carga_pero_no_ve_lo_reservado(self):
        c = claves(Group.objects.get(name=perfiles.PERFIL_OPERACION))
        for esperado in ('employees.view_employee', 'employees.add_employee', 'employees.change_employee',
                         'employees.add_attendancerecord', 'employees.change_attendancerecord', 'employees.add_absencecertificate',
                         'employees.add_expensebatch', 'employees.add_expensereport', 'employees.view_leavetype', 'employees.view_noveltyreason', 'core.view_reports'):
            self.assertIn(esperado, c)
        for prohibido in ('employees.view_sensitive', 'employees.view_payslips', 'employees.export_data',
                          'employees.view_payslip', 'employees.add_payslip', 'employees.delete_employee',
                          'employees.change_leavetype', 'employees.change_noveltyreason', 'employees.add_noveltyreason'):
            self.assertNotIn(prohibido, c)
        self.assertFalse([k for k in c if k.startswith('recruitment.')])
        self.assertFalse([k for k in c if k.split('.')[1].startswith('delete_')])

    def test_reclutamiento(self):
        c = claves(Group.objects.get(name=perfiles.PERFIL_RECLUTAMIENTO))
        for esperado in ('recruitment.add_candidate', 'recruitment.view_candidate', 'recruitment.change_candidate',
                         'recruitment.add_position', 'recruitment.change_position', 'recruitment.view_application',
                         'recruitment.change_application'):
            self.assertIn(esperado, c)
        self.assertNotIn('recruitment.delete_candidate', c)
        self.assertFalse([k for k in c if k.startswith('employees.')])

    def test_consulta_solo_ver(self):
        c = claves(Group.objects.get(name=perfiles.PERFIL_CONSULTA))
        self.assertIn('employees.view_employee', c)
        self.assertIn('recruitment.view_candidate', c)
        self.assertFalse([k for k in c if not k.split('.')[1].startswith('view_')])
        for prohibido in ('employees.view_sensitive', 'employees.view_payslips', 'employees.view_payslip', 'employees.view_importjob',
                          'core.view_reports'):
            self.assertNotIn(prohibido, c)

    def test_un_usuario_con_el_perfil_tiene_los_permisos_reales(self):
        u = User.objects.create_user('op', password='x' * 12)
        u.groups.add(Group.objects.get(name=perfiles.PERFIL_OPERACION))
        self.assertTrue(u.has_perm('employees.add_employee'))
        self.assertTrue(u.has_perm('core.view_reports'))
        self.assertFalse(u.has_perm('employees.view_payslips'))
        self.assertFalse(u.has_perm('employees.export_data'))

    def test_idempotente(self):
        antes = {g.name: claves(g) for g in Group.objects.all()}
        for _ in range(2):
            for nombre, (creado, agregados, quitados) in perfiles.asegurar_perfiles().items():
                self.assertEqual((creado, agregados, quitados), (False, 0, 0), nombre)
        self.assertEqual(antes, {g.name: claves(g) for g in Group.objects.all()})
        self.assertEqual(Group.objects.filter(name__startswith='RRHH · ').count(), 5)

    def test_no_toca_usuarios_ni_otros_grupos(self):
        otro = Group.objects.create(name='Otro grupo')
        otro.permissions.add(Permission.objects.get(codename='view_employee'))
        u = User.objects.create_user('uno', password='x' * 12, is_staff=True)
        u.user_permissions.add(Permission.objects.get(codename='export_data'))
        u.groups.add(otro)
        perfiles.asegurar_perfiles(exacto=True)
        call_command('asegurar_perfiles', '--exacto', stdout=io.StringIO())
        u.refresh_from_db()
        self.assertTrue(u.is_staff and not u.is_superuser)
        self.assertEqual(set(u.user_permissions.values_list('codename', flat=True)), {'export_data'})
        self.assertEqual(list(u.groups.values_list('name', flat=True)), ['Otro grupo'])
        self.assertEqual(claves(otro), {'employees.view_employee'})

    def test_migrate_no_pisa_ajustes_pero_el_comando_si_completa(self):
        g = Group.objects.get(name=perfiles.PERFIL_OPERACION)
        quitado = Permission.objects.get(content_type__app_label='employees', codename='add_expensebatch')
        g.permissions.remove(quitado)
        extra = Permission.objects.get(content_type__app_label='employees', codename='view_payslips')
        g.permissions.add(extra)
        perfiles.asegurar_perfiles(solo_nuevos=True)               # lo que hace migrate
        self.assertNotIn('employees.add_expensebatch', claves(g))
        self.assertIn('employees.view_payslips', claves(g))
        call_command('asegurar_perfiles', stdout=io.StringIO())    # agrega lo que falta, no saca
        self.assertIn('employees.add_expensebatch', claves(g))
        self.assertIn('employees.view_payslips', claves(g))
        call_command('asegurar_perfiles', '--exacto', stdout=io.StringIO())
        self.assertNotIn('employees.view_payslips', claves(g))

    def test_funciona_aunque_los_permisos_y_perfiles_no_existan(self):
        Group.objects.filter(name__startswith='RRHH · ').delete()
        Permission.objects.filter(content_type__app_label__in=('employees', 'recruitment', 'core', 'puestos', 'compensaciones')).delete()
        self.assertFalse(Permission.objects.filter(codename='view_sensitive').exists())
        perfiles.asegurar_perfiles(solo_nuevos=True)
        self.assertTrue(Permission.objects.filter(codename='view_sensitive').exists())
        self.assertIn('employees.view_sensitive', claves(Group.objects.get(name=perfiles.PERFIL_ADMINISTRACION)))
        self.assertNotIn('employees.view_sensitive', claves(Group.objects.get(name=perfiles.PERFIL_OPERACION)))


# ------------------------------------------------------------------------------------------------
# Reportes
# ------------------------------------------------------------------------------------------------
def persona(apellido, ingreso, egreso=None, activo=None, **kw):
    """Crea un legajo de prueba. Si no se indica `activo`, queda activo solo cuando no tiene fecha de egreso."""
    return Employee.objects.create(first_name='X', last_name=apellido, hire_date=ingreso, termination_date=egreso,
                                   is_active=(egreso is None) if activo is None else activo, **kw)


class ReportesCalculoTests(TestCase):
    """Datos chicos con resultado conocido: enero a marzo de 2026."""

    @classmethod
    def setUpTestData(cls):
        area, sector = Area.objects.create(name='Operaciones'), None
        sector = Sector.objects.create(name='Depósito', area_rel=area)
        cls.a = persona('A', D(2025, 6, 1), area_rel=area, sector_rel=sector)
        cls.b = persona('B', D(2025, 1, 10), D(2026, 2, 15))
        cls.c = persona('C', D(2026, 3, 10), area_rel=area)
        cls.d = persona('D', None)                                   # sin fecha de ingreso
        cls.e = persona('E', D(2025, 3, 1), D(2026, 3, 20))
        cls.f = persona('F', D(2026, 4, 1))                          # ingresa después del período
        ausencia = LeaveType.objects.create(name='Enfermedad', marks_absence=True)
        tarde = LeaveType.objects.create(name='Llegada tarde', marks_late=True)
        cls.ausencia = ausencia
        for persona_, fecha, tipo in [(cls.a, D(2026, 1, 5), ausencia), (cls.b, D(2026, 1, 6), ausencia),
                                      (cls.a, D(2026, 1, 10), ausencia),      # sábado: no es día hábil
                                      (cls.a, D(2026, 2, 9), ausencia),       # lunes
                                      (cls.a, D(2026, 1, 7), tarde), (cls.c, D(2026, 3, 11), tarde)]:
            AttendanceRecord.objects.create(employee=persona_, date=fecha, leave_type=tipo)
        AttendanceRecord.objects.create(employee=cls.a, date=D(2026, 2, 10), late_arrival=True)

    def calcular(self, desde=D(2026, 1, 1), hasta=D(2026, 3, 31)):
        return reportes.armar_reportes(desde, hasta)

    def test_dotacion_rotacion_e_ingresos(self):
        r = self.calcular()
        self.assertEqual((r['dotacion_inicio'], r['dotacion_fin']), (3, 2))     # A, B, E  ->  A, C
        self.assertEqual(r['dotacion_promedio'], 2.5)
        self.assertEqual((r['ingresos'], r['egresos']), (1, 2))
        self.assertEqual(r['rotacion'], 80.0)                                   # 2 bajas / 2,5
        self.assertEqual([(m['ingresos'], m['egresos'], m['dotacion']) for m in r['meses']], [(0, 0, 3), (0, 1, 2), (1, 1, 2)])
        self.assertEqual((r['sin_ingreso'], r['sin_ingreso_con_baja']), (1, 0))

    def test_legajo_sin_ingreso_queda_afuera_y_se_cuenta_aparte(self):
        persona('G', None, D(2026, 2, 1))                                         # baja en el período, sin ingreso
        r = self.calcular()
        self.assertEqual((r['sin_ingreso'], r['sin_ingreso_con_baja']), (2, 1))
        self.assertEqual(r['egresos'], 2)
        self.assertEqual(r['rotacion'], 80.0)

    def test_reingreso_cuenta_el_periodo_anterior(self):
        EmploymentPeriod.objects.create(employee=self.c, hire_date=D(2024, 1, 1), termination_date=D(2026, 1, 20))
        r = self.calcular()
        self.assertEqual(r['egresos'], 3)
        self.assertEqual(r['dotacion_inicio'], 4)
        self.assertEqual(r['dotacion_fin'], 2)

    def test_ausentismo_por_dias_habiles(self):
        r = self.calcular()
        ene, feb, mar = r['meses']
        self.assertEqual((ene['habiles'], feb['habiles'], mar['habiles']), (22, 20, 22))
        self.assertEqual((ene['ausencias'], feb['ausencias'], mar['ausencias']), (2, 1, 0))   # el sábado no cuenta
        self.assertEqual(ene['ausentismo'], round(100 * 2 / (22 * 3), 2))
        self.assertEqual(feb['ausentismo'], round(100 * 1 / (20 * 2), 2))
        self.assertEqual(mar['ausentismo'], 0.0)
        self.assertEqual(r['ausencias'], 3)
        self.assertEqual(r['ausentismo'], round(100 * 3 / (22 * 3 + 20 * 2 + 22 * 2), 2))
        self.assertEqual([m['tardes'] for m in r['meses']], [1, 1, 1])
        self.assertEqual(r['tardes'], 3)

    def test_feriados_se_restan_si_existen(self):
        with mock.patch('core.reportes.feriados_activos', return_value=({D(2026, 2, 9), D(2026, 3, 8)}, True)):  # lunes y domingo
            r = self.calcular()
        feb = r['meses'][1]
        self.assertEqual(feb['habiles'], 19)
        self.assertEqual(feb['ausencias'], 0)                       # la ausencia caía en el feriado
        self.assertEqual(r['meses'][2]['habiles'], 22)              # el feriado en domingo no cambia nada
        self.assertTrue(r['hay_feriados'])

    def test_con_el_modelo_holiday_real(self):
        from employees.models import Holiday
        Holiday.objects.create(date=D(2026, 2, 9), name='Feriado')
        Holiday.objects.create(date=D(2026, 2, 16), name='Desactivado', active=False)
        r = self.calcular()
        feb = r['meses'][1]
        self.assertEqual((feb['habiles'], feb['ausencias']), (19, 0))
        self.assertEqual(r['feriados_en_periodo'], 1)

    def test_sin_modelo_de_feriados_no_falla(self):
        with mock.patch('core.reportes.apps.get_model', side_effect=LookupError):
            self.assertEqual(reportes.feriados_activos(D(2026, 1, 1), D(2026, 1, 31)), (set(), False))

    def test_area_y_sector(self):
        r = self.calcular()
        self.assertEqual({(a['nombre'], a['n']) for a in r['areas']}, {('Operaciones', 2), ('Sin área asignada', 2)})   # A y C | D y F
        self.assertEqual({(s['nombre'], s['n']) for s in r['sectores']}, {('Depósito', 1), ('Sin sector asignado', 3)})
        self.assertEqual(r['activos_hoy'], 4)                      # A, C, D, F

    def test_seleccion(self):
        pos = Position.objects.create(title='Analista', client='Finanzas')
        Position.objects.create(title='Vieja', status=Position.Status.CLOSED)
        for i, etapa in enumerate(['nuevo', 'nuevo', 'contratado']):
            cand = Candidate.objects.create(first_name='P', last_name=str(i), email=f'p{i}@x.com')
            Application.objects.create(candidate=cand, position=pos, stage=etapa)
        hoy = timezone.localdate()
        r = self.calcular(hoy - datetime.timedelta(days=30), hoy)
        cuenta = {e['etapa']: e['n'] for e in r['embudo']}
        self.assertEqual((cuenta['Nuevo'], cuenta['Contratado'], cuenta['Oferta']), (2, 1, 0))
        self.assertEqual(r['postulaciones'], 3)
        self.assertEqual(r['busquedas_abiertas'], 1)
        self.assertEqual(r['busquedas'], [{'titulo': 'Analista', 'cliente': 'Finanzas', 'postulaciones': 3}])
        self.assertEqual(self.calcular(D(2020, 1, 1), D(2020, 1, 31))['postulaciones'], 0)

    def test_cantidad_de_consultas_fija(self):
        """Agregar legajos y novedades no cambia la cantidad de consultas a la base (no hay consultas por fila)."""
        with CaptureQueriesContext(connection) as pocas:
            self.calcular()
        for i in range(25):
            persona(f'N{i}', D(2025, 1, 1) + datetime.timedelta(days=i), area_rel=Area.objects.first())
            AttendanceRecord.objects.create(employee=self.a, date=D(2026, 1, 12) + datetime.timedelta(days=i), leave_type=self.ausencia)
        with CaptureQueriesContext(connection) as muchas:
            self.calcular()
        self.assertEqual(len(pocas), len(muchas))

    def test_periodo_por_defecto_y_validacion(self):
        self.assertEqual(reportes.leer_periodo({}, D(2026, 12, 9))[:2], (D(2026, 1, 1), D(2026, 12, 9)))
        self.assertEqual(len(reportes.meses_del_periodo(D(2026, 1, 1), D(2026, 12, 9))), 12)
        desde, hasta, avisos = reportes.leer_periodo({'desde': '2026-05-01', 'hasta': '2026-03-01'}, D(2026, 12, 9))
        self.assertEqual((desde, hasta), (D(2026, 3, 1), D(2026, 5, 1)))
        self.assertTrue(avisos)
        desde, hasta, avisos = reportes.leer_periodo({'desde': 'basura'}, D(2026, 12, 9))
        self.assertEqual(desde, D(2026, 1, 1))
        self.assertTrue(avisos)
        desde, _, avisos = reportes.leer_periodo({'desde': '1990-01-01'}, D(2026, 12, 9))
        self.assertEqual(desde, D(2022, 1, 1))                      # 60 meses como máximo
        self.assertTrue(avisos)


class ReportesVistasTests(TestCase):
    """Vistas de reportes: acceso por permiso, escape de textos y descarga en Excel."""
    @classmethod
    def setUpTestData(cls):
        cls.sin = User.objects.create_user('sin', password='x' * 12)
        cls.con = User.objects.create_user('con', password='x' * 12)
        cls.con.user_permissions.add(Permission.objects.get(content_type__app_label='core', codename='view_reports'))
        cls.admin = User.objects.create_superuser('root', 'r@x.com', 'x' * 12)
        area = Area.objects.create(name='=cmd|calc!A1')
        persona('A', D(2025, 6, 1), area_rel=area)
        persona('B', D(2025, 1, 10), D(2026, 2, 15))
        persona('C', D(2026, 3, 10))
        persona('E', D(2025, 3, 1), D(2026, 3, 20))
        pos = Position.objects.create(title='@SUMA(1)', client='+x')
        pass

    url = staticmethod(lambda: reverse('reports'))
    PERIODO = {'desde': '2026-01-01', 'hasta': '2026-03-31'}

    def test_anonimo_va_al_login(self):
        r = self.client.get(self.url())
        self.assertEqual(r.status_code, 302)
        self.assertIn('login', r['Location'])

    def test_sin_permiso_403_en_pagina_y_excel(self):
        self.client.force_login(self.sin)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(self.client.get(reverse('reports_export')).status_code, 403)

    def test_permiso_y_superusuario_ven_la_pagina(self):
        for u in (self.con, self.admin):
            self.client.force_login(u)
            r = self.client.get(self.url(), self.PERIODO)
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, 'rotación del período')
            self.assertContains(r, 'dotación promedio')           # la fórmula está a la vista
            self.assertNotContains(r, 'cdn')
            self.assertNotContains(r, '<script type="application/json"')

    def test_texto_de_usuario_se_escapa(self):
        Area.objects.create(name='<img src=x onerror=alert(1)>')
        persona('Z', D(2025, 1, 1), area_rel=Area.objects.get(name__startswith='<img'))
        self.client.force_login(self.admin)
        r = self.client.get(self.url(), self.PERIODO)
        self.assertNotContains(r, '<img src=x')
        self.assertContains(r, '&lt;img src=x')

    def test_menu_y_tarjeta_solo_con_permiso(self):
        self.client.force_login(self.sin)
        self.assertNotContains(self.client.get(reverse('dashboard')), self.url())
        self.client.force_login(self.con)
        r = self.client.get(reverse('dashboard'))
        self.assertContains(r, f'href="{self.url()}"', count=2)       # menú + tarjeta

    def test_excel(self):
        self.client.force_login(self.con)
        r = self.client.get(reverse('reports_export'), self.PERIODO)
        self.assertEqual(r.status_code, 200)
        self.assertIn('spreadsheetml', r['Content-Type'])
        self.assertIn('attachment', r['Content-Disposition'])
        libro = load_workbook(io.BytesIO(r.content))
        self.assertEqual(libro.sheetnames, ['Resumen', 'Dotación por área', 'Dotación por sector', 'Ingresos y egresos', 'Ausentismo',
                                            'Embudo de selección', 'Búsquedas abiertas'])
        resumen = {fila[0].value: fila[1].value for fila in libro['Resumen'].iter_rows(min_row=2)}
        self.assertEqual(resumen['Egresos (bajas)'], 2)
        self.assertEqual(resumen['Rotación (%)'], 80.0)
        self.assertIn('2026', resumen['Período'])
        meses = [tuple(c.value for c in fila) for fila in libro['Ingresos y egresos'].iter_rows(min_row=2)]
        self.assertEqual([m[1:] for m in meses], [(0, 0, 3), (0, 1, 2), (1, 1, 2)])

    def test_excel_neutraliza_formulas(self):
        self.client.force_login(self.con)
        r = self.client.get(reverse('reports_export'), self.PERIODO)
        libro = load_workbook(io.BytesIO(r.content))
        self.assertEqual(libro['Dotación por área']['A2'].value, "'=cmd|calc!A1")
        self.assertEqual(libro['Dotación por área']['A2'].data_type, 's')
        for hoja in libro.worksheets:                                 # ninguna celda es fórmula
            for fila in hoja.iter_rows():
                for c in fila:
                    self.assertNotEqual(c.data_type, 'f', (hoja.title, c.coordinate))

    def test_texto_seguro(self):
        for peligroso in ('=1+1', '+1', '-1', '@a', '\t=1'):
            self.assertTrue(texto_seguro(peligroso).startswith("'"), peligroso)
        self.assertEqual(texto_seguro('Ventas'), 'Ventas')
        self.assertEqual(texto_seguro('Ventas = 2'), 'Ventas = 2')


class ReportesFechasExtremasTests(TestCase):
    """Fechas fuera de rango en la URL no deben romper la pantalla."""
    def test_fechas_absurdas_no_dan_500(self):
        from django.contrib.auth.models import User
        root = User.objects.create_superuser('root-extremo', 'r@x.com', 'Clave-de-prueba-9271')
        self.client.force_login(root)
        r = self.client.get(reverse('reports'), {'desde': '0001-01-01', 'hasta': '9999-12-31'})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'no se entendió')
