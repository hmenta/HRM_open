"""Pruebas del buscador de legajos (sin distinguir tildes ni mayúsculas, en vivo) y de la exportación a Excel.

Correr:  python manage.py test employees.tests_busqueda      (con DEBUG=True o SECRET_KEY definido en el entorno)
Todos los datos son inventados.

Qué cubre:
  * FuncionesDeBusqueda: las funciones puras de búsqueda.py (sin_tildes, palabras_de_busqueda).
  * BuscadorDeLegajos / OrdenDeLaLista: el listado de legajos con el buscador y el orden alfabético, que tienen que
    ignorar tildes y mayúsculas igual en SQLite y en PostgreSQL.
  * ExportacionAExcel: la descarga .xlsx (exportar.py): permisos, hojas, enlace de cada fila con su persona, datos
    reservados, recibos y protección contra fórmulas y caracteres de control.
  * TextoConNul: el carácter NUL en un buscador (PostgreSQL lo rechaza) no debe dar error 500.
"""
import datetime
import io
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from .busqueda import palabras_de_busqueda, sin_tildes
from .models import (AbsenceCertificate, AttendanceRecord, CaseEntry, Employee, EmployeeCase, EmployeeDocument,
                     EmploymentPeriod, ExpenseBatch, ExpenseReport, FamilyMember, LeaveType, PaySlip)
from .tests_pantallas import cerrar, cliente, usuario


def persona(n, nombre, apellido, **extra):
    """Crea un legajo de prueba. El número `n` define el legajo (100 + n), el DNI, el CUIL y el correo, para que no se repitan."""
    datos = {'first_name': nombre, 'last_name': apellido, 'employee_leg': str(100 + n), 'dni': f'3011{n:04d}',
             'cuil': f'20-3011{n:04d}-5', 'email': f'persona{n}@example.com', 'hire_date': datetime.date(2022, 3, 1),
             'position': 'Técnica'}
    datos.update(extra)
    return Employee.objects.create(**datos)


def nombres(respuesta):
    """Los «Apellido, Nombre» de la página de resultados del listado de legajos, en el orden en que salen."""
    return [f'{e.last_name}, {e.first_name}' for e in respuesta.context['page']]


class FuncionesDeBusqueda(TestCase):
    """Las funciones de normalización de búsqueda.py, probadas solas."""

    def test_sin_tildes(self):
        self.assertEqual(sin_tildes('Martín'), 'martin')
        self.assertEqual(sin_tildes('  ÁÉÍÓÚ Üü Ñandú  '), 'aeiou uu nandu')
        self.assertEqual(sin_tildes('Núñez'), 'nunez')
        self.assertEqual(sin_tildes(''), '')
        self.assertIsNone(sin_tildes(None))

    def test_palabras_ignoran_comas_y_espacios(self):
        self.assertEqual(palabras_de_busqueda('  Pérez,  Ana ;'), ['perez', 'ana'])
        self.assertEqual(palabras_de_busqueda(''), [])
        self.assertEqual(palabras_de_busqueda(' , ; '), [])


