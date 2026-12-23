"""Pruebas del módulo de RRHH: importador CSV, permisos, archivos subidos y inicio de sesión.

Correr:  python manage.py test employees      (con DEBUG=True o SECRET_KEY definido en el entorno)

Tres grupos de pruebas:
  * ImportadorTests: el importador de CSV (employees/importer.py) llamado directamente, sin pasar por pantallas.
  * PantallasTests: las pantallas de importación, de certificados y de legajos, y el acceso a los archivos subidos.
  * IngresoTests: el inicio de sesión (bloqueo por intentos fallidos y pantalla única de ingreso).

Las otras pruebas de la app están en tests_busqueda.py, tests_certificados.py y tests_seguridad.py.
"""
import datetime
import shutil
import tempfile

from django.contrib.auth.models import Permission, User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from puestos.models import Puesto

from . import importer
from .models import (AbsenceCertificate, AbsenceCertificateDocument, Area, Employee, EmployeeDocument, ImportJob,
                     LeaveType, SocialWork, Sector, TerminationReasonCatalog)

# Texto de ejemplo de un CSV de legajos (cabecera y dos filas válidas, con CRLF como lo exporta Excel); lo usan casi todas las pruebas.
CABECERA = 'Legajo;Apellido;Nombre;DNI;CUIL;Mail;Puesto;Área;Sector;Obra social;Fecha de ingreso;Activo;Fecha de egreso;Motivo de baja\r\n'
FILAS_OK = (
    '101;Pérez;Ana;30.111.222;27-30111222-4;ANA@x.com;Técnica;Laboratorio;Reparaciones;OSDE;01/03/2022;Sí;;\r\n'
    '102;Gómez;Luis;28333444;20-28333444-1;luis@x.com;Analista;Administración;;Swiss Medical;15/06/2018;No;31/12/2024;Renuncia\r\n'
)


def csv_bytes(*partes, codificacion='cp1252'):
    """Junta partes de texto y las codifica como lo haría Excel en Windows (cp1252), para subirlas como archivo."""
    return ''.join(partes).encode(codificacion)


