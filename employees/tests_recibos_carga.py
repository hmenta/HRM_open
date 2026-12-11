"""Pruebas de la carga masiva de recibos: emparejamiento exacto por nombre de archivo, simulación sin efectos, aplicar
(todo o nada), reemplazo, límites de ZIP, validación de PDF y permisos. Todos los datos son inventados.

Prueban `recibos_carga.py` y sus pantallas (`recibos_views.py`) de punta a punta con el cliente de pruebas: subir PDF o ZIP,
revisar (no se escribe nada), corregir a mano y aplicar. Dos reglas que se cuidan especialmente: el emparejamiento solo
acepta coincidencias EXACTAS (nunca por subcadena ni por números sueltos, para no asignar un recibo a la persona
equivocada) y aplicar es todo o nada (si algo falla no queda ningún recibo ni archivo huérfano). Cada prueba usa carpetas
temporales propias para media y para la carpeta de subidas.

Correr:  DEBUG=True python manage.py test employees.tests_recibos_carga
"""
import datetime
import io
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import recibos_carga
from .models import Employee, EmploymentPeriod, PayslipBatch, PaySlip

CLAVE = 'clave-de-prueba-1234'
PDF = b'%PDF-1.4 recibo de prueba'


def pdf(texto=''):
    """Bytes de un PDF mínimo válido para las pruebas; `texto` lo hace distinto de otro."""
    return PDF + texto.encode()


def usuario(nombre, *permisos, superusuario=False):
    """Usuario con solo esos permisos (por `codename`)."""
    u = User.objects.create_user(nombre, password=CLAVE, is_superuser=superusuario)
    for codigo in permisos:
        u.user_permissions.add(Permission.objects.get(codename=codigo))
    return u


def persona(leg, dni, cuil, nombre='Ana', apellido='Pérez', **extra):
    """Crea un legajo con esos identificadores (los que usa el emparejador)."""
    return Employee.objects.create(first_name=nombre, last_name=apellido, employee_leg=leg, dni=dni, cuil=cuil,
                                   email=f'{leg}@x.com', hire_date=datetime.date(2022, 3, 1), **extra)