class BuscadorDeLegajos(TestCase):
    """El buscador del listado de legajos (?q=...): no distingue tildes ni mayúsculas y busca en varios campos."""

    @classmethod
    def setUpTestData(cls):
        cls.lector = usuario('lector')
        persona(1, 'Martín', 'Gómez')
        persona(2, 'Martin', 'Pérez')
        persona(3, 'MARTIN', 'Ruiz', position='Gerente')
        persona(4, 'Ana', 'Núñez')
        persona(5, 'Luis', 'Muñoz', position='Analista de Sistemas')
        persona(6, 'Ana', 'Pérez', is_active=False)

    def buscar(self, texto, **extra):
        """Pide el listado con `q=texto` (más otros filtros) como un usuario sin permisos especiales."""
        return cliente(self.lector).get(reverse('employee_list'), {'q': texto, **extra})

    def test_martin_con_y_sin_tilde_y_en_mayusculas_encuentra_a_los_tres(self):
        esperado = ['Gómez, Martín', 'Pérez, Martin', 'Ruiz, MARTIN']
        for texto in ('martin', 'martín', 'MARTIN', 'MARTÍN', 'Martin', 'mart', 'tín'):
            with self.subTest(texto=texto):
                self.assertEqual(nombres(self.buscar(texto)), esperado)

    def test_apellidos_con_tilde_y_enie(self):
        for texto in ('nunez', 'núñez', 'NUÑEZ', 'nuñez', 'nunez'):
            with self.subTest(texto=texto):
                self.assertEqual(nombres(self.buscar(texto)), ['Núñez, Ana'])
        for texto in ('munoz', 'muñoz'):
            with self.subTest(texto=texto):
                self.assertEqual(nombres(self.buscar(texto)), ['Muñoz, Luis'])
        self.assertEqual(nombres(self.buscar('gomez')), ['Gómez, Martín'])
        self.assertEqual(nombres(self.buscar('perez')), ['Pérez, Ana', 'Pérez, Martin'])

    def test_varias_palabras_y_coma(self):
        self.assertEqual(nombres(self.buscar('perez ana')), ['Pérez, Ana'])
        self.assertEqual(nombres(self.buscar('Pérez, Ana')), ['Pérez, Ana'])
        self.assertEqual(nombres(self.buscar('ana, perez')), ['Pérez, Ana'])
        self.assertEqual(nombres(self.buscar('martin perez')), ['Pérez, Martin'])
        self.assertEqual(nombres(self.buscar('martin   ')), ['Gómez, Martín', 'Pérez, Martin', 'Ruiz, MARTIN'])

    def test_puesto_sin_tildes(self):
        esperado = ['Gómez, Martín', 'Núñez, Ana', 'Pérez, Martin']          # la Pérez que falta es una baja
        for texto in ('tecnica', 'técnica', 'TÉCNICA'):
            with self.subTest(texto=texto):
                self.assertEqual(nombres(self.buscar(texto, estado='activos')), esperado)
        self.assertEqual(nombres(self.buscar('analista de sistemas')), ['Muñoz, Luis'])
        self.assertEqual(nombres(self.buscar('ANÁLISIS')), [])      # no inventa coincidencias

    def test_legajo_dni_y_cuil_siguen_andando(self):
        self.assertEqual(nombres(self.buscar('104')), ['Núñez, Ana'])
        self.assertEqual(nombres(self.buscar('30110002')), ['Pérez, Martin'])
        self.assertEqual(nombres(self.buscar('20-30110005-5')), ['Muñoz, Luis'])

    def test_estado_y_busqueda_se_combinan(self):
        self.assertEqual(nombres(self.buscar('perez', estado='bajas')), ['Pérez, Ana'])
        self.assertEqual(nombres(self.buscar('perez', estado='activos')), ['Pérez, Martin'])

    def test_pagina_completa_y_fragmento_para_el_buscador_en_vivo(self):
        # Con parcial=1 la vista devuelve solo la tabla de resultados (la que reemplaza el buscador en vivo), no la página entera.
        c = cliente(self.lector)
        completa = c.get(reverse('employee_list'), {'q': 'martin'})
        self.assertContains(completa, 'data-vivo="#resultados"')
        self.assertContains(completa, 'id="resultados"')
        parcial = c.get(reverse('employee_list'), {'q': 'martin', 'parcial': '1'})
        self.assertEqual(parcial.status_code, 200)
        self.assertContains(parcial, 'Gómez, Martín')
        self.assertContains(parcial, '3 legajos')
        self.assertNotContains(parcial, '<html')
        self.assertNotContains(parcial, 'data-vivo')       # solo la tabla: nada del formulario ni del encabezado

    def test_los_enlaces_de_pagina_no_arrastran_el_parametro_parcial(self):
        # Los enlaces de paginación no deben llevar parcial=1: si no, al hacer clic se cargaría solo el fragmento.
        for n in range(10, 40):
            persona(n, f'Pedro{n}', 'Lopez')
        r = cliente(self.lector).get(reverse('employee_list'), {'q': 'pedro', 'parcial': '1'})
        self.assertContains(r, 'Siguiente')
        self.assertNotContains(r, 'parcial=')
        self.assertContains(r, 'q=pedro&amp;p=2')

    def test_sin_resultados_y_sin_sesion(self):
        self.assertContains(self.buscar('zzzz', parcial='1'), 'No hay legajos para mostrar')
        r = self.client.get(reverse('employee_list'), {'q': 'martin', 'parcial': '1'})
        self.assertEqual(r.status_code, 302)               # el buscador en vivo lo toma como «sesión vencida»

    def test_el_buscador_de_novedades_tambien_ignora_tildes(self):
        martin = Employee.objects.get(last_name='Gómez')
        tipo = LeaveType.objects.create(name='Vacaciones')
        AttendanceRecord.objects.create(employee=martin, date=datetime.date(2025, 1, 10), leave_type=tipo)
        r = cliente(self.lector).get(reverse('attendance_list'), {'q': 'martin gomez'})
        self.assertContains(r, 'Gómez')
        self.assertEqual(r.context['page'].paginator.count, 1)

    def test_el_buscador_de_viaticos_ignora_tildes(self):
        lote = ExpenseBatch.objects.create(number=7, date=datetime.date(2019, 5, 1), detail='Rendición Córdoba')
        ExpenseReport.objects.create(batch=lote, employee=Employee.objects.get(last_name='Gómez'), amount=Decimal('100'))
        c = cliente(self.lector)
        self.assertContains(c.get(reverse('expense_list'), {'q': 'cordoba'}), 'Rendición Córdoba')
        self.assertContains(c.get(reverse('expense_list'), {'q': 'martin'}), 'Rendición Córdoba')