class ImportadorTests(TestCase):
    """Importador de CSV: lectura, asignación de columnas, normalización de valores y reglas de legajos y ausencias.

    Casi todas las pruebas arman un ImportJob con `job()` y llaman a planear() (revisión, no escribe) o aplicar() (escribe).
    """

    def setUp(self):
        self.puesto = Puesto.objects.create(nombre='Técnica')      # el puesto que traen las filas de ejemplo

    def job(self, texto, kind='employees', opciones=None, mapeo=None, delimiter=';'):
        """Crea un ImportJob con el texto dado; si no se pasa `mapeo`, asigna las columnas por nombre como la pantalla."""
        headers, filas = importer.leer_csv(texto, delimiter, 1000)
        return ImportJob.objects.create(
            kind=kind, filename='x.csv', content=texto, delimiter=delimiter, headers=headers, row_count=len(filas),
            mapping=mapeo or importer.sugerir_mapeo(importer.TIPOS[kind], headers),
            options={'actualizar': False, 'crear_catalogos': True, **(opciones or {})})

    # ---- lectura ----
    def test_decodifica_windows_1252_y_utf8(self):
        texto, cod = importer.decodificar('Apellido;Ñandú\r\nPérez;1'.encode('cp1252'))
        self.assertEqual(cod, 'cp1252')
        self.assertIn('Ñandú', texto)
        texto, cod = importer.decodificar('﻿Apellido;Ñandú'.encode('utf-8'))
        self.assertEqual(cod, 'utf-8-sig')
        self.assertTrue(texto.startswith('Apellido'))

    def test_rechaza_excel_y_binarios(self):
        with self.assertRaises(importer.ErrorArchivo):
            importer.decodificar(b'PK\x03\x04 resto de un xlsx')
        with self.assertRaises(importer.ErrorArchivo):
            importer.decodificar(b'abc\x00\x01\x02')

    def test_detecta_separador(self):
        self.assertEqual(importer.detectar_delimitador('a;b;c\r\n1;2;3\r\n'), ';')
        self.assertEqual(importer.detectar_delimitador('a,b,c\r\n1,2,3\r\n'), ',')
        self.assertEqual(importer.detectar_delimitador('a\tb\tc\r\n1\t2\t3\r\n'), '\t')
        self.assertEqual(importer.detectar_delimitador('"a;x",b,c\r\n"1;2",2,3\r\n'), ',')

    def test_archivo_sin_filas_o_con_demasiadas(self):
        with self.assertRaises(importer.ErrorArchivo):
            importer.leer_csv('a;b\r\n', ';', 10)
        with self.assertRaises(importer.ErrorArchivo):
            importer.leer_csv('a;b\r\n' + '1;2\r\n' * 5, ';', 3)

    def test_encabezados_repetidos_o_vacios(self):
        headers, _ = importer.leer_csv('a;a;;b\r\n1;2;3;4\r\n', ';', 10)
        self.assertEqual(headers, ['a', 'a (2)', 'Columna 3', 'b'])

    # ---- asignación de columnas ----
    def test_sugiere_columnas_por_nombre(self):
        headers = ['Nº Legajo', 'Apellido', 'Nombre', 'Mail', 'Cargo', 'F. Ingreso', 'Estado', 'Empezó a trabajar']
        m = importer.sugerir_mapeo(importer.CAMPOS_LEGAJO, headers)
        self.assertEqual(m['employee_leg'], 'Nº Legajo')
        self.assertEqual(m['email'], 'Mail')
        self.assertEqual(m['position'], 'Cargo')
        self.assertEqual(m['is_active'], 'Estado')
        self.assertEqual(m['hire_date'], 'F. Ingreso')
        self.assertEqual(len(m), 7)           # «Empezó a trabajar» no se reconoce: la persona lo asigna a mano
        self.assertNotIn('Empezó a trabajar', m.values())
        m = importer.sugerir_mapeo(importer.CAMPOS_LEGAJO, ['Apellido y Nombre', 'DNI'])
        self.assertEqual(m['nombre_completo'], 'Apellido y Nombre')
        # variantes habituales de un sistema viejo: con y sin «de», con mayúsculas y símbolos
        m = importer.sugerir_mapeo(importer.CAMPOS_LEGAJO, ['FECHA INGRESO', 'Fecha del Egreso', 'Nº de Legajo', 'Teléfono de contacto'])
        self.assertEqual(m['hire_date'], 'FECHA INGRESO')
        self.assertEqual(m['termination_date'], 'Fecha del Egreso')
        self.assertEqual(m['employee_leg'], 'Nº de Legajo')
        self.assertEqual(m['phone'], 'Teléfono de contacto')

    def test_valida_mapeo(self):
        # Cada caso falla por una causa distinta: falta identificar a la persona, columna repetida, falta un dato obligatorio.
        h = ['Apellido', 'Nombre', 'DNI']
        self.assertFalse(importer.validar_mapeo('employees', {'last_name': 'Apellido', 'first_name': 'Nombre', 'dni': 'DNI'}, h))
        self.assertTrue(importer.validar_mapeo('employees', {'last_name': 'Apellido', 'first_name': 'Nombre'}, h))   # sin legajo/DNI/correo
        self.assertTrue(importer.validar_mapeo('employees', {'last_name': 'Apellido', 'first_name': 'Apellido', 'dni': 'DNI'}, h))  # columna repetida
        self.assertTrue(importer.validar_mapeo('absences', {'dni': 'DNI'}, h))                                        # sin fecha de inicio

    # ---- valores ----
    def test_fechas(self):
        f = importer.parsear_fecha
        self.assertEqual(f('01/03/2022'), datetime.date(2022, 3, 1))
        self.assertEqual(f('2022-03-01 00:00:00'), datetime.date(2022, 3, 1))
        self.assertEqual(f('1-3-22'), datetime.date(2022, 3, 1))
        self.assertEqual(f('44621'), datetime.date(2022, 3, 1))     # número de serie de Excel
        for malo in ('31/02/2022', 'ayer', '13/13/2020', '01/03/1800'):
            with self.assertRaises(ValueError):
                f(malo)

    def test_activo(self):
        for v in ('Sí', 'si', 'ACTIVO', '1', 'x'):
            self.assertIs(importer.parsear_activo(v), True)
        for v in ('No', 'Baja', 'inactivo', '0'):
            self.assertIs(importer.parsear_activo(v), False)
        with self.assertRaises(ValueError):
            importer.parsear_activo('quizás')

    # ---- legajos ----
    def test_revision_no_escribe_nada(self):
        # planear() es la «vista previa» de la pantalla de revisión: no crea legajos ni catálogos.
        job = self.job(CABECERA + FILAS_OK)
        plan = importer.planear(job)
        self.assertEqual(plan.conteo()['nuevo'], 2)
        self.assertEqual(Employee.objects.count(), 0)
        self.assertEqual(Area.objects.count(), 0)
        self.assertIn('Área', plan.catalogos_nuevos)

    def test_importa_y_normaliza(self):
        job = self.job(CABECERA + FILAS_OK)
        plan, abortado, creados = importer.aplicar(job)
        self.assertFalse(abortado)
        self.assertEqual(Employee.objects.count(), 2)
        ana = Employee.objects.get(employee_leg='101')
        self.assertEqual(ana.dni, '30111222')              # sin puntos
        self.assertEqual(ana.email, 'ana@x.com')           # en minúsculas
        self.assertEqual(ana.cuil, '27-30111222-4')
        self.assertTrue(ana.is_active)
        self.assertEqual(ana.area_rel.name, 'Laboratorio')
        self.assertEqual(ana.sector_rel.area_rel, ana.area_rel)
        luis = Employee.objects.get(employee_leg='102')
        self.assertFalse(luis.is_active)
        self.assertEqual(luis.termination_date, datetime.date(2024, 12, 31))
        self.assertEqual(luis.termination_reason_rel.name, 'Renuncia')
        self.assertIn('Área', creados)

    def test_reimportar_no_duplica(self):
        # Importar dos veces el mismo archivo no duplica: sin «actualizar» las filas se omiten; con «actualizar» salen iguales.
        texto = CABECERA + FILAS_OK
        importer.aplicar(self.job(texto))
        plan, _a, _c = importer.aplicar(self.job(texto))
        self.assertEqual(Employee.objects.count(), 2)
        self.assertEqual(plan.conteo()['omitida'], 2)
        plan = importer.planear(self.job(texto, opciones={'actualizar': True}))
        self.assertEqual(plan.conteo()['igual'] + plan.conteo()['actualiza'], 2)
        self.assertEqual(plan.conteo()['nuevo'], 0)

    def test_actualizar_completa_sin_borrar(self):
        # Con «actualizar», una celda vacía del CSV nunca borra un dato que ya estaba cargado.
        importer.aplicar(self.job(CABECERA + FILAS_OK))
        texto = 'Legajo;Teléfono;Puesto\r\n101;11 5555-1234;\r\n'
        job = self.job(texto, opciones={'actualizar': True})
        plan, _a, _c = importer.aplicar(job)
        self.assertEqual(plan.conteo()['actualiza'], 1)
        ana = Employee.objects.get(employee_leg='101')
        self.assertEqual(ana.phone, '11 5555-1234')
        self.assertEqual(ana.position, 'Técnica')           # el puesto vacío del CSV no borró el dato
        self.assertEqual(ana.email, 'ana@x.com')

    def test_errores_por_fila(self):
        # Una fila mala no frena a las buenas: cada fila queda con su estado y solo se importan las correctas.
        texto = CABECERA + (
            '201;Soto;Eva;111;;eva@x.com;RRHH;;;;32/13/2020;Sí;;\r\n'          # fecha inválida
            '202;Ruiz;Tomás;222;;sin-arroba;RRHH;;;;01/01/2020;Sí;;\r\n'       # correo inválido
            '203;Vera;Lía;333;;;RRHH;;;;01/01/2020;Sí;;\r\n'                   # sin correo: se puede (es opcional)
            '204;Díaz;Juan;444;;juan@x.com;;;;;01/01/2020;Sí;;\r\n'            # sin puesto: se puede (es opcional)
            '205;Paz;Rita;555;;rita@x.com;RRHH;;;;01/01/2020;Sí;01/01/2019;\r\n'   # egreso antes del ingreso
            '206;Mar;Eli;666;;eli@x.com;RRHH;;;;01/01/2020;tal vez;;\r\n'      # activo incomprensible
            '207;Oro;Ema;777;;ema@x.com;RRHH;;;;01/01/2020;Sí;;\r\n'           # correcta
            '207;Oro;Ema;777;;ema2@x.com;RRHH;;;;01/01/2020;Sí;;\r\n'          # legajo repetido en el archivo
            '208;Gil;Ana;888;;;RRHH;;;;;Sí;;\r\n')                             # sin fecha de ingreso
        plan = importer.planear(self.job(texto))
        estados = [f.estado for f in plan.filas]
        self.assertEqual(estados, ['error', 'error', 'nuevo', 'nuevo', 'error', 'error', 'nuevo', 'error', 'error'])
        self.assertIn('fila 8', ' '.join(plan.filas[7].errores).replace('Fila', 'fila'))
        self.assertIn('Falta la fecha de ingreso.', plan.filas[8].errores)
        importer.aplicar(self.job(texto))
        self.assertEqual(Employee.objects.count(), 3)       # solo se importaron las correctas
        self.assertIsNone(Employee.objects.get(employee_leg='203').email)

    def test_alcanza_con_legajo_dni_o_cuil_para_completar(self):
        # Para completar legajos no se pide el nombre: cada fila se reconoce por cualquiera de los tres datos.
        importer.aplicar(self.job(CABECERA + FILAS_OK))
        for columna, ana, luis in (('Legajo', '101', '102'), ('DNI', '30.111.222', '28333444'), ('CUIL', '27301112224', '20-28333444-1')):
            with self.subTest(columna):
                sector = f'Sector {columna}'
                job = self.job(f'{columna};Puesto;Ocupa el puesto desde;Área;Sector\r\n{ana};Técnica;01/03/2023;Planta;{sector}\r\n'
                               f'{luis};Técnica;01/03/2023;Planta;{sector}\r\n', opciones={'actualizar': True})
                self.assertEqual(importer.validar_mapeo('employees', job.mapping, job.headers), [])
                plan, _a, _c = importer.aplicar(job)
                self.assertEqual([f.estado for f in plan.filas], ['actualiza', 'actualiza'])
                self.assertEqual(set(Employee.objects.values_list('area_rel__name', 'sector_rel__name', 'position')),
                                 {('Planta', sector, 'Técnica')})
        self.assertEqual(set(Employee.objects.values_list('last_name', 'first_name', 'dni')),
                         {('Pérez', 'Ana', '30111222'), ('Gómez', 'Luis', '28333444')})          # lo demás no se toca

    def test_sin_nombre_no_se_dan_altas(self):
        # Un dato mal escrito o vacío no crea un legajo sin nombre: la fila queda con error y dice qué revisar.
        importer.aplicar(self.job(CABECERA + FILAS_OK))
        plan, _a, _c = importer.aplicar(self.job('Legajo;DNI;Área\r\n999;;Planta\r\n;30999888;Planta\r\n;;Planta\r\n101;28333444;Planta\r\n',
                                                 opciones={'actualizar': True}))
        self.assertEqual([f.estado for f in plan.filas], ['error'] * 4)
        errores = [' '.join(f.errores) for f in plan.filas]
        self.assertIn('No hay nadie cargado con legajo 999', errores[0])
        self.assertIn('No hay nadie cargado con DNI 30999888', errores[1])
        self.assertIn('no se puede saber de quién es', errores[2])
        self.assertIn('personas distintas', errores[3])
        self.assertEqual(Employee.objects.count(), 2)

    def test_un_error_al_guardar_no_arrastra_a_las_filas_siguientes(self):
        # La primera fila crea el área pero falla al guardar (correo viejo mal escrito): el área se deshace con ella
        # y la segunda fila la tiene que volver a crear.
        importer.aplicar(self.job(CABECERA + FILAS_OK))
        Employee.objects.filter(employee_leg='101').update(email='mal escrito')
        texto = 'Legajo;Área;Sector\r\n101;Planta;{}\r\n102;Planta;Línea 1\r\n'
        plan, _a, creados = importer.aplicar(self.job(texto.format('Línea 1'), opciones={'actualizar': True}))
        self.assertEqual([f.estado for f in plan.filas], ['error', 'actualiza'])
        luis = Employee.objects.get(employee_leg='102')
        self.assertEqual((luis.area_rel.name, luis.sector_rel.name, luis.sector_rel.area_rel.name), ('Planta', 'Línea 1', 'Planta'))
        self.assertEqual(creados, {'Área': ['Planta'], 'Sector': ['Línea 1']})
        # lo que solo pedía la fila que falló no figura como creado
        plan, _a, creados = importer.aplicar(self.job(texto.format('Línea 2'), opciones={'actualizar': True}))
        self.assertEqual(creados, {})

    def test_nombre_en_una_columna_sin_coma(self):
        # «Pérez Ana» no se puede separar: si la persona ya está, se avisa y se carga lo demás; si es nueva, es un error.
        importer.aplicar(self.job(CABECERA + FILAS_OK))
        plan, _a, _c = importer.aplicar(self.job('Legajo;Apellido y nombre;Área\r\n101;Perez Ana;Planta\r\n999;Ruiz Eva;Planta\r\n',
                                                 opciones={'actualizar': True}))
        self.assertEqual([f.estado for f in plan.filas], ['actualiza', 'error'])
        self.assertIn('quedó como estaba', ' '.join(plan.filas[0].avisos))
        ana = Employee.objects.get(employee_leg='101')
        self.assertEqual((ana.last_name, ana.first_name, ana.area_rel.name), ('Pérez', 'Ana', 'Planta'))

    def test_reingreso_queda_en_el_historial_de_la_misma_persona(self):
        # Una persona = un legajo: volver a entrar archiva el período anterior en vez de crear otro legajo (ver Employee.registrar_reingreso).
        importer.aplicar(self.job(CABECERA + '101;Pérez;Ana;30111222;27-30111222-4;ana@x.com;Técnica;;;;01/02/2015;No;01/03/2018;Renuncia\r\n'))
        ana = Employee.objects.get()
        # un legajo nuevo con el DNI de alguien que ya está no crea otra persona: el reingreso se registra desde la ficha
        texto = CABECERA + '150;Pérez;Ana;30111222;27-30111222-4;ana.perez@x.com;Técnica;;;;01/06/2021;Sí;;\r\n'
        plan = importer.planear(self.job(texto))
        self.assertEqual(plan.filas[0].estado, 'error')
        self.assertIn('registrá el reingreso', ' '.join(plan.filas[0].errores))
        # reingreso: una sola persona, con el período anterior en el historial
        from .models import EmploymentPeriod
        with self.assertRaises(ValidationError):
            ana.registrar_reingreso(datetime.date(2017, 1, 1))          # antes del egreso
        periodo = ana.registrar_reingreso(datetime.date(2021, 6, 1), employee_leg='150', position='Supervisora')
        ana.refresh_from_db()
        self.assertEqual((ana.employee_leg, ana.dni, ana.is_active, ana.termination_date, ana.position),
                         ('150', '30111222', True, None, 'Supervisora'))
        self.assertEqual((periodo.employee_leg, periodo.hire_date, periodo.termination_date, periodo.termination_reason_rel.name),
                         ('101', datetime.date(2015, 2, 1), datetime.date(2018, 3, 1), 'Renuncia'))
        self.assertEqual(list(ana.employment_history.all()), [periodo])
        self.assertEqual(Employee.objects.count(), 1)
        with self.assertRaises(ValidationError):
            ana.registrar_reingreso(datetime.date(2024, 1, 1))          # está activa
        # el número de legajo viejo sigue reconociendo a la persona (sin cambiarle el número actual)
        plan, _a, _c = importer.aplicar(self.job('Legajo;Teléfono\r\n101;11 4444-0000\r\n', opciones={'actualizar': True}))
        self.assertEqual((plan.filas[0].estado, plan.filas[0].id), ('actualiza', ana.pk))
        self.assertIn('ingreso anterior', ' '.join(plan.filas[0].avisos))
        ana.refresh_from_db()
        self.assertEqual((ana.employee_leg, ana.phone), ('150', '11 4444-0000'))
        plan = importer.planear(self.job('Legajo;Motivo;Desde\r\n101;Enfermedad;10/03/2025\r\n', kind='absences'))
        self.assertEqual((plan.filas[0].estado, plan.filas[0].datos['employee_id']), ('nuevo', ana.pk))
        # el DNI es único
        otra = Employee(first_name='X', last_name='Y', dni='30111222', hire_date=datetime.date(2020, 1, 1))
        with self.assertRaises(ValidationError):
            otra.full_clean()

    def test_correo_provisorio_y_nombre_completo(self):
        texto = 'Apellido y Nombre;DNI;Puesto;Ingreso\r\nTorres, María Laura;40111222;Cajera;01/02/2021\r\n'
        plan = importer.planear(self.job(texto))
        self.assertEqual(plan.filas[0].estado, 'nuevo')     # el correo es opcional
        plan, _a, _c = importer.aplicar(self.job(texto, opciones={'correo_provisorio': True}))
        e = Employee.objects.get()
        self.assertEqual((e.last_name, e.first_name), ('Torres', 'María Laura'))
        self.assertTrue(e.email.endswith('@cronon.invalid'))

    def test_catalogos_sin_crear(self):
        plan = importer.planear(self.job(CABECERA + FILAS_OK, opciones={'crear_catalogos': False}))
        self.assertEqual(plan.conteo()['error'], 2)
        Area.objects.create(name='LABORATORIO')
        Sector.objects.create(name='Reparaciones')
        SocialWork.objects.create(name='osde')
        plan = importer.planear(self.job(CABECERA + FILAS_OK.split('\r\n')[0] + '\r\n', opciones={'crear_catalogos': False}))
        self.assertEqual(plan.conteo()['nuevo'], 1)         # encuentra los nombres sin importar mayúsculas

    def test_detener_si_hay_errores_no_guarda_nada(self):
        # Con «detener_si_error» un solo error cancela toda la importación (tampoco se crean catálogos).
        texto = CABECERA + FILAS_OK + '203;Vera;Lía;333;;;RRHH;;;;32/13/2020;Sí;;\r\n'
        plan, abortado, creados = importer.aplicar(self.job(texto, opciones={'detener_si_error': True}))
        self.assertTrue(abortado)
        self.assertEqual(Employee.objects.count(), 0)
        self.assertEqual(Area.objects.count(), 0)
        self.assertEqual(creados, {})

    def test_persona_ambigua(self):
        # El legajo apunta a una persona y el DNI a otra: no se adivina cuál es, la fila es un error.
        importer.aplicar(self.job(CABECERA + FILAS_OK))
        texto = 'Legajo;DNI;Apellido;Nombre\r\n101;28333444;X;Y\r\n'    # legajo de Ana + DNI de Luis
        plan = importer.planear(self.job(texto, opciones={'actualizar': True}))
        self.assertEqual(plan.filas[0].estado, 'error')

    # ---- ausencias ----
    def test_ausencias(self):
        importer.aplicar(self.job(CABECERA + FILAS_OK))
        texto = ('Legajo;Motivo;Desde;Hasta;Observaciones\r\n'
                 '101;Enfermedad;10/03/2025;12/03/2025;Gripe\r\n'
                 '101;Viaje;20/03/2025;;\r\n'
                 '999;Enfermedad;10/03/2025;12/03/2025;\r\n'
                 '102;Estudio;12/03/2025;10/03/2025;\r\n')
        job = self.job(texto, kind='absences')
        plan = importer.planear(job)
        self.assertEqual([f.estado for f in plan.filas], ['nuevo', 'nuevo', 'error', 'error'])
        importer.aplicar(job)
        self.assertEqual(AbsenceCertificate.objects.count(), 2)
        viaje = AbsenceCertificate.objects.get(start_date=datetime.date(2025, 3, 20))
        self.assertEqual(viaje.reason, 'OTRO')
        self.assertEqual(viaje.end_date, viaje.start_date)
        self.assertIn('Viaje', viaje.observations)
        plan, _a, _c = importer.aplicar(self.job(texto, kind='absences'))
        self.assertEqual(AbsenceCertificate.objects.count(), 2)  # no se duplican
        self.assertEqual(plan.conteo()['igual'], 2)

    # ---- archivo de errores ----
    def test_csv_de_errores_neutraliza_formulas(self):
        salida = importer.errores_csv(['Nombre'], [{'nro': 2, 'mensajes': ['mal'], 'celdas': ['=HYPERLINK("x")']}])
        self.assertIn("'=HYPERLINK", salida)