def zip_con(entradas):
    """Un ZIP en memoria con `entradas` = [(nombre, bytes)], listo para subir."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for nombre, datos in entradas:
            z.writestr(nombre, datos)
    return SimpleUploadedFile('recibos.zip', buf.getvalue(), content_type='application/zip')


def subido(nombre, datos=PDF):
    """Un PDF listo para subir con ese nombre (el nombre es lo que el emparejador lee)."""
    return SimpleUploadedFile(nombre, datos, content_type='application/pdf')


class Base(TestCase):
    """Tres personas y un usuario que puede cargar recibos (permisos de agregar y ver). Cada prueba tiene su media y su carpeta
    de subidas temporales."""

    @classmethod
    def setUpTestData(cls):
        cls.ana = persona('101', '30111222', '27-30111222-4')
        cls.beto = persona('102', '28444555', '20-28444555-1', 'Beto', 'Gómez')
        cls.cora = persona('11', '33777888', '27-33777888-9', 'Cora', 'Díaz')
        cls.carga = usuario('carga', 'add_payslip', 'view_payslips')

    def setUp(self):
        # Carpetas nuevas en cada prueba: lo que una deja en el disco no se mezcla con lo de otra.
        self.media, self.datos = tempfile.mkdtemp(prefix='rrhh-rc-media-'), tempfile.mkdtemp(prefix='rrhh-rc-datos-')
        cfg = override_settings(MEDIA_ROOT=self.media, DATA_DIR=Path(self.datos))
        cfg.enable()
        self.addCleanup(cfg.disable)
        self.addCleanup(shutil.rmtree, self.media, True)
        self.addCleanup(shutil.rmtree, self.datos, True)
        self.c = Client()
        self.c.force_login(self.carga)

    def subir(self, archivos, anio=2026, mes=11, etiqueta='', reemplazar=False, cliente=None):
        """Sube archivos por la pantalla de carga (por defecto, noviembre 2026) y devuelve la respuesta."""
        datos = {'year': anio, 'month': mes, 'label': etiqueta, 'archivos': archivos}
        if reemplazar:
            datos['replace'] = '1'
        return (cliente or self.c).post(reverse('payslip_load_upload'), datos)

    def tanda_de(self, respuesta):
        """La tanda creada por una subida exitosa (la respuesta redirige a su pantalla de revisión)."""
        self.assertEqual(respuesta.status_code, 302, getattr(respuesta, 'content', b'')[:500])
        return PayslipBatch.objects.get(pk=respuesta.url.split('/')[-3])

    def archivo_viejo(self, empleado, label, periodo, nombre='viejo.pdf'):
        """Deja un recibo ya cargado (con su archivo en disco). Devuelve (el PaySlip, la ruta del archivo)."""
        ruta = f'legajos/{empleado.employee_leg}/recibos/{periodo.year}/{nombre}'
        destino = os.path.join(self.media, *ruta.split('/'))
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        with open(destino, 'wb') as f:
            f.write(PDF + b' viejo')
        return PaySlip.objects.create(employee=empleado, label=label, period=periodo, file=ruta), destino

    def huella(self):
        """Foto de todos los recibos de la base, para comprobar que una operación no cambió nada."""
        return sorted(PaySlip.objects.values_list('pk', 'employee_id', 'label', 'period', 'file', 'uploaded_by_id'))


# =========================================================================
# Emparejamiento por el nombre del archivo
# =========================================================================
class EmparejadorTests(Base):
    """`emparejar`: a qué persona corresponde un nombre de archivo, y cuándo NO tiene que asignar nada."""

    def setUp(self):
        super().setUp()
        self.padron = recibos_carga.Padron()

    def r(self, nombre):
        """Atajo: el resultado de emparejar ese nombre con el padrón de las personas de prueba."""
        return recibos_carga.emparejar(nombre, self.padron)

    def test_dni_sin_y_con_puntos(self):
        for nombre in ('30111222.pdf', 'Recibo_30111222_nov.pdf', '30.111.222 recibo.pdf', 'x-30111222-2026-11.pdf'):
            r = self.r(nombre)
            self.assertEqual(r.persona, self.ana.pk, nombre)
            self.assertEqual(r.metodo, 'DNI')

    def test_cuil_con_y_sin_guiones(self):
        for nombre in ('27-30111222-4.pdf', '27301112224.pdf', 'recibo 27-30111222-4 nov.pdf'):
            r = self.r(nombre)
            self.assertEqual((r.persona, r.metodo), (self.ana.pk, 'CUIL'), nombre)

    def test_el_dni_dentro_de_un_cuil_no_se_toma_aparte(self):
        # Con otra persona cuyo DNI es el del medio de un CUIL ajeno: el CUIL manda, no se parte en pedazos.
        r = self.r('20-30111222-4.pdf')          # CUIL que nadie tiene, pero el medio es el DNI de Ana
        self.assertIsNone(r.persona)

    def test_legajo_solo_con_prefijo(self):
        for nombre in ('leg101.pdf', 'legajo_101.pdf', 'LEG-101 nov.pdf', 'Legajo 101.pdf'):
            r = self.r(nombre)
            self.assertEqual((r.persona, r.metodo), (self.ana.pk, 'legajo'), nombre)
        self.assertIsNone(self.r('101.pdf').persona)               # 3 dígitos sueltos: no es DNI ni legajo
        self.assertIsNone(self.r('recibo_101.pdf').persona)

    def test_numeros_sueltos_del_nombre_no_van_al_legajo_11(self):
        r = self.r('Perez_Juan_11_2026.pdf')
        self.assertIsNone(r.persona)
        self.assertIn('no trae', r.mensaje)
        self.assertIsNone(self.r('Perez_Juan_11.pdf').persona)

    def test_fecha_no_coincide_por_subcadena(self):
        persona('300', None, '20-26113055-5', 'Dani', 'Ruiz')       # el CUIL contiene 2611305 / 26113055
        recibos_carga_padron = recibos_carga.Padron()
        for nombre in ('recibo_20261130.pdf', 'recibo_2611305.pdf'):
            self.assertIsNone(recibos_carga.emparejar(nombre, recibos_carga_padron).persona, nombre)

    def test_numero_que_parece_fecha_y_es_dni_solo_se_sugiere(self):
        fecha = persona('301', '20261130', None, 'Fede', 'Sosa')
        self.padron = recibos_carga.Padron()
        r = self.r('recibo_20261130.pdf')
        self.assertIsNone(r.persona)
        self.assertEqual(r.candidatos, [fecha.pk])
        self.assertIn('fecha', r.mensaje)
        # pero si además trae un dato firme, ese manda
        self.assertEqual(self.r('recibo_20261130_30111222.pdf').persona, self.ana.pk)

    def test_ambiguo_si_coinciden_varias_personas(self):
        # el legajo 55 de un ingreso anterior de Beto es el legajo actual de otra persona
        otra = persona('55', '40000001', None, 'Omar', 'Vega')
        EmploymentPeriod.objects.create(employee=self.beto, employee_leg='55')
        r = recibos_carga.emparejar('leg55.pdf', recibos_carga.Padron())
        self.assertIsNone(r.persona)
        self.assertEqual(sorted(r.candidatos), sorted([otra.pk, self.beto.pk]))
        self.assertIn('varias personas', r.mensaje)

    def test_dos_identificadores_de_personas_distintas_es_ambiguo(self):
        r = self.r('30111222_28444555.pdf')
        self.assertIsNone(r.persona)
        self.assertEqual(sorted(r.candidatos), sorted([self.ana.pk, self.beto.pk]))

    def test_legajo_de_un_ingreso_anterior_encuentra_a_la_persona(self):
        EmploymentPeriod.objects.create(employee=self.beto, employee_leg='77')
        r = recibos_carga.emparejar('legajo_77.pdf', recibos_carga.Padron())
        self.assertEqual(r.persona, self.beto.pk)

    def test_legajo_con_ceros_a_la_izquierda(self):
        self.assertEqual(self.r('leg0101.pdf').persona, self.ana.pk)

    def test_sin_coincidencia(self):
        r = self.r('99999999.pdf')
        self.assertIsNone(r.persona)
        self.assertIn('Nadie', r.mensaje)

    def test_texto_de_la_revision_solo_exacto(self):
        etiqueta = self.padron.etiquetas[self.ana.pk]
        self.assertEqual(self.padron.resolver_texto(etiqueta), self.ana.pk)
        self.assertEqual(self.padron.resolver_texto('30111222'), self.ana.pk)
        self.assertEqual(self.padron.resolver_texto('102'), self.beto.pk)
        self.assertIsNone(self.padron.resolver_texto('Pérez'))
        self.assertIsNone(self.padron.resolver_texto('10'))


# =========================================================================
# Subir y revisar: no se guarda ningún recibo
# =========================================================================
class SimulacionTests(Base):
    """Subir y revisar: no crea recibos ni toca media; estados, correcciones a mano, acceso a la tanda y limpieza."""

    def test_subir_y_revisar_no_crea_recibos_ni_toca_media(self):
        existente, _ruta = self.archivo_viejo(self.ana, 'Sueldo octubre 2026', datetime.date(2026, 10, 1))
        antes = self.huella()
        archivos_antes = sorted(p for p in Path(self.media).rglob('*') if p.is_file())
        r = self.subir([subido('30111222.pdf'), subido('leg102.pdf'), subido('sin-datos.pdf')])
        tanda = self.tanda_de(r)
        pagina = self.c.get(reverse('payslip_load_review', args=[tanda.pk]))
        self.assertEqual(pagina.status_code, 200)
        self.assertContains(pagina, 'todavía no se guardó ningún recibo')
        self.assertEqual(self.huella(), antes)
        self.assertEqual(sorted(p for p in Path(self.media).rglob('*') if p.is_file()), archivos_antes)
        self.assertEqual(PaySlip.objects.count(), 1)
        # los archivos esperan en la carpeta temporal, fuera de media y con nombre al azar
        carpeta = Path(self.datos) / 'subidas' / 'recibos' / str(tanda.pk)
        self.assertEqual(len(list(carpeta.iterdir())), 3)
        self.assertFalse(str(carpeta).startswith(self.media))
        self.assertTrue(all('30111222' not in p.name for p in carpeta.iterdir()))

    def test_estados_de_la_revision(self):
        r = self.subir([subido('30111222.pdf'), subido('leg102.pdf'), subido('sin-datos.pdf'), subido('falso.pdf', b'<html>')])
        tanda = self.tanda_de(r)
        filas, conteo = recibos_carga.evaluar(tanda)
        estados = {f['nombre']: f['estado'] for f in filas}
        self.assertEqual(estados, {'30111222.pdf': 'listo', 'leg102.pdf': 'listo', 'sin-datos.pdf': 'sin_asignar',
                                   'falso.pdf': 'error'})
        self.assertEqual(conteo['a_guardar'], 2)
        self.assertIn('Pérez, Ana', filas[0]['persona'])
        self.assertIn('DNI 30111222', filas[0]['mensaje'])

    def test_dos_archivos_de_la_misma_persona_quedan_duplicados(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf'), subido('leg101_otra_copia.pdf'), subido('leg102.pdf')]))
        filas, conteo = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['duplicado', 'duplicado', 'listo'])
        self.assertEqual(conteo['a_guardar'], 1)
        # excluir uno resuelve el duplicado
        tanda.items[1]['excluido'] = True
        tanda.save()
        self.assertEqual([f['estado'] for f in recibos_carga.evaluar(tanda)[0]], ['listo', 'excluido', 'listo'])

    def test_correccion_manual_y_exclusion_desde_la_pantalla(self):
        tanda = self.tanda_de(self.subir([subido('sin-datos.pdf'), subido('30111222.pdf')]))
        etiqueta_beto = recibos_carga.Padron().etiquetas[self.beto.pk]
        r = self.c.post(reverse('payslip_load_review', args=[tanda.pk]), {
            'n': ['1', '2'], 'persona_1': etiqueta_beto, 'persona_2': recibos_carga.Padron().etiquetas[self.ana.pk],
            'excluir_2': '1', 'con_opciones': '1'})
        self.assertEqual(r.status_code, 302)
        tanda.refresh_from_db()
        self.assertEqual((tanda.items[0]['employee_id'], tanda.items[0]['metodo']), (self.beto.pk, 'manual'))
        self.assertTrue(tanda.items[1]['excluido'])
        self.assertFalse(tanda.replace)            # no se marcó: sigue desmarcado
        self.assertEqual(PaySlip.objects.count(), 0)

    def test_persona_escrita_que_no_es_exacta_no_cambia_nada(self):
        tanda = self.tanda_de(self.subir([subido('sin-datos.pdf')]))
        r = self.c.post(reverse('payslip_load_review', args=[tanda.pk]), {'n': ['1'], 'persona_1': 'Pérez', 'con_opciones': '1'},
                        follow=True)
        self.assertContains(r, 'no es una persona exacta')
        tanda.refresh_from_db()
        self.assertIsNone(tanda.items[0]['employee_id'])

    def test_reemplazar_viene_desmarcado(self):
        pagina = self.c.get(reverse('payslip_load_home'))
        self.assertNotContains(pagina, 'name="replace" checked')
        self.assertFalse(PayslipBatch.objects.exists())
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        self.assertFalse(tanda.replace)

    def test_la_tanda_es_de_quien_la_subio(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        otro = usuario('otro', 'add_payslip', 'view_payslips')
        c2 = Client()
        c2.force_login(otro)
        self.assertEqual(c2.get(reverse('payslip_load_review', args=[tanda.pk])).status_code, 404)
        self.assertEqual(c2.post(reverse('payslip_load_apply', args=[tanda.pk])).status_code, 404)
        root = usuario('root', superusuario=True)
        c3 = Client()
        c3.force_login(root)
        self.assertEqual(c3.get(reverse('payslip_load_review', args=[tanda.pk])).status_code, 200)

    def test_cancelar_borra_la_carpeta_temporal(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        carpeta = Path(self.datos) / 'subidas' / 'recibos' / str(tanda.pk)
        self.assertTrue(carpeta.exists())
        self.c.post(reverse('payslip_load_cancel', args=[tanda.pk]))
        self.assertFalse(carpeta.exists())
        tanda.refresh_from_db()
        self.assertEqual((tanda.status, tanda.items), ('cancelled', []))

    def test_tandas_abandonadas_se_limpian(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        PayslipBatch.objects.filter(pk=tanda.pk).update(created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc))
        self.c.get(reverse('payslip_load_home'))
        self.assertFalse((Path(self.datos) / 'subidas' / 'recibos' / str(tanda.pk)).exists())
        self.assertEqual(PayslipBatch.objects.get(pk=tanda.pk).status, 'cancelled')


# =========================================================================
# Aplicar
# =========================================================================
class AplicarTests(Base):
    """Aplicar una tanda: crea o reemplaza los recibos, todo o nada, y nunca duplica."""

    def aplicar(self, tanda):
        """Aplica la tanda por la pantalla, ejecutando los `on_commit` (si no, la limpieza posterior no corre en las pruebas)."""
        with self.captureOnCommitCallbacks(execute=True):
            return self.c.post(reverse('payslip_load_apply', args=[tanda.pk]))

    def test_aplicar_crea_recibos_en_la_carpeta_del_legajo(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf'), subido('leg102.pdf'), subido('sin-datos.pdf')]))
        r = self.aplicar(tanda)
        self.assertRedirects(r, reverse('payslip_load_result', args=[tanda.pk]))
        self.assertEqual(PaySlip.objects.count(), 2)
        ana = PaySlip.objects.get(employee=self.ana)
        self.assertEqual((ana.label, ana.period, ana.uploaded_by, ana.original_name),
                         ('Sueldo noviembre 2026', datetime.date(2026, 11, 1), self.carga, '30111222.pdf'))
        self.assertRegex(ana.file.name, r'^legajos/101/recibos/2026/30111222.*\.pdf$')
        self.assertTrue(os.path.isfile(os.path.join(self.media, *ana.file.name.split('/'))))
        beto = PaySlip.objects.get(employee=self.beto)
        self.assertTrue(beto.file.name.startswith('legajos/102/recibos/2026/'))
        # la carpeta temporal se limpió y el resultado se ve
        self.assertFalse((Path(self.datos) / 'subidas' / 'recibos' / str(tanda.pk)).exists())
        pagina = self.c.get(reverse('payslip_load_result', args=[tanda.pk]))
        self.assertContains(pagina, 'Carga terminada')
        self.assertEqual(PayslipBatch.objects.get(pk=tanda.pk).summary['creados'], 2)

    def test_la_etiqueta_propia_y_el_aguinaldo(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')], mes=6, etiqueta='SAC 1er semestre 2026'))
        self.aplicar(tanda)
        recibo = PaySlip.objects.get()
        self.assertEqual((recibo.label, recibo.period), ('SAC 1er semestre 2026', datetime.date(2026, 6, 1)))

    def test_no_toca_los_recibos_existentes(self):
        a, _ = self.archivo_viejo(self.ana, 'Sueldo octubre 2026', datetime.date(2026, 10, 1))
        b, _ = self.archivo_viejo(self.beto, 'Sueldo noviembre 2026', datetime.date(2026, 11, 1), 'beto.pdf')
        antes = self.huella()
        tanda = self.tanda_de(self.subir([subido('30111222.pdf'), subido('leg102.pdf')]))      # beto ya tiene noviembre
        self.aplicar(tanda)
        despues = self.huella()
        self.assertEqual([x for x in despues if x[0] in (a.pk, b.pk)], [x for x in antes if x[0] in (a.pk, b.pk)])
        self.assertEqual(len(despues), 3)             # solo se sumó el de Ana
        resumen = PayslipBatch.objects.get(pk=tanda.pk).summary
        self.assertEqual((resumen['creados'], resumen['reemplazados'], resumen['conteo']['existe']), (1, 0, 1))

    def test_reemplazar_borra_el_archivo_viejo_solo_al_confirmar(self):
        viejo, ruta_vieja = self.archivo_viejo(self.beto, 'Sueldo noviembre 2026', datetime.date(2026, 11, 1))
        tanda = self.tanda_de(self.subir([subido('leg102.pdf', pdf(' nuevo'))], reemplazar=True))
        # hasta que la transacción se confirma, el viejo sigue en el disco
        with self.captureOnCommitCallbacks(execute=False) as pendientes:
            self.c.post(reverse('payslip_load_apply', args=[tanda.pk]))
        self.assertTrue(os.path.isfile(ruta_vieja))
        for callback in pendientes:
            callback()
        self.assertFalse(os.path.isfile(ruta_vieja))
        viejo.refresh_from_db()
        self.assertEqual(PaySlip.objects.count(), 1)
        self.assertEqual((viejo.uploaded_by, viejo.original_name), (self.carga, 'leg102.pdf'))
        self.assertNotEqual(viejo.file.name, 'legajos/102/recibos/2026/viejo.pdf')
        with open(os.path.join(self.media, *viejo.file.name.split('/')), 'rb') as f:
            self.assertTrue(f.read().endswith(b' nuevo'))

    def test_sin_reemplazar_el_existente_queda_intacto(self):
        viejo, ruta_vieja = self.archivo_viejo(self.beto, 'Sueldo noviembre 2026', datetime.date(2026, 11, 1))
        tanda = self.tanda_de(self.subir([subido('leg102.pdf', pdf(' nuevo'))]))
        pagina = self.c.get(reverse('payslip_load_review', args=[tanda.pk]))
        self.assertContains(pagina, 'Ya existe')
        r = self.c.get(reverse('payslip_load_confirm', args=[tanda.pk]), follow=True)       # nada para cargar
        self.assertContains(r, 'No hay ningún recibo listo')
        self.aplicar(tanda)
        viejo.refresh_from_db()
        self.assertEqual(viejo.file.name, 'legajos/102/recibos/2026/viejo.pdf')
        self.assertTrue(os.path.isfile(ruta_vieja))

    def test_si_falla_no_queda_nada_y_el_viejo_se_conserva(self):
        # Se hace fallar el SEGUNDO guardado: el primero ya se escribió y tiene que deshacerse (base y disco).
        viejo, ruta_vieja = self.archivo_viejo(self.beto, 'Sueldo noviembre 2026', datetime.date(2026, 11, 1))
        tanda = self.tanda_de(self.subir([subido('30111222.pdf'), subido('leg102.pdf')], reemplazar=True))
        original = PaySlip.save
        llamadas = []

        def falla_en_el_segundo(self_, *a, **k):
            llamadas.append(1)
            if len(llamadas) == 2:
                raise OSError('disco lleno')
            return original(self_, *a, **k)

        with mock.patch.object(PaySlip, 'save', falla_en_el_segundo), self.captureOnCommitCallbacks(execute=True):
            r = self.c.post(reverse('payslip_load_apply', args=[tanda.pk]), follow=True)
        self.assertContains(r, 'No se cargó nada')
        self.assertEqual(PaySlip.objects.count(), 1)
        viejo.refresh_from_db()
        self.assertEqual(viejo.file.name, 'legajos/102/recibos/2026/viejo.pdf')
        self.assertTrue(os.path.isfile(ruta_vieja))
        # no quedaron archivos nuevos huérfanos en media y la tanda sigue en revisión (con su carpeta)
        guardados = [p for p in Path(self.media).rglob('*.pdf')]
        self.assertEqual([p.name for p in guardados], ['viejo.pdf'])
        self.assertEqual(PayslipBatch.objects.get(pk=tanda.pk).status, 'uploaded')
        self.assertTrue((Path(self.datos) / 'subidas' / 'recibos' / str(tanda.pk)).exists())

    def test_aplicar_dos_veces_no_duplica(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        self.aplicar(tanda)
        r = self.aplicar(tanda)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(PaySlip.objects.count(), 1)

    def test_duplicados_y_sin_asignar_no_se_cargan(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf'), subido('leg101.pdf'), subido('x.pdf'), subido('leg102.pdf')]))
        self.aplicar(tanda)
        self.assertEqual(list(PaySlip.objects.values_list('employee__employee_leg', flat=True)), ['102'])

    def test_log_de_quien_cargo(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        with self.assertLogs('employees.recibos_carga', 'INFO') as cap:
            self.aplicar(tanda)
        self.assertTrue(any('carga' in m and 'cargó 1 recibo' in m for m in cap.output), cap.output)

    def test_se_pueden_asignar_a_mano_y_cargar(self):
        tanda = self.tanda_de(self.subir([subido('desconocido.pdf')]))
        self.c.post(reverse('payslip_load_review', args=[tanda.pk]),
                    {'n': ['1'], 'persona_1': recibos_carga.Padron().etiquetas[self.cora.pk], 'con_opciones': '1'})
        self.aplicar(tanda)
        self.assertEqual(PaySlip.objects.get().employee, self.cora)
        self.assertTrue(PaySlip.objects.get().file.name.startswith('legajos/11/recibos/2026/'))


# =========================================================================
# ZIP y archivos: límites y validación
# =========================================================================
class ArchivosTests(Base):
    """Lo que se sube: ZIP con basura, límites de tamaño y cantidad, PDF falsos, y reconocimiento de sueldo y aguinaldo."""

    def test_zip_con_carpetas_y_basura(self):
        z = zip_con([('2026-11/30111222.pdf', PDF), ('2026-11/', b''), ('__MACOSX/._30111222.pdf', PDF), ('.oculto.pdf', PDF),
                     ('../../fuera/28444555.pdf', PDF), ('/abs/28444555.pdf', PDF), ('C:/x/28444555.pdf', PDF),
                     ('leyenda.txt', b'hola'), ('leg102.pdf', PDF)])
        tanda = self.tanda_de(self.subir([z]))
        self.assertEqual([i['nombre'] for i in tanda.items], ['30111222.pdf', 'leg102.pdf'])
        self.assertEqual(tanda.summary['ignorados'], {'rutas raras, ocultos o enlaces': 5, 'que no son PDF': 1})
        self.assertTrue(all(i['origen'].startswith('ZIP ') for i in tanda.items))
        # el nombre del zip y el de adentro nunca se usan como ruta en disco
        carpeta = Path(self.datos) / 'subidas' / 'recibos' / str(tanda.pk)
        self.assertTrue(all(len(p.name) == 36 and p.suffix == '.pdf' for p in carpeta.iterdir()))
        self.assertFalse(any(p.name == 'fuera' for p in Path(self.datos).rglob('*')))

    @override_settings(RECIBOS_ZIP_MAX_ENTRADAS=5)
    def test_zip_con_demasiadas_entradas(self):
        z = zip_con([(f'{i}.pdf', PDF) for i in range(6)])
        r = self.subir([z])
        self.assertRedirects(r, reverse('payslip_load_home'), fetch_redirect_response=False)
        self.assertFalse(PayslipBatch.objects.exists())
        self.assertFalse((Path(self.datos) / 'subidas').exists() and any((Path(self.datos) / 'subidas' / 'recibos').iterdir()))

    @override_settings(RECIBOS_MAX_TOTAL_MB=1)
    def test_zip_que_descomprime_demasiado(self):
        grande = PDF + b'0' * (400 * 1024)
        z = zip_con([(f'{i:08d}.pdf', grande) for i in range(1, 5)])         # 1,6 MB descomprimidos en total
        r = self.subir([z], cliente=self.c)
        self.assertFalse(PayslipBatch.objects.exists())
        self.assertContains(self.c.get(reverse('payslip_load_home')), 'pesan demasiado')
        self.assertEqual(r.status_code, 302)

    def test_formato_real_del_estudio_contable(self):
        # «MesAño_nroRecibo_Legajo_N_Empleado-Empleador.PDF»: se toma el legajo; el nro de recibo y el año no cuentan.
        z = zip_con([('Noviembre_2026_1_Legajo_101_Empleado-Empleador.PDF', PDF),
                     ('Noviembre_2026_2_Legajo_11_Empleado-Empleador.PDF', PDF),
                     ('Noviembre_2026_101_Legajo_102_Empleado-Empleador.PDF', PDF)])
        tanda = self.tanda_de(self.subir([z], anio=2026, mes=11))
        filas, conteo = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['listo', 'listo', 'listo'])
        self.assertEqual([f['employee_id'] for f in filas], [self.ana.pk, self.cora.pk, self.beto.pk])

    def test_mes_del_nombre_distinto_del_de_la_carga(self):
        z = zip_con([('Octubre_2026_1_Legajo_101_Empleado-Empleador.PDF', PDF),
                     ('Noviembre_2026_2_Legajo_102_Empleado-Empleador.PDF', PDF),
                     ('Setiembre_2026_3_Legajo_11_Empleado-Empleador.PDF', PDF)])
        tanda = self.tanda_de(self.subir([z], anio=2026, mes=11))
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['error', 'listo', 'error'])
        self.assertIn('octubre 2026', filas[0]['error'])
        self.assertIn('septiembre 2026', filas[2]['error'])

    def test_zip_de_aguinaldo_toma_la_etiqueta_de_aguinaldo(self):
        z = zip_con([('Diciembre_2025_Aguinaldo_1_Legajo_101_Empleado-Empleador.PDF', PDF),
                     ('Diciembre_2025_Aguinaldo_2_Legajo_102_Empleado-Empleador.PDF', PDF)])
        tanda = self.tanda_de(self.subir([z], anio=2025, mes=12))
        self.assertEqual(tanda.label, 'Aguinaldo 2do semestre 2025')
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['listo', 'listo'])

    def test_aguinaldo_no_choca_con_el_sueldo_del_mismo_mes(self):
        self.archivo_viejo(self.ana, 'Sueldo diciembre 2025', datetime.date(2025, 12, 1))
        z = zip_con([('Diciembre_2025_Aguinaldo_1_Legajo_101_Empleado-Empleador.PDF', PDF)])
        tanda = self.tanda_de(self.subir([z], anio=2025, mes=12))
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['listo'])          # no «ya existe»: es otra etiqueta
        with self.captureOnCommitCallbacks(execute=True):
            self.c.post(reverse('payslip_load_apply', args=[tanda.pk]))
        self.assertEqual(sorted(PaySlip.objects.filter(employee=self.ana).values_list('label', flat=True)),
                         ['Aguinaldo 2do semestre 2025', 'Sueldo diciembre 2025'])

    def test_aguinaldo_mezclado_con_sueldos_queda_con_error(self):
        z = zip_con([('Diciembre_2025_1_Legajo_101_Empleado-Empleador.PDF', PDF),
                     ('Diciembre_2025_Aguinaldo_2_Legajo_102_Empleado-Empleador.PDF', PDF)])
        tanda = self.tanda_de(self.subir([z], anio=2025, mes=12))
        self.assertEqual(tanda.label, 'Sueldo diciembre 2025')
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['listo', 'error'])
        self.assertIn('aguinaldo', filas[1]['error'])

    def test_sueldos_en_una_carga_con_etiqueta_de_aguinaldo_quedan_con_error(self):
        z = zip_con([('Diciembre_2025_1_Legajo_101_Empleado-Empleador.PDF', PDF)])
        tanda = self.tanda_de(self.subir([z], anio=2025, mes=12, etiqueta='SAC 2do semestre 2025'))
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['error'])

    def test_periodo_del_nombre(self):
        self.assertEqual(recibos_carga.periodo_del_nombre('Noviembre_2026_1_Legajo_23_Empleado-Empleador.PDF'), (2026, 11))
        self.assertEqual(recibos_carga.periodo_del_nombre('marzo-2027 leg23.pdf'), (2027, 3))
        self.assertIsNone(recibos_carga.periodo_del_nombre('SAC_2026_7_Legajo_23.pdf'))
        self.assertIsNone(recibos_carga.periodo_del_nombre('30111222.pdf'))

    def test_zip_de_19_mb_entra_con_los_limites_por_defecto(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as z:     # sin comprimir: el ZIP pesa lo que sus PDF
            for n in range(1, 20):
                z.writestr(f'Noviembre_2026_{n}_Legajo_101_Empleado-Empleador.PDF', PDF + os.urandom(1024 * 1024))
        grande = SimpleUploadedFile('recibos.zip', buf.getvalue(), content_type='application/zip')
        self.assertGreater(grande.size, 19 * 1024 * 1024)
        tanda = self.tanda_de(self.subir([grande], anio=2026, mes=11))
        self.assertEqual(len(tanda.items), 19)       # todos de la misma persona: quedan como duplicados, pero entraron

    @override_settings(RECIBOS_ZIP_MAX_MB=1)
    def test_zip_que_pasa_el_tope(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_STORED) as z:
            z.writestr('Noviembre_2026_1_Legajo_101_Empleado-Empleador.PDF', PDF + os.urandom(2 * 1024 * 1024))
        r = self.subir([SimpleUploadedFile('recibos.zip', buf.getvalue())])
        self.assertFalse(PayslipBatch.objects.exists())
        self.assertContains(self.c.get(reverse('payslip_load_home')), 'pesa más de 1 MB')
        self.assertEqual(r.status_code, 302)

    @override_settings(RECIBOS_MAX_MB=1)
    def test_pdf_suelto_que_pasa_el_tope_de_recibos(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf', PDF + b'0' * (2 * 1024 * 1024)), subido('leg102.pdf')]))
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['error', 'listo'])
        self.assertIn('1 MB', filas[0]['error'])

    @override_settings(RECIBOS_MAX_MB=1)
    def test_archivo_dentro_del_zip_que_pesa_de_mas(self):
        z = zip_con([('30111222.pdf', PDF + b'0' * (2 * 1024 * 1024)), ('leg102.pdf', PDF)])
        tanda = self.tanda_de(self.subir([z]))
        filas, conteo = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['error', 'listo'])
        self.assertIn('MB', filas[0]['error'])

    def test_zip_invalido(self):
        r = self.subir([SimpleUploadedFile('malo.zip', b'esto no es un zip')])
        self.assertFalse(PayslipBatch.objects.exists())
        self.assertContains(self.c.get(reverse('payslip_load_home')), 'no es un ZIP válido')
        self.assertEqual(r.status_code, 302)

    def test_pdf_falso_con_extension_pdf_se_rechaza(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf', b'<html><script>alert(1)</script></html>'), subido('leg102.pdf')]))
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['error', 'listo'])
        self.assertIn('no corresponde', filas[0]['error'])
        carpeta = Path(self.datos) / 'subidas' / 'recibos' / str(tanda.pk)
        self.assertEqual(len(list(carpeta.iterdir())), 1)          # el falso ni se guardó
        # y aplicar tampoco lo carga
        with self.captureOnCommitCallbacks(execute=True):
            self.c.post(reverse('payslip_load_apply', args=[tanda.pk]))
        self.assertEqual(PaySlip.objects.count(), 1)

    def test_otros_tipos_se_ignoran_y_sin_pdf_no_hay_tanda(self):
        r = self.subir([SimpleUploadedFile('nota.docx', b'x')])
        self.assertFalse(PayslipBatch.objects.exists())
        self.assertEqual(r.status_code, 302)

    @override_settings(RECIBOS_MAX_ARCHIVOS=3)
    def test_limite_de_archivos_por_tanda(self):
        self.subir([subido(f'{i}.pdf') for i in range(4)])
        self.assertFalse(PayslipBatch.objects.exists())

    def test_formulario_invalido(self):
        r = self.c.post(reverse('payslip_load_upload'), {'year': 2026, 'month': 13})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(PayslipBatch.objects.exists())


# =========================================================================
# Permisos
# =========================================================================
class PermisosTests(Base):
    """Quién puede usar la carga: hacen falta los dos permisos (agregar y ver recibos)."""

    URLS = ['payslip_load_home']

    def test_sin_sesion_va_al_login(self):
        r = Client().get(reverse('payslip_load_home'))
        self.assertEqual(r.status_code, 302)
        self.assertIn('login', r.url)

    def test_hace_falta_add_y_view(self):
        for permisos in ((), ('add_payslip',), ('view_payslips',), ('add_employee', 'view_employee')):
            u = usuario('u' + '_'.join(permisos) + str(len(permisos)), *permisos)
            c = Client()
            c.force_login(u)
            self.assertEqual(c.get(reverse('payslip_load_home')).status_code, 403, permisos)
            self.assertEqual(self.subir([subido('30111222.pdf')], cliente=c).status_code, 403, permisos)
        self.assertEqual(PayslipBatch.objects.count(), 0)

    def test_con_ambos_permisos_y_el_superusuario_entran(self):
        self.assertEqual(self.c.get(reverse('payslip_load_home')).status_code, 200)
        root = usuario('root2', superusuario=True)
        c = Client()
        c.force_login(root)
        self.assertEqual(c.get(reverse('payslip_load_home')).status_code, 200)

    def test_enlaces_solo_con_los_permisos(self):
        emp = self.ana
        ficha = reverse('employee_section', args=[emp.pk, 'recibos'])
        self.assertContains(self.c.get(ficha), reverse('payslip_load_home'))
        self.assertContains(self.c.get(reverse('dashboard')), reverse('payslip_load_home'))
        solo_ver = usuario('solover', 'view_payslips')
        c = Client()
        c.force_login(solo_ver)
        self.assertNotContains(c.get(ficha), reverse('payslip_load_home'))
        self.assertNotContains(c.get(reverse('dashboard')), reverse('payslip_load_home'))

    def test_get_en_vistas_que_solo_aceptan_post(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        self.assertEqual(self.c.get(reverse('payslip_load_apply', args=[tanda.pk])).status_code, 405)
        self.assertEqual(self.c.get(reverse('payslip_load_cancel', args=[tanda.pk])).status_code, 405)
        self.assertEqual(self.c.get(reverse('payslip_load_upload')).status_code, 405)

    def test_recibos_nuevos_quedan_protegidos_en_media(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        with self.captureOnCommitCallbacks(execute=True):
            self.c.post(reverse('payslip_load_apply', args=[tanda.pk]))
        recibo = PaySlip.objects.get()
        sin = usuario('sinrecibos')
        c = Client()
        c.force_login(sin)
        self.assertEqual(c.get(recibo.file.url).status_code, 403)
        self.assertEqual(self.c.get(recibo.file.url).status_code, 200)


# =========================================================================
# Correcciones de la auditoría final
# =========================================================================
class AuditoriaRecibosTests(Base):
    """Casos que salieron de la auditoría final: fallos al limpiar, mismo nombre en otro período y ZIP dañados."""

    def aplicar(self, tanda):
        """Igual que en `AplicarTests`: aplica ejecutando los `on_commit`."""
        with self.captureOnCommitCallbacks(execute=True):
            return self.c.post(reverse('payslip_load_apply', args=[tanda.pk]))

    def test_si_falla_la_limpieza_posterior_los_recibos_guardados_conservan_su_archivo(self):
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')]))
        with mock.patch.object(recibos_carga, 'borrar_carpeta', side_effect=RuntimeError('disco')):
            r = self.aplicar(tanda)
        self.assertEqual(r.status_code, 302)
        recibo = PaySlip.objects.get(employee=self.ana)
        self.assertTrue(os.path.isfile(os.path.join(self.media, *recibo.file.name.split('/'))))

    def test_reemplazar_no_pisa_un_recibo_de_la_misma_etiqueta_y_otro_periodo(self):
        viejo, ruta = self.archivo_viejo(self.ana, 'SAC', datetime.date(2025, 12, 1))
        tanda = self.tanda_de(self.subir([subido('30111222.pdf')], anio=2026, mes=6, etiqueta='SAC', reemplazar=True))
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual(filas[0]['estado'], 'existe')
        self.assertIn('diciembre 2025', ' '.join(filas[0]['avisos']))
        self.aplicar(tanda)
        viejo.refresh_from_db()
        self.assertEqual(viejo.period, datetime.date(2025, 12, 1))
        self.assertTrue(os.path.isfile(ruta))

    def test_entrada_danada_del_zip_queda_con_error_sin_500(self):
        import zlib
        z = zip_con([('Noviembre_2026_1_Legajo_101_Empleado-Empleador.PDF', PDF)])
        with mock.patch.object(zipfile.ZipFile, 'open', side_effect=zlib.error('dañado')):
            r = self.subir([z])
        tanda = self.tanda_de(r)
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['error'])
        self.assertIn('dañado', filas[0]['error'])

    def test_etiqueta_de_aguinaldo_con_barra(self):
        self.assertTrue(recibos_carga.es_aguinaldo('Aguinaldo 2/2025'))
        z = zip_con([('Diciembre_2025_Aguinaldo_1_Legajo_101_Empleado-Empleador.PDF', PDF)])
        tanda = self.tanda_de(self.subir([z], anio=2025, mes=12, etiqueta='Aguinaldo 2/2025'))
        filas, _ = recibos_carga.evaluar(tanda)
        self.assertEqual([f['estado'] for f in filas], ['listo'])