class OrdenDeLaLista(TestCase):
    """Orden del listado: alfabético sin distinguir tildes ni mayúsculas (igual en SQLite y PostgreSQL)."""

    def test_el_orden_por_apellido_no_distingue_tildes_ni_mayusculas(self):
        for n, apellido in enumerate(('Zárate', 'Álvarez', 'Benítez', 'Ñandú', 'Nuñez', 'lopez', 'Alonso')):
            persona(n + 1, 'Ana', apellido)
        r = cliente(usuario('lector')).get(reverse('employee_list'))
        self.assertEqual([e.last_name for e in r.context['page']],
                         ['Alonso', 'Álvarez', 'Benítez', 'lopez', 'Ñandú', 'Nuñez', 'Zárate'])

    def test_misma_persona_en_el_orden_por_ingreso_y_nombres_repetidos(self):
        persona(1, 'Ana', 'Álvarez', hire_date=datetime.date(2020, 1, 1))
        persona(2, 'Ana', 'Benítez', hire_date=datetime.date(2020, 1, 1))
        persona(3, 'Ana', 'Alonso', hire_date=datetime.date(2021, 1, 1))
        r = cliente(usuario('lector')).get(reverse('employee_list'), {'orden': 'ingreso'})
        self.assertEqual([e.last_name for e in r.context['page']], ['Alonso', 'Álvarez', 'Benítez'])