class PantallasTests(TestCase):
    """Pantallas de importación (flujo completo y permisos), certificados de ausencia, alta de legajos y acceso a /media.

    `self.c` es un cliente con sesión iniciada de una persona de RR.HH. (permiso add_employee); `lector` no tiene permisos.
    """

    @classmethod
    def setUpTestData(cls):
        cls.rrhh = User.objects.create_user('rrhh', password='clave-de-prueba-1234')
        cls.rrhh.user_permissions.add(Permission.objects.get(codename='add_employee'))
        cls.lector = User.objects.create_user('lector', password='clave-de-prueba-1234')

    def setUp(self):
        cache.clear()
        self.c = Client()
        self.c.force_login(self.rrhh)

    def test_requiere_sesion_y_permiso(self):
        # Sin sesión va al login, sin permiso da 403, y a quien no puede importar ni se le muestra el enlace.
        r = Client().get(reverse('import_home'))
        self.assertEqual(r.status_code, 302)
        self.assertIn('/accounts/login/', r['Location'])
        sin_permiso = Client()
        sin_permiso.force_login(self.lector)
        self.assertEqual(sin_permiso.get(reverse('import_home')).status_code, 403)
        self.assertEqual(sin_permiso.get(reverse('employee_list')).status_code, 200)
        r = sin_permiso.get(reverse('dashboard'))
        self.assertNotContains(r, 'Importar datos')

    def test_flujo_completo(self):
        # Recorre las pantallas en orden: subir, asignar columnas, revisar, aplicar y ver el resultado.
        r = self.c.get(reverse('import_home'))
        self.assertContains(r, 'Importar datos')
        archivo = SimpleUploadedFile('legajos.csv', csv_bytes(CABECERA, FILAS_OK), content_type='text/csv')
        r = self.c.post(reverse('import_upload'), {'kind': 'employees', 'archivo': archivo})
        job = ImportJob.objects.get()
        self.assertRedirects(r, reverse('import_columns', args=[job.pk]))
        self.assertEqual(job.mapping['email'], 'Mail')
        self.assertEqual(job.delimiter, ';')
        self.assertEqual(job.encoding, 'cp1252')
        r = self.c.get(reverse('import_columns', args=[job.pk]))
        self.assertContains(r, 'Asigná las columnas')
        # asignación de columnas y opciones
        datos = {f'col_{k}': v for k, v in job.mapping.items()}
        datos.update({'op_crear_catalogos': '1'})
        r = self.c.post(reverse('import_columns', args=[job.pk]), datos)
        self.assertRedirects(r, reverse('import_review', args=[job.pk]))
        r = self.c.get(reverse('import_review', args=[job.pk]))
        self.assertContains(r, 'todavía no se guardó nada')
        self.assertEqual(Employee.objects.count(), 0)
        r = self.c.post(reverse('import_apply', args=[job.pk]))
        self.assertRedirects(r, reverse('import_result', args=[job.pk]))
        self.assertEqual(Employee.objects.count(), 2)
        job.refresh_from_db()
        self.assertEqual(job.status, 'applied')
        self.assertEqual(job.content, '')                   # el contenido del archivo se descarta
        self.assertEqual(job.summary['conteo']['nuevo'], 2)
        self.assertContains(self.c.get(reverse('import_result', args=[job.pk])), 'Importación terminada')
        # un segundo "Importar" (doble clic) no repite nada
        self.c.post(reverse('import_apply', args=[job.pk]))
        self.assertEqual(Employee.objects.count(), 2)
        # las pantallas de legajos muestran lo importado, con área y motivo de baja
        r = self.c.get(reverse('employee_list'))
        self.assertContains(r, 'Pérez, Ana')
        self.assertContains(r, 'Laboratorio')
        self.assertContains(r, 'Renuncia')

    def test_archivo_sin_nombres_completa_los_que_ya_estan(self):
        # Como la plantilla con solo el legajo y el área completos: queda activado «Actualizar», también si se lo destilda.
        Employee.objects.create(employee_leg='101', last_name='Pérez', first_name='Ana', hire_date=datetime.date(2022, 3, 1))
        for texto in ('Legajo;Área\r\n101;Planta\r\n', 'Legajo;Nombre;Apellido;Área\r\n101;;;Planta\r\n'):
            self.c.post(reverse('import_upload'), {'kind': 'employees', 'archivo': SimpleUploadedFile('a.csv', csv_bytes(texto))})
            job = ImportJob.objects.latest('created_at')
            self.assertTrue(job.options['actualizar'])
            r = self.c.post(reverse('import_columns', args=[job.pk]), {'col_employee_leg': 'Legajo', 'col_area': 'Área', 'op_crear_catalogos': '1'}, follow=True)
            self.assertRedirects(r, reverse('import_review', args=[job.pk]))
            self.assertContains(r, 'se usa para actualizar los legajos que ya existen')
            self.assertEqual(r.context['conteo']['actualiza'], 1)
        # con nombres en el archivo se respeta lo que elija la persona
        self.c.post(reverse('import_upload'), {'kind': 'employees', 'archivo': SimpleUploadedFile('a.csv', csv_bytes(CABECERA, FILAS_OK))})
        job = ImportJob.objects.latest('created_at')
        self.assertFalse(job.options['actualizar'])
        # sin ningún dato para reconocer a la persona no se puede seguir
        r = self.c.post(reverse('import_columns', args=[job.pk]), {'col_area': 'Área'})
        self.assertContains(r, 'Asigná al menos el legajo, el DNI o el CUIL')

    def test_archivos_invalidos(self):
        for nombre, contenido in (('x.xlsx', b'PK\x03\x04...'), ('x.csv', b'PK\x03\x04...'), ('x.csv', b'solo una columna\r\n1\r\n')):
            r = self.c.post(reverse('import_upload'), {'kind': 'employees', 'archivo': SimpleUploadedFile(nombre, contenido)}, follow=True)
            self.assertEqual(ImportJob.objects.count(), 0)
            self.assertContains(r, 'alert error')

    def test_descarga_errores_y_plantilla(self):
        texto = CABECERA + '203;Vera;Lía;333;;;RRHH;;;;32/13/2020;Sí;;\r\n'
        r = self.c.post(reverse('import_upload'), {'kind': 'employees', 'archivo': SimpleUploadedFile('a.csv', csv_bytes(texto))})
        job = ImportJob.objects.get()
        r = self.c.get(reverse('import_errors', args=[job.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertIn('no es una fecha válida', r.content.decode('utf-8-sig'))
        r = self.c.get(reverse('import_template', args=['employees']))
        self.assertIn('Fecha de ingreso', r.content.decode('utf-8-sig'))

    def test_cancelar_descarta_el_archivo(self):
        self.c.post(reverse('import_upload'), {'kind': 'employees', 'archivo': SimpleUploadedFile('a.csv', csv_bytes(CABECERA, FILAS_OK))})
        job = ImportJob.objects.get()
        self.c.post(reverse('import_cancel', args=[job.pk]))
        job.refresh_from_db()
        self.assertEqual((job.status, job.content), ('cancelled', ''))

    # ---- certificados ----
    def _empleado(self):
        """Un legajo mínimo (Pérez, Ana, nº 101) para las pruebas de certificados."""
        return Employee.objects.create(first_name='Ana', last_name='Pérez', email='ana@x.com', position='Técnica',
                                       hire_date=datetime.date(2022, 3, 1), employee_leg='101')

    def _form_ausencia(self, emp, **extra):
        """Datos POST de un certificado de enfermedad del 3 al 5/3/2025; `extra` pisa o agrega campos."""
        tipo, _ = LeaveType.objects.get_or_create(code=5, defaults={'name': 'Licencia por Enfermedad', 'marks_absence': True,
                                                                    'certificate_reason': 'ENFERMEDAD'})
        datos = {'employee': emp.pk, 'leave_type': tipo.pk, 'start_date': '2025-03-03', 'end_date': '2025-03-05'}
        datos.update(extra)
        return datos

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_certificado_se_guarda_completo_o_nada(self):
        # Si un archivo adjunto es inválido no se guarda el certificado (antes quedaba un certificado sin su archivo).
        emp = self._empleado()
        malo = SimpleUploadedFile('virus.html', b'<script>alert(1)</script>')
        r = self.c.post(reverse('absence_create'), self._form_ausencia(emp, archivos=malo))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(AbsenceCertificate.objects.count(), 0)    # antes quedaba un certificado sin archivo
        bueno = SimpleUploadedFile('cert.pdf', b'%PDF-1.4 contenido')
        r = self.c.post(reverse('absence_create'), self._form_ausencia(emp, archivos=bueno))
        self.assertRedirects(r, reverse('attendance_list'))
        self.assertEqual(AbsenceCertificate.objects.count(), 1)
        self.assertEqual(AbsenceCertificateDocument.objects.count(), 1)

    def test_certificado_fecha_fin_anterior(self):
        emp = self._empleado()
        r = self.c.post(reverse('absence_create'), self._form_ausencia(emp, start_date='2025-03-05', end_date='2025-03-01'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(AbsenceCertificate.objects.count(), 0)

    def test_busqueda_de_certificados_por_legajo(self):
        emp = self._empleado()
        AbsenceCertificate.objects.create(employee=emp, reason='OTRO', start_date=datetime.date(2025, 1, 1), end_date=datetime.date(2025, 1, 1))
        self.assertContains(self.c.get(reverse('attendance_list') + '?q=101'), 'Pérez, Ana')
        self.assertNotContains(self.c.get(reverse('attendance_list') + '?q=zzz'), 'Pérez, Ana')

    # ---- legajos ----
    def _form_legajo(self, **extra):
        """Datos POST mínimos para dar de alta un legajo con una fila de documento (formset «documents»); `extra` los pisa."""
        datos = {'first_name': 'Eva', 'last_name': 'Soto', 'email': 'EVA@x.com', 'position': 'RRHH', 'hire_date': '2025-02-01',
                 'is_active': 'on', 'dni': '30.111.999', 'documents-TOTAL_FORMS': '1', 'documents-INITIAL_FORMS': '0',
                 'documents-MIN_NUM_FORMS': '0', 'documents-MAX_NUM_FORMS': '1000', 'documents-0-title': 'DNI'}
        datos.update(extra)
        return datos

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_alta_de_legajo_valida_adjuntos_y_normaliza(self):
        # Rechaza un adjunto con extensión no permitida y uno que dice ser PDF pero no lo es; el válido se guarda,
        # y el DNI y el correo se normalizan (sin puntos, en minúsculas).
        malo = SimpleUploadedFile('malo.html', b'<script>alert(1)</script>')
        r = self.c.post(reverse('employee_create'), self._form_legajo(**{'documents-0-document': malo}))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Employee.objects.count(), 0)
        falso = SimpleUploadedFile('falso.pdf', b'<html>no soy un pdf</html>')           # extensión PDF, contenido no
        r = self.c.post(reverse('employee_create'), self._form_legajo(**{'documents-0-document': falso}))
        self.assertEqual(Employee.objects.count(), 0)
        ok = SimpleUploadedFile('dni.pdf', b'%PDF-1.4 ...')
        r = self.c.post(reverse('employee_create'), self._form_legajo(**{'documents-0-document': ok}))
        emp = Employee.objects.get()
        self.assertRedirects(r, reverse('employee_detail', args=[emp.pk]))
        self.assertEqual((emp.dni, emp.email), ('30111999', 'eva@x.com'))
        self.assertEqual(EmployeeDocument.objects.count(), 1)

    def test_egreso_anterior_al_ingreso(self):
        r = self.c.post(reverse('employee_create'), self._form_legajo(termination_date='2020-01-01'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Employee.objects.count(), 0)

    # ---- archivos subidos ----
    def test_los_archivos_subidos_exigen_sesion(self):
        # /media/ solo se sirve con sesión, con el tipo de contenido correcto y sin salirse de la carpeta de archivos.
        carpeta = tempfile.mkdtemp()
        try:
            with override_settings(MEDIA_ROOT=carpeta):
                import os
                os.makedirs(os.path.join(carpeta, 'employees', 'docs'))
                with open(os.path.join(carpeta, 'employees', 'docs', 'a.pdf'), 'wb') as f:
                    f.write(b'%PDF-1.4 prueba')
                r = Client().get('/media/employees/docs/a.pdf')
                self.assertEqual(r.status_code, 302)                      # sin sesión: al login
                r = self.c.get('/media/employees/docs/a.pdf')
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r['Content-Type'], 'application/pdf')
                self.assertEqual(self.c.get('/media/../db.sqlite3').status_code, 404)
                self.assertEqual(self.c.get('/media/employees/docs/../../../manage.py').status_code, 404)
        finally:
            shutil.rmtree(carpeta, ignore_errors=True)


@override_settings(LOGIN_MAX_INTENTOS=3)
class IngresoTests(TestCase):
    """Inicio de sesión: bloqueo por intentos fallidos (tope LOGIN_MAX_INTENTOS) y pantalla única de ingreso."""

    def setUp(self):
        cache.clear()
        User.objects.create_user('rrhh', password='clave-de-prueba-1234')

    def test_bloquea_tras_varios_intentos_fallidos(self):
        # El bloqueo se cuenta por usuario + IP: desde otra IP se puede entrar.
        c = Client()
        for _ in range(3):
            self.assertEqual(c.post(reverse('login'), {'username': 'rrhh', 'password': 'mala'}).status_code, 200)
        r = c.post(reverse('login'), {'username': 'rrhh', 'password': 'clave-de-prueba-1234'})
        self.assertEqual(r.status_code, 429)                      # ni con la clave correcta mientras dura el bloqueo
        otro = Client()
        r = otro.post(reverse('login'), {'username': 'rrhh', 'password': 'clave-de-prueba-1234'}, HTTP_X_FORWARDED_FOR='9.9.9.9')
        self.assertEqual(r.status_code, 302)                      # otra IP no se ve afectada

    def test_el_admin_usa_la_misma_pantalla_de_ingreso(self):
        r = Client().get('/admin/login/?next=/admin/')
        self.assertEqual(r.status_code, 302)
        self.assertIn('/accounts/login/', r['Location'])
        self.assertIn('next=/admin/', r['Location'])
        # una persona sin permisos de administración no queda en un bucle de redirecciones
        c = Client()
        c.force_login(User.objects.get(username='rrhh'))
        r = c.get('/admin/', follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn('/accounts/login/', r.redirect_chain[-1][0])

    def test_ingreso_correcto(self):
        r = Client().post(reverse('login'), {'username': 'rrhh', 'password': 'clave-de-prueba-1234'})
        self.assertRedirects(r, reverse('dashboard'), fetch_redirect_response=False)
