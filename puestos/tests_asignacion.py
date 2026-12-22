"""Pruebas del puesto del legajo: se elige de la lista de Puestos, con su fecha, y cada cambio queda registrado (datos inventados)."""
import datetime
from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from employees import importer
from employees.models import Employee, EmploymentPeriod, ImportJob

from .asignacion import asignar
from .models import CambioPuesto, Puesto, PuestoAsignado

User = get_user_model()
D = datetime.date


class PuestoDelLegajoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.flor = User.objects.create_user('flor', password='x-no-se-usa-1', first_name='Flor', last_name='Inventada')
        cls.admin = User.objects.create_superuser('jefe', password='x-no-se-usa-2')
        cls.emp = Employee.objects.create(first_name='Luz', last_name='Ejemplo', employee_leg='901', hire_date=D(2020, 3, 1))
        cls.uno = Puesto.objects.create(nombre='Analista Ficticio', area='Área Z')
        cls.dos = Puesto.objects.create(nombre='Jefe Ficticio', estado='pendiente')
        cls.url = reverse('employee_update', args=[cls.emp.pk])

    def setUp(self):
        self.client.force_login(self.flor)

    def enviar(self, puesto='', desde='', follow=True, **extra):
        """Manda el formulario como el navegador: con lo que se veía al abrirlo en los campos initial-*."""
        a = PuestoAsignado.objects.filter(employee=self.emp).first()
        datos = {'first_name': 'Luz', 'last_name': 'Ejemplo', 'employee_leg': '901', 'hire_date': '2020-03-01', 'is_active': 'on',
                 'documents-TOTAL_FORMS': '0', 'documents-INITIAL_FORMS': '0', 'puesto': getattr(puesto, 'pk', puesto), 'puesto_desde': desde,
                 'initial-puesto': a.puesto_id if a else '', 'initial-puesto_desde': a.desde.isoformat() if a and a.desde else ''}
        return self.client.post(self.url, {**datos, **extra}, follow=follow)

    def actual(self):
        self.emp.refresh_from_db()
        a = PuestoAsignado.objects.filter(employee=self.emp).first()
        return (a.puesto, a.desde, self.emp.position) if a else (None, None, self.emp.position)

    # ---- la pantalla
    def test_el_formulario_ofrece_los_puestos_y_ya_no_un_texto_libre(self):
        r = self.client.get(self.url)
        self.assertContains(r, 'Analista Ficticio · Área Z</option>')
        self.assertContains(r, 'Jefe Ficticio (pendiente de descripción)</option>')
        self.assertContains(r, 'Ocupa el puesto desde')
        self.assertNotContains(r, 'name="position"')

    def test_puesto_escrito_a_mano_se_avisa_y_no_se_pierde(self):
        Employee.objects.filter(pk=self.emp.pk).update(position='Cadete viejo')
        self.assertContains(self.client.get(self.url), 'Figura escrito «Cadete viejo»')
        self.enviar()
        self.assertEqual(self.actual(), (None, None, 'Cadete viejo'))
        self.enviar(self.uno)
        self.assertEqual(CambioPuesto.objects.get().anterior_nombre, 'Cadete viejo')

    def test_alta_de_legajo_con_puesto(self):
        self.client.post(reverse('employee_create'), {
            'first_name': 'Sol', 'last_name': 'Nueva', 'hire_date': '2024-01-10', 'is_active': 'on', 'puesto': self.uno.pk,
            'puesto_desde': '2024-01-10', 'documents-TOTAL_FORMS': '0', 'documents-INITIAL_FORMS': '0'})
        sol = Employee.objects.get(last_name='Nueva')
        self.assertEqual((sol.puesto_asignado.puesto, sol.puesto_asignado.desde, sol.position), (self.uno, D(2024, 1, 10), 'Analista Ficticio'))
        self.assertEqual(sol.cambios_puesto.get().origen, 'Alta del legajo')

    # ---- asignar, cambiar, corregir la fecha y quitar
    def test_cada_cambio_queda_registrado(self):
        self.enviar(self.uno, '2020-03-01')
        self.assertEqual(self.actual(), (self.uno, D(2020, 3, 1), 'Analista Ficticio'))
        r = self.enviar(self.dos, '2023-07-01')
        self.assertContains(r, 'quedó en el historial')
        self.enviar(self.dos, '2023-08-01')
        self.enviar('', '2023-08-01')          # sin JavaScript la fecha vieja viaja igual: no molesta para quitar el puesto
        self.assertEqual(self.actual(), (None, None, ''))
        filas = [(c.tipo, c.anterior_nombre, c.desde_anterior, c.nuevo_nombre, c.desde) for c in CambioPuesto.objects.order_by('id')]
        self.assertEqual(filas, [
            ('alta', '', None, 'Analista Ficticio', D(2020, 3, 1)),
            ('cambio', 'Analista Ficticio', D(2020, 3, 1), 'Jefe Ficticio', D(2023, 7, 1)),
            ('fecha', 'Jefe Ficticio', D(2023, 7, 1), 'Jefe Ficticio', D(2023, 8, 1)),
            ('quita', 'Jefe Ficticio', D(2023, 8, 1), '', None)])
        c = CambioPuesto.objects.first()
        self.assertEqual((c.usuario, c.usuario_nombre, c.origen), (self.flor, 'Flor Inventada', 'Editar legajo'))
        r = self.client.get(reverse('employee_section', args=[self.emp.pk, 'puestos']))
        for texto in ('Cambio de puesto', '01/07/2023', 'Flor Inventada', 'Sin puesto'):
            self.assertContains(r, texto)
        self.assertContains(r, '<span>Historial de puestos</span><i class="n">4</i>')

    def test_guardar_sin_tocar_el_puesto_no_registra_nada(self):
        self.enviar(self.uno, '2020-03-01')
        r = self.enviar(self.uno, '2020-03-01', phone='11 5555-0000')
        self.assertNotContains(r, 'quedó en el historial')
        self.assertEqual(CambioPuesto.objects.count(), 1)

    def test_la_ficha_muestra_puesto_y_fecha(self):
        self.enviar(self.uno, '2021-04-05')
        r = self.client.get(reverse('employee_detail', args=[self.emp.pk]))
        self.assertContains(r, reverse('puestos:detalle', args=[self.uno.pk]))
        self.assertContains(r, '05/04/2021')

    # ---- la fecha
    def test_fecha_opcional_la_primera_vez_y_obligatoria_al_cambiar(self):
        self.enviar(self.uno)
        self.assertEqual(self.actual()[:2], (self.uno, None))
        r = self.enviar(self.dos)
        self.assertIn('puesto_desde', r.context['form'].errors)
        self.enviar(self.uno, '2021-01-01')
        r = self.enviar(self.uno, '')          # una fecha imposible llega vacía: no borra la que estaba
        self.assertIn('puesto_desde', r.context['form'].errors)
        self.assertEqual(self.actual()[:2], (self.uno, D(2021, 1, 1)))

    def test_fechas_fuera_de_lugar(self):
        manana = (timezone.localdate() + datetime.timedelta(days=1)).isoformat()
        for desde in ('2019-12-31', manana):
            self.assertIn('puesto_desde', self.enviar(self.uno, desde).context['form'].errors, desde)
        self.assertIn('puesto', self.enviar('', '2021-01-01').context['form'].errors)
        self.assertFalse(PuestoAsignado.objects.exists())
        # quien todavía no ingresó puede tener el puesto desde su fecha de ingreso
        self.enviar(self.uno, manana, hire_date=manana)
        self.assertEqual(self.actual()[0], self.uno)

    def test_no_pisa_el_cambio_que_hizo_otra_persona(self):
        asignar(self.emp, self.uno, D(2021, 1, 1), self.admin)
        r = self.enviar(self.dos, '2022-01-01', **{'initial-puesto': '', 'initial-puesto_desde': ''})
        self.assertContains(r, 'Otra persona cambió el puesto')
        # y si quien guarda no tocó el puesto, se guarda lo demás y el puesto queda
        self.enviar('', '', phone='11 5555-9999', **{'initial-puesto': '', 'initial-puesto_desde': ''})
        self.assertEqual(self.actual()[:2], (self.uno, D(2021, 1, 1)))
        self.assertEqual(self.emp.phone, '11 5555-9999')

    # ---- los otros lugares
    def test_competencias_asigna_corrige_la_fecha_y_valida(self):
        url = reverse('employee_competencias_guardar', args=[self.emp.pk])
        r = self.client.post(url, {'accion': 'asignar', 'puesto': self.uno.pk, 'desde': '2010-01-01'}, follow=True)
        self.assertContains(r, 'anterior a la fecha de ingreso')
        self.client.post(url, {'accion': 'asignar', 'puesto': self.uno.pk, 'desde': '2021-01-01'})
        self.client.post(url, {'accion': 'asignar', 'puesto': self.uno.pk, 'desde': '2021-02-01'})
        self.assertEqual(self.actual(), (self.uno, D(2021, 2, 1), 'Analista Ficticio'))
        self.assertEqual([c.tipo for c in CambioPuesto.objects.order_by('id')], ['alta', 'fecha'])
        # direcciones armadas a mano: no muestran el aviso ni fallan
        ficha = reverse('employee_section', args=[self.emp.pk, 'competencias'])
        for desde in ('', 'x', '2024-02-31'):
            self.assertNotContains(self.client.get(ficha, {'cambiar': self.dos.pk, 'desde': desde}), 'Confirmar el cambio')

    def test_renombrar_el_puesto_actualiza_los_legajos(self):
        asignar(self.emp, self.uno, None)
        self.uno.nombre = 'Analista Renombrado'
        self.uno.save()
        self.assertEqual(self.actual()[2], 'Analista Renombrado')
        self.assertEqual(CambioPuesto.objects.get().nuevo_nombre, 'Analista Ficticio')

    def test_borrar_el_puesto_deja_registro(self):
        for url, datos in ((reverse('puestos:borrar', args=[self.uno.pk]), {}),
                           (reverse('admin:puestos_puesto_delete', args=[self.dos.pk]), {'post': 'yes'})):
            asignar(self.emp, Puesto.objects.get(pk=int(url.split('/')[-3])), D(2021, 1, 1))
            self.client.force_login(self.admin)
            self.client.post(url, datos)
            self.assertEqual(self.actual(), (None, None, ''))
            c = CambioPuesto.objects.first()
            self.assertEqual((c.tipo, c.origen, c.usuario, c.anterior), ('quita', 'Se borró el puesto', self.admin, None))
            self.assertTrue(c.anterior_nombre)
        self.assertFalse(Puesto.objects.exists())

    def test_administracion_tambien_registra(self):
        self.client.force_login(self.admin)
        r = self.client.post(reverse('admin:puestos_puestoasignado_add'), {'employee': self.emp.pk, 'puesto': self.uno.pk, 'desde': '2021-01-01'})
        self.assertEqual(r.status_code, 302)
        a = PuestoAsignado.objects.get()
        self.client.post(reverse('admin:puestos_puestoasignado_change', args=[a.pk]), {'puesto': self.dos.pk, 'desde': '2022-01-01'})
        self.assertEqual(self.actual(), (self.dos, D(2022, 1, 1), 'Jefe Ficticio'))
        self.client.post(reverse('admin:puestos_puestoasignado_delete', args=[a.pk]), {'post': 'yes'})
        self.assertEqual([c.tipo for c in CambioPuesto.objects.order_by('id')], ['alta', 'cambio', 'quita'])
        # borrar un legajo se lleva su registro sin fallar
        asignar(self.emp, self.uno, None)
        self.client.post(reverse('admin:employees_employee_delete', args=[self.emp.pk]), {'post': 'yes'})
        self.assertFalse(Employee.objects.exists() or CambioPuesto.objects.exists())

    def test_reingreso_conserva_o_cambia_el_puesto_desde_el_nuevo_ingreso(self):
        asignar(self.emp, self.uno, D(2020, 3, 1))
        Employee.objects.filter(pk=self.emp.pk).update(is_active=False, termination_date=D(2022, 1, 31))
        self.client.force_login(self.admin)
        self.client.post(reverse('employee_rehire', args=[self.emp.pk]), {'hire_date': '2023-05-01'})
        self.assertEqual(self.actual(), (self.uno, D(2023, 5, 1), 'Analista Ficticio'))
        self.assertEqual(EmploymentPeriod.objects.get().position, 'Analista Ficticio')
        self.assertEqual(CambioPuesto.objects.first().origen, 'Reingreso')

    def test_excel_de_legajos_trae_la_fecha_y_los_cambios(self):
        import io
        from openpyxl import load_workbook
        asignar(self.emp, self.uno, D(2021, 4, 5), self.flor, 'Editar legajo')
        self.client.force_login(self.admin)
        libro = load_workbook(io.BytesIO(b''.join(self.client.get(reverse('employee_export')).streaming_content)))
        filas = [[str(c) for c in f] for f in libro['Cambios de puesto'].iter_rows(values_only=True)]
        self.assertTrue(any('Analista Ficticio' in f and 'Flor Inventada' in f for f in filas))
        self.assertTrue(any('Ocupa el puesto desde' in f for f in libro['Legajos'].iter_rows(values_only=True)))

    # ---- importación de legajos
    def importar(self, texto, aplicar=True):
        headers, filas = importer.leer_csv(texto, ';', 100)
        job = ImportJob.objects.create(kind='employees', filename='x.csv', content=texto, delimiter=';', headers=headers, row_count=len(filas),
                                       mapping=importer.sugerir_mapeo(importer.TIPOS['employees'], headers), options={'actualizar': True},
                                       created_by=self.admin)
        return (importer.aplicar(job)[0] if aplicar else importer.planear(job)).filas[0]

    def test_importar_solo_puestos_de_la_lista(self):
        fila = self.importar('Legajo;Puesto;Ocupa el puesto desde\r\n901;ANALISTA  ficticio;01/04/2021\r\n')
        self.assertEqual((fila.estado, fila.errores), ('actualiza', []))
        self.assertEqual(self.actual(), (self.uno, D(2021, 4, 1), 'Analista Ficticio'))
        self.assertEqual((CambioPuesto.objects.get().origen, CambioPuesto.objects.get().usuario), ('Importación', self.admin))
        # el mismo dato otra vez no cambia nada, con o sin la fecha
        self.assertEqual(self.importar('Legajo;Puesto\r\n901;Analista Ficticio\r\n').estado, 'igual')
        # un puesto que no existe se avisa y no se crea
        fila = self.importar('Legajo;Puesto\r\n901;Inventor\r\n')
        self.assertIn('no está cargado en Puestos', ' '.join(fila.avisos))
        self.assertEqual((self.actual()[0], Puesto.objects.count()), (self.uno, 2))
        # cambiar de puesto pide la fecha, y no puede ser anterior al ingreso
        self.assertEqual(self.importar('Legajo;Puesto\r\n901;Jefe Ficticio\r\n').estado, 'error')
        self.assertEqual(self.importar('Legajo;Puesto;Ocupa el puesto desde\r\n901;Jefe Ficticio;01/01/2010\r\n').estado, 'error')
        # solo la fecha: corrige la del puesto que ya tiene
        self.importar('Legajo;Ocupa el puesto desde\r\n901;01/06/2021\r\n')
        self.assertEqual(self.actual()[:2], (self.uno, D(2021, 6, 1)))

    # ---- migración de lo que ya estaba asignado
    def test_lo_ya_asignado_entra_al_registro(self):
        PuestoAsignado.objects.create(employee=self.emp, puesto=self.uno, desde=D(2021, 1, 1), actualizado_por=self.flor)
        migracion = import_module('puestos.migrations.0003_registro_inicial')
        for _ in range(2):                    # correrla dos veces no duplica
            with connection.schema_editor(atomic=False) if connection.vendor != 'sqlite' else _Editor() as editor:
                migracion.cargar(apps, editor)
        c = CambioPuesto.objects.get()
        self.assertEqual((c.tipo, c.nuevo, c.desde, c.usuario, c.usuario_nombre), ('alta', self.uno, D(2021, 1, 1), self.flor, 'Flor Inventada'))
        self.assertEqual(self.actual()[2], 'Analista Ficticio')


class _Editor:
    """SQLite no deja abrir el editor de esquema dentro de una transacción, y la migración solo usa la conexión."""
    connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False