# ------------------------------------------------------------------------------------------------
# Exportación a Excel
# ------------------------------------------------------------------------------------------------
class ExportacionAExcel(TestCase):
    """Descarga de legajos a Excel. Hay tres usuarios: `lector` (no puede exportar), `exporta` (solo export_data) y
    `exporta_todo` (además ve datos reservados y recibos). Los datos de ejemplo cubren cada hoja del libro."""

    @classmethod
    def setUpTestData(cls):
        cls.lector = usuario('lector')
        cls.exporta = usuario('exporta', 'export_data')
        cls.exporta_todo = usuario('exportatodo', 'export_data', 'view_sensitive', 'view_payslips')

        cls.ana = persona(1, 'Ana', 'Pérez', gross_salary=Decimal('987654.32'), bank_name='Banco Ficticio', cbu='0170099220000067890123',
                          medical_notes='Observacion medica reservada', mobile_phone='11 5555-0000',
                          legacy_data={'carnetart': 'ART-123', 'leg_prepaga': 'XYZ-PREPAGA', 'aspecto': 'normal'})
        cls.martin = persona(2, 'Martín', 'Gómez', is_active=False, termination_date=datetime.date(2024, 6, 30))
        cls.luis = persona(3, 'Luis', 'Muñoz')
        EmploymentPeriod.objects.create(employee=cls.martin, employee_leg='55', hire_date=datetime.date(2015, 1, 5),
                                        termination_date=datetime.date(2019, 1, 5), position='Cadete')
        FamilyMember.objects.create(employee=cls.ana, full_name='Hijo Ficticio', relationship='Hijo/a', in_health_plan=True)
        tipo = LeaveType.objects.create(name='Vacaciones')
        AttendanceRecord.objects.create(employee=cls.ana, date=datetime.date(2025, 1, 10), leave_type=tipo,
                                        time_in=datetime.time(9, 5), comments='con comentario')
        AttendanceRecord.objects.create(employee=cls.martin, date=datetime.date(2025, 1, 11), leave_type=tipo)
        AbsenceCertificate.objects.create(employee=cls.ana, reason='ENFERMEDAD', start_date=datetime.date(2025, 2, 3),
                                          end_date=datetime.date(2025, 2, 5), observations='Gripe')
        caso = EmployeeCase.objects.create(employee=cls.ana, number=1, title='Caso de prueba')
        CaseEntry.objects.create(case=caso, date=datetime.datetime(2025, 3, 1, 10, 0, tzinfo=datetime.timezone.utc),
                                 detail='Anotación del caso', user='rrhh')
        lote = ExpenseBatch.objects.create(number=9, date=datetime.date(2019, 5, 1), detail='Lote de prueba')
        ExpenseReport.objects.create(batch=lote, employee=cls.ana, amount=Decimal('1234.50'), detail='Viaje')
        EmployeeDocument.objects.create(employee=cls.ana, title='DNI frente', doc_type='DNI',
                                        document='legajos/101/documentos/1-dni.pdf')
        PaySlip.objects.create(employee=cls.ana, label='Sueldo 01/2024', period=datetime.date(2024, 1, 1),
                               file='legajos/101/recibos/2024/recibo.pdf')

    def descargar(self, user, **parametros):
        """Pide la exportación como `user`, con los mismos filtros que el listado (q, estado, orden...)."""
        return cliente(user).get(reverse('employee_export'), parametros)

    def libro(self, user, **parametros):
        """Descarga la exportación y la abre con openpyxl para poder revisar sus hojas."""
        respuesta = self.descargar(user, **parametros)
        self.assertEqual(respuesta.status_code, 200)
        return load_workbook(io.BytesIO(b''.join(respuesta.streaming_content)))

    @staticmethod
    def filas(hoja):
        """Todas las filas de una hoja como listas de valores (la primera es la de títulos)."""
        return [list(f) for f in hoja.iter_rows(values_only=True)]

    @classmethod
    def todo_el_texto(cls, libro):
        """Todo el contenido del libro en un solo texto: sirve para comprobar que cierto dato aparece o NO aparece en ningún lado."""
        return '\n'.join(str(v) for hoja in libro for f in hoja.iter_rows(values_only=True) for v in f if v is not None)

    # --- quién puede ---
    def test_hace_falta_sesion_y_permiso(self):
        sin_sesion = self.client.get(reverse('employee_export'))
        self.assertEqual(sin_sesion.status_code, 302)
        self.assertIn('/login', sin_sesion['Location'])
        self.assertEqual(self.descargar(self.lector).status_code, 403)
        permitido = self.descargar(self.exporta)
        self.assertEqual(permitido.status_code, 200)
        cerrar(permitido)

    def test_el_boton_solo_lo_ve_quien_puede_exportar(self):
        self.assertNotContains(cliente(self.lector).get(reverse('employee_list')), 'Exportar a Excel')
        r = cliente(self.exporta).get(reverse('employee_list'))
        self.assertContains(r, 'Exportar a Excel')
        self.assertContains(r, f'formaction="{reverse("employee_export")}"')

    def test_la_descarga_es_un_xlsx_que_no_se_guarda_en_cache(self):
        r = self.descargar(self.exporta)
        self.assertEqual(r['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertRegex(r['Content-Disposition'], r'^attachment; filename="legajos_\d{4}-\d{2}-\d{2}\.xlsx"$')
        self.assertIn('no-store', r['Cache-Control'])
        cerrar(r)

    # --- qué trae ---
    def test_hojas_y_cantidades(self):
        libro = self.libro(self.exporta)
        self.assertEqual(libro.sheetnames[0], 'Exportación')
        self.assertEqual(libro.sheetnames[1], 'Legajos')
        for nombre in ('Historial de ingresos', 'Grupo familiar', 'Ausencias', 'Novedades', 'Casos', 'Anotaciones de casos',
                       'Viáticos', 'Documentos'):
            self.assertIn(nombre, libro.sheetnames)
        legajos = self.filas(libro['Legajos'])
        self.assertEqual(legajos[0][:5], ['Nº de legajo', 'DNI', 'CUIL / NIF', 'Apellido', 'Nombre'])
        self.assertEqual([f[3] for f in legajos[1:]], ['Gómez', 'Muñoz', 'Pérez'])        # ordenados por apellido
        self.assertEqual(len(self.filas(libro['Novedades'])), 3)                           # título + 2
        self.assertEqual(len(self.filas(libro['Historial de ingresos'])), 2)
        resumen = self.todo_el_texto(libro)
        self.assertIn('Exportación de Recursos Humanos', resumen)
        self.assertIn('exporta', resumen)

    def test_los_detalles_se_enlazan_con_la_persona(self):
        libro = self.libro(self.exporta)
        novedades = self.filas(libro['Novedades'])
        self.assertEqual(novedades[0][:4], ['Nº de legajo', 'DNI', 'Apellido', 'Nombre'])
        ana = [f for f in novedades[1:] if f[2] == 'Pérez'][0]
        self.assertEqual(ana[0], '101')
        self.assertEqual(ana[1], '30110001')
        self.assertEqual(ana[4].date(), datetime.date(2025, 1, 10))
        self.assertEqual(ana[5], 'Vacaciones')
        self.assertEqual(novedades[0][6:8], ['Motivo', 'Detalle del motivo'])
        self.assertEqual(ana[8], '09:05')
        ingreso = self.filas(libro['Historial de ingresos'])[1]
        self.assertEqual((ingreso[2], ingreso[4]), ('Gómez', '55'))
        self.assertEqual(self.filas(libro['Anotaciones de casos'])[1][-1], 'Anotación del caso')
        self.assertEqual(self.filas(libro['Viáticos'])[1][-2], 1234.5)

    def test_fechas_de_excel_y_documentos_como_texto(self):
        legajos = self.libro(self.exporta)['Legajos']
        titulos = [c.value for c in legajos[1]]
        fila = [c for c in legajos[2]]                                                     # Gómez
        ingreso = fila[titulos.index('Fecha de ingreso')]
        self.assertEqual(ingreso.value.date(), datetime.date(2022, 3, 1))
        self.assertEqual(ingreso.number_format, 'DD/MM/YYYY')
        self.assertEqual(fila[titulos.index('DNI')].value, '30110002')
        self.assertEqual(fila[titulos.index('Activo (Sí / No)')].value, 'No')
        self.assertEqual(fila[titulos.index('Fecha de egreso')].value.date(), datetime.date(2024, 6, 30))

    def test_el_titulo_tiene_filtro_y_fila_fija(self):
        legajos = self.libro(self.exporta)['Legajos']
        self.assertEqual(legajos.freeze_panes, 'A2')
        self.assertTrue(legajos.auto_filter.ref.startswith('A1:'))
        self.assertTrue(legajos.auto_filter.ref.endswith('4'))                             # título + 3 legajos

    # --- datos reservados y recibos ---
    def test_sin_permiso_no_salen_datos_reservados_ni_recibos(self):
        # Con el permiso de exportar pero sin los de datos reservados ni recibos, esos datos no pueden estar en ninguna celda.
        libro = self.libro(self.exporta)
        texto = self.todo_el_texto(libro)
        for reservado in ('987654', 'Banco Ficticio', '0170099220000067890123', 'Observacion medica reservada', 'XYZ-PREPAGA'):
            self.assertNotIn(reservado, texto)
        titulos = [c.value for c in libro['Legajos'][1]]
        self.assertNotIn('Sueldo bruto', titulos)
        self.assertNotIn('CBU', titulos)
        self.assertNotIn('A cargo en la prepaga / obra social', [c.value for c in libro['Grupo familiar'][1]])
        self.assertNotIn('Recibos', libro.sheetnames)
        self.assertNotIn('Sueldo 01/2024', texto)
        self.assertIn('ART-123', texto)                                                    # lo no reservado del sistema anterior sí
        self.assertIn('No incluidos', texto)

    def test_con_permisos_salen_los_reservados_y_los_recibos(self):
        libro = self.libro(self.exporta_todo)
        legajos = libro['Legajos']
        titulos = [c.value for c in legajos[1]]
        ana = [c for c in legajos[4]]                                                      # Pérez
        self.assertEqual(ana[titulos.index('Sueldo bruto')].value, 987654.32)
        self.assertEqual(ana[titulos.index('Banco')].value, 'Banco Ficticio')
        self.assertEqual(ana[titulos.index('CBU')].value, '0170099220000067890123')
        self.assertIn('XYZ-PREPAGA', ana[titulos.index('Datos del sistema anterior (JSON)')].value)
        self.assertEqual(self.filas(libro['Grupo familiar'])[1][-1], 'Sí')
        self.assertEqual(self.filas(libro['Recibos'])[1][4], 'Sueldo 01/2024')
        self.assertEqual(self.filas(libro['Recibos'])[1][6], 'legajos/101/recibos/2024/recibo.pdf')

    def test_con_solo_recibos_no_salen_los_datos_reservados(self):
        extra = usuario('soloderecibos', 'export_data', 'view_payslips')
        libro = self.libro(extra)
        self.assertIn('Recibos', libro.sheetnames)
        self.assertNotIn('Banco Ficticio', self.todo_el_texto(libro))

    # --- filtros de la lista ---
    def test_exporta_lo_mismo_que_se_esta_buscando(self):
        # La exportación respeta el filtro de la pantalla: las hojas de detalle traen solo las filas de las personas filtradas.
        libro = self.libro(self.exporta, q='martin')                                       # sin tilde: encuentra a Martín
        self.assertEqual([f[3] for f in self.filas(libro['Legajos'])[1:]], ['Gómez'])
        self.assertEqual(len(self.filas(libro['Novedades'])), 2)                           # solo las de Martín
        self.assertEqual(len(self.filas(libro['Viáticos'])), 1)                            # título solo: Ana no está
        self.assertEqual(len(self.filas(libro['Historial de ingresos'])), 2)
        self.assertIn('búsqueda «martin»', self.todo_el_texto(libro))

    def test_filtro_por_estado_y_orden(self):
        libro = self.libro(self.exporta, estado='activos', orden='legajo')
        self.assertEqual([f[0] for f in self.filas(libro['Legajos'])[1:]], ['101', '103'])
        self.assertIn('solo activos', self.todo_el_texto(libro))
        libro = self.libro(self.exporta, estado='bajas')
        self.assertEqual([f[3] for f in self.filas(libro['Legajos'])[1:]], ['Gómez'])

    def test_sin_resultados_baja_un_libro_valido_solo_con_titulos(self):
        libro = self.libro(self.exporta, q='nadie con este nombre')
        self.assertEqual(len(self.filas(libro['Legajos'])), 1)
        self.assertEqual(len(self.filas(libro['Novedades'])), 1)

    # --- seguridad del archivo ---
    def test_un_texto_que_empieza_con_igual_no_se_vuelve_formula(self):
        # Un nombre como «=1+1» tiene que quedar como texto: si Excel lo tomara por fórmula, sería un vector de ataque.
        persona(7, '=1+1', 'Peligro', email='peligro@example.com')
        legajos = self.libro(self.exporta)['Legajos']
        celda = [f for f in legajos.iter_rows() if f[3].value == 'Peligro'][0][4]
        self.assertEqual(celda.value, '=1+1')
        self.assertEqual(celda.data_type, 's')                                             # texto, no fórmula

    def test_los_caracteres_de_control_no_rompen_el_archivo(self):
        persona(8, 'Ana\x07', 'Con\x0bControl', email='control@example.com')
        legajos = self.libro(self.exporta)['Legajos']
        self.assertIn('ConControl', [f[3].value for f in legajos.iter_rows()])

    def test_un_texto_larguisimo_se_recorta(self):
        persona(9, 'Larga', 'Nota', email='larga@example.com', emergency_contact='x' * 40000)
        libro = self.libro(self.exporta)['Legajos']
        titulos = [c.value for c in libro[1]]
        largo = [f for f in libro.iter_rows() if f[3].value == 'Nota'][0][titulos.index('Contacto de emergencia')].value
        self.assertLessEqual(len(largo), 32767)


class TextoConNul(TestCase):
    """PostgreSQL rechaza el carácter NUL en un texto (SQLite no): un ?q=%00 no puede dar error 500 en ningún buscador."""

    def test_las_palabras_descartan_el_nul(self):
        self.assertEqual(palabras_de_busqueda('ana\x00 pé\x00rez'), ['ana', 'perez'])
        self.assertEqual(palabras_de_busqueda('\x00'), [])

    def test_ningun_buscador_falla_con_nul(self):
        c = cliente(usuario('lector_nul'))
        for nombre in ('employee_list', 'absence_list', 'attendance_list', 'expense_list'):
            for parametros in ({'q': '\x00'}, {'q': 'a\x00b', 'tipo': '\x00', 'motivo': '\x00', 'estado': '\x00', 'ver': '\x00'}):
                with self.subTest(nombre=nombre, parametros=parametros):
                    self.assertEqual(c.get(reverse(nombre), parametros).status_code, 200)

    def test_un_nul_no_cambia_el_resultado(self):
        persona(1, 'Martín', 'Gómez')
        c = cliente(usuario('lector_nul2'))
        r = c.get(reverse('employee_list'), {'q': 'gom\x00ez'})
        self.assertEqual(nombres(r), ['Gómez, Martín'])
