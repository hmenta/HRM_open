"""Pruebas de Puestos: cálculos de valuación, lectura de Excel (dos diseños), importación (idempotente, simulación, ranking), admin
y permisos de los perfiles.

Todos los Excel son SINTÉTICOS (puestos/tests_excel.py): nombres y números inventados. El repo es público: nada real va acá.
"""
import io
import json
import os
import tempfile
import zipfile
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

from django.contrib import admin
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from compensaciones.models import CambioCompensacion, GradoSalarial, ParametrosCompensacion
from core import perfiles
from employees.models import Employee

from . import importar_excel as xl
from . import tests_excel as te
from .models import (Competencia, EvaluacionCompetencia, Factor, FactorNivel, Puesto, PuestoAsignado, PuestoCompetencia,
                     PuestoFactor)
from .valuacion import (Valuacion, grado_para_puntos, puntos_blandas, puntos_de_nivel, puntos_por_nivel, puntos_y_grado, valuar,
                        valuar_puesto)

D = Decimal


# ------------------------------------------------------------------------------------------------
# Cálculos puros
# ------------------------------------------------------------------------------------------------
class CalculosValuacionTests(SimpleTestCase):
    def test_puntos_de_nivel_con_nivel_1_que_puntua_y_que_no(self):
        # J = 500 * 0,10 = 50; cinco niveles: nivel L = 50 / 5 * L
        self.assertEqual(puntos_de_nivel(500, D('0.10'), 5, 1, True), D('10.000'))
        self.assertEqual(puntos_de_nivel(500, D('0.10'), 5, 1, False), D('0'))
        self.assertEqual(puntos_de_nivel(500, D('0.10'), 5, 2, False), D('20.000'))
        self.assertEqual(puntos_de_nivel(500, D('0.10'), 5, 5, False), D('50.000'))

    def test_niveles_a_cargo_divide_por_seis(self):
        pts = puntos_por_nivel(500, D('0.10'), 6, False)
        self.assertEqual(pts[1], 0)
        self.assertEqual(pts[2], D('16.667'))
        self.assertEqual(pts[6], D('50.000'))
        self.assertEqual(len(pts), 6)

    def test_blandas_promedia_los_puntos_de_nivel_de_sus_competencias(self):
        # Criterio de RRHH: el factor pesa su ponderación; cada competencia vale los puntos de su nivel y se promedian.
        tabla = {1: D('0'), 2: D('32'), 3: D('48'), 4: D('64'), 5: D('80')}
        self.assertEqual(puntos_blandas(tabla, [5, 5, 5, 5, 5]), D('80.000'))           # todas al máximo: el peso completo
        self.assertEqual(puntos_blandas(tabla, [5, 4, 4, 3, 3]), D('60.800'))
        self.assertEqual(puntos_blandas(tabla, [1, 1, 1, 1, 1]), D('0.000'))
        self.assertEqual(puntos_blandas(tabla, [4, 4]), D('64.000'))                    # con menos de 5, el promedio de las que hay
        self.assertEqual(puntos_blandas(tabla, [5, 5, 5, 5, 5, 1]), D('80.000'))        # se toman hasta 5
        self.assertEqual(puntos_blandas(tabla, [0, None]), D('0'))
        self.assertEqual(puntos_blandas(tabla, []), D('0'))

    def test_valuar_suma_y_marca_incompleta(self):
        v = valuar({'a': D('10'), 'b': D('20.5')}, ['a', 'b'], D('5'))
        self.assertEqual(v.puntos, D('35.500'))
        self.assertFalse(v.incompleta)
        self.assertEqual(v.puntos_validos, D('35.500'))
        v2 = valuar({'a': D('10'), 'b': None}, ['a', 'b', 'c'], D('5'))
        self.assertTrue(v2.incompleta)
        self.assertEqual(v2.faltantes, ['b', 'c'])
        self.assertEqual(v2.puntos, D('15.000'))          # suma parcial
        self.assertIsNone(v2.puntos_validos)
        self.assertIsInstance(v2, Valuacion)

    def test_grado_por_puntos_en_los_bordes(self):
        g = [SimpleNamespace(numero=1, puntos_min=D('0')), SimpleNamespace(numero=2, puntos_min=D('200')),
             SimpleNamespace(numero=3, puntos_min=D('350'))]
        self.assertEqual(grado_para_puntos(0, g).numero, 1)
        self.assertEqual(grado_para_puntos(199.9, g).numero, 1)
        self.assertEqual(grado_para_puntos(200, g).numero, 2)
        self.assertEqual(grado_para_puntos(349, g).numero, 2)
        self.assertEqual(grado_para_puntos(350, g).numero, 3)
        self.assertEqual(grado_para_puntos(9999, g).numero, 3)
        self.assertIsNone(grado_para_puntos(None, g))
        self.assertIsNone(grado_para_puntos(100, []))
        self.assertIsNone(grado_para_puntos(-1, g))        # por debajo del primer grado: sin grado


# ------------------------------------------------------------------------------------------------
# Lectura de Excel
# ------------------------------------------------------------------------------------------------
class LecturaTextoTests(SimpleTestCase):
    def test_normalizar(self):
        self.assertEqual(xl.normalizar('  Honestidad '), xl.normalizar('honestidad'))
        self.assertEqual(xl.normalizar('Operario de Ensayo (Zona Norte)'), 'operario de ensayo zona norte')
        self.assertEqual(xl.normalizar('A   B'), 'a b')
        self.assertEqual(xl.normalizar(None), '')

    def test_titulo(self):
        self.assertEqual(xl.titulo('JEFE DE ÁREA DE TALLER'), 'Jefe de Área de Taller')
        self.assertEqual(xl.titulo('COORDINADOR DE PRUEBAS ERP'), 'Coordinador de Pruebas ERP')
        self.assertEqual(xl.titulo('ASISTENTE DE PRUEBA Y DE RRHH'), 'Asistente de Prueba y de RRHH')
        self.assertEqual(xl.titulo('COORDINADOR DE ENSAYOS (ACME)'), 'Coordinador de Ensayos (Acme)')
        self.assertEqual(xl.titulo('Ya viene Bien'), 'Ya viene Bien')            # con minúsculas se respeta
        self.assertEqual(xl.titulo('RR.HH.'), 'RRHH')


class LecturaExcelTests(SimpleTestCase):
    def leer(self, **kw):
        return xl.leer_descripcion(te.guardar(te.libro_descripcion(**kw)), 'prueba.xlsx')

    def test_diseno_normal(self):
        puesto, adv = self.leer(puntos_cache=123)
        self.assertEqual(adv, [])
        self.assertEqual(puesto.nombre, 'Puesto de Prueba Uno')
        self.assertEqual((puesto.area, puesto.departamento), ('Área de Prueba', 'Depto de Prueba'))
        self.assertEqual(puesto.categoria_convenio, 'FUERA DE CONVENIO')
        self.assertEqual(str(puesto.fecha_relevamiento), '2026-03-04')
        self.assertEqual((puesto.resumen, puesto.objetivo), ('Resumen de prueba.', 'Objetivo de prueba.'))
        # Se sacan los prefijos «1. » y «2- » y no se lee lo que está después de «Supervisor directo».
        self.assertEqual(puesto.funciones, ['Primera función de prueba.', 'Segunda función de prueba.', 'Tercera función sin número.'])
        v = puesto.valuacion
        self.assertEqual(v.diseno, 'normal')
        self.assertEqual(v.puntos_excel, D('123'))
        self.assertEqual(sorted(f.codigo for f in v.factores), sorted(te.ORDEN))
        marcas = {f.codigo: f.marcas for f in v.factores if f.codigo != 'blandas'}
        self.assertEqual(marcas, {k: [n] for k, n in te.MARCAS.items()})
        self.assertEqual([len(f.niveles) for f in v.factores if f.codigo == 'niveles_cargo'], [6])
        self.assertEqual(v.supervisor_inmediato, 'Jefe de Prueba')
        self.assertEqual(v.asistente, 'Asistente de Prueba')
        self.assertEqual(v.subordinados, 'Equipo de Prueba')           # la celda con fórmula «=+E3» se ignora

    def test_niveles_ejemplos_y_especificacion(self):
        puesto, _ = self.leer()
        f = {f.codigo: f for f in puesto.valuacion.factores}
        self.assertEqual(f['educacion'].niveles[0].descripcion, 'Texto del nivel 1 de educacion.')
        self.assertEqual(f['educacion'].niveles[1].ejemplo, 'Ej.: ejemplo del nivel 2 de educacion')
        self.assertEqual(f['educacion'].especificacion, 'Detalle de educacion')          # sin el rótulo «Especialidad :»
        self.assertEqual(f['tecnologias'].especificacion, '')
        self.assertEqual(f['directa'].grupo, 'Liderazgo de personal')
        self.assertEqual(f['educacion'].grupo, '')

    def test_competencias(self):
        puesto, _ = self.leer()
        v = puesto.valuacion
        self.assertEqual(v.blandas, [('Alfa Uno', 4), ('Beta Dos', 3), ('Gamma Tres', 2), ('Delta Cuatro', 5), ('Épsilon Cinco', 1)])
        self.assertEqual([n for n, _ in v.calidad], te.CALIDAD)
        self.assertEqual([l for _, l in v.calidad], [2, 3, 4, 2, 3])

    def test_diseno_corrido_da_lo_mismo(self):
        normal, _ = self.leer(puntos_cache=77)
        corrido, adv = self.leer(corrido=True, puntos_cache=77)
        self.assertEqual(adv, [])
        self.assertEqual(corrido.valuacion.diseno, 'corrido')
        self.assertEqual(corrido.valuacion.puntos_excel, D('77'))
        sig = lambda p: [(f.codigo, f.marcas, [n.descripcion for n in f.niveles], f.especificacion) for f in p.valuacion.factores]
        self.assertEqual(sig(normal), sig(corrido))
        self.assertEqual(normal.valuacion.blandas, corrido.valuacion.blandas)
        self.assertEqual(normal.valuacion.calidad, corrido.valuacion.calidad)
        self.assertEqual(normal.valuacion.supervisor_inmediato, corrido.valuacion.supervisor_inmediato)

    def test_marca_faltante_y_multiple_dan_advertencia(self):
        marcas = dict(te.MARCAS, idioma=None, impacto=[2, 3])
        puesto, adv = self.leer(marcas=marcas)
        f = {f.codigo: f for f in puesto.valuacion.factores}
        self.assertEqual(f['idioma'].marcas, [])
        self.assertEqual(f['impacto'].marcas, [2, 3])
        self.assertEqual(len(adv), 2)
        self.assertTrue(any('ningún nivel marcado' in a for a in adv))
        self.assertTrue(any('más de un nivel marcado' in a for a in adv))

    def test_funciones_escritas_en_la_columna_a(self):
        puesto, _ = self.leer(funciones_en_a=True)
        self.assertEqual(len(puesto.funciones), 3)

    def test_errores_de_archivo(self):
        with self.assertRaises(xl.ImportacionError):
            xl.leer_descripcion(io.BytesIO(b'esto no es un excel'))
        with self.assertRaises(xl.ImportacionError):
            xl.abrir('algo.csv')
        libro = te.libro_descripcion()
        del libro['Valuación']
        with self.assertRaises(xl.ImportacionError):
            xl.leer_descripcion(te.guardar(libro))

    def test_celda_lejana_no_hace_recorrer_un_millon_de_filas(self):
        # Antes: una celda en la fila 1.048.000 de «Valuación» (pesa 5 KB) hacía leer millones de celdas (~20 s y ~700 MB).
        libro = te.libro_descripcion()
        libro['Valuación']['B1048000'] = 1
        archivo = te.guardar(libro)
        with mock.patch.object(xl, '_v', wraps=xl._v) as lecturas:
            puesto, _ = xl.leer_descripcion(archivo, 'lejana.xlsx')
        self.assertLess(lecturas.call_count, 20000)
        self.assertEqual({f.codigo: f.marcas for f in puesto.valuacion.factores if f.codigo != 'blandas'},
                         {k: [n] for k, n in te.MARCAS.items()})

    def test_zip_bomb_se_rechaza_sin_descomprimir(self):
        # Un .xlsx es un zip: 5 MB comprimidos pueden ser gigas al abrirlo. Se mira el tamaño declarado antes de abrir.
        archivo = io.BytesIO()
        with zipfile.ZipFile(archivo, 'w', zipfile.ZIP_DEFLATED) as z:
            z.writestr('xl/worksheets/sheet1.xml', b'0' * (xl.MAX_DESCOMPRIMIDO + 1))
        self.assertLess(len(archivo.getvalue()), 5 * 1024 * 1024)
        archivo.seek(0)
        with self.assertRaisesMessage(xl.ImportacionError, 'demasiado grande'):
            xl.leer_descripcion(archivo, 'bomba.xlsx')

    def test_factores_del_modelo(self):
        factores, adv = xl.leer_factores_modelo(te.guardar(te.libro_modelo()))
        self.assertEqual(adv, [])
        self.assertEqual(len(factores), 13)

    def test_ponderaciones_con_y_sin_valores_calculados(self):
        wb = te.libro_matriz()
        total, pond, adv = xl.leer_ponderaciones(te.guardar(wb))
        self.assertEqual(total, D(te.PUNTOS_TOTALES))
        self.assertEqual([p.codigo for p in pond], te.ORDEN)
        self.assertEqual(adv, [])
        # Si el Excel no trae calculados los puntos de un factor, se calculan con la fórmula.
        wb2 = te.libro_matriz()
        for fila in wb2['Factores y Puntos'].iter_rows(min_row=8, max_row=22):
            if fila[1].value == 'Factor niveles_cargo':
                for c in fila[3:9]:
                    c.value = None
        _, pond2, adv2 = xl.leer_ponderaciones(te.guardar(wb2))
        nc = [p for p in pond2 if p.codigo == 'niveles_cargo'][0]
        self.assertEqual(nc.puntos[6], D('50'))
        self.assertEqual(nc.puntos[1], D('0'))
        self.assertEqual(len(adv2), 1)

    def test_ponderaciones_del_modelo_salen_de_la_tabla_de_valores_fijos(self):
        # El modelo real tiene DOS tablas en «Factores y Puntos»: una de trabajo arriba y, más abajo (filas 33-46), la de valores
        # fijos que usan las fórmulas de la hoja «Valuación». Hay que leer la de abajo.
        wb = te.libro_modelo()
        ws = wb['Factores y Puntos']
        te.escribir_factores_y_puntos(ws, primera=10)                    # la tabla de arriba, con otros números
        for fila in ws.iter_rows(min_row=10, max_row=24):
            for c in fila[2:10]:
                if isinstance(c.value, (int, float)):
                    c.value = c.value * 3
        total, pond, adv = xl.leer_ponderaciones(te.guardar(wb))
        self.assertEqual(total, D(te.PUNTOS_TOTALES))
        self.assertEqual({p.codigo: p.ponderacion for p in pond}, {c: D(str(v)) for c, v in te.PONDERACIONES.items()})
        edu = [p for p in pond if p.codigo == 'educacion'][0]
        self.assertEqual(edu.puntos[1], D(str(round(te.puntos_nivel('educacion', 1, 5), 6))))

    def test_diccionario_ignora_espacios_y_repetidos(self):
        wb = te.libro_matriz()
        te.escribir_diccionario(wb['Diccionario Competencias'], repetido=True)
        comps, adv = xl.leer_diccionario(te.guardar(wb))
        self.assertEqual([c.nombre for c in comps], [n for n, _ in te.COMPETENCIAS])
        self.assertEqual([c.grupo for c in comps], ['todos', 'todos', 'liderazgo', 'liderazgo', 'liderazgo'])
        self.assertEqual(len(adv), 1)

    def test_grados_y_parametros(self):
        params, grados, adv = xl.leer_grados(te.guardar(te.libro_matriz()))
        self.assertEqual((params.amplitud, params.progresion, str(params.vigencia)), (D('0.25'), D('0.2'), '2026-05-01'))
        self.assertEqual([g.numero for g in grados], [1, 2, 3])
        self.assertEqual(grados[2].maximo, D('1728'))
        self.assertEqual((grados[1].puntos_min, grados[1].puntos_max), (D('200'), D('349')))
        self.assertEqual(adv, [])

    def test_grados_completa_valores_faltantes(self):
        wb = te.libro_matriz()
        gs = wb['Grados Salariales']
        for col in (11, 12, 13, 14):          # sin mínimo ni percentiles del grado 2
            gs.cell(row=11, column=col).value = None
        _, grados, adv = xl.leer_grados(te.guardar(wb))
        g2 = grados[1]
        self.assertEqual(g2.minimo, D('1152'))                      # 1440 / 1,25
        self.assertEqual(g2.p50, D('1296'))
        self.assertEqual(len(adv), 4)

    def test_ranking(self):
        filas, _ = xl.leer_ranking(te.guardar(te.libro_matriz()))
        self.assertEqual(len(filas), 5)
        self.assertEqual(filas[0].puntos, D('111'))
        self.assertIsNone(filas[3].puntos)

    def test_listar_descripciones_ignora_modelo_y_temporales(self):
        with tempfile.TemporaryDirectory() as carpeta:
            for nombre in ('2026 Modelo de descripción.xlsx', '~$lock.xlsx', 'Puesto A.xlsx', 'notas.txt', 'Puesto B.xlsx'):
                open(os.path.join(carpeta, nombre), 'wb').close()
            self.assertEqual([os.path.basename(r) for r in xl.listar_descripciones([carpeta])], ['Puesto A.xlsx', 'Puesto B.xlsx'])


# ------------------------------------------------------------------------------------------------
# Importación (base de datos)
# ------------------------------------------------------------------------------------------------
class ImportacionBase(TestCase):
    """Arma una carpeta temporal con los Excel sintéticos y corre el comando."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.carpeta = cls.tmp.name
        cls.modelo = os.path.join(cls.carpeta, 'modelo.xlsx')
        cls.matriz = os.path.join(cls.carpeta, 'matriz.xlsx')
        cls.desc = os.path.join(cls.carpeta, 'descripciones')
        os.mkdir(cls.desc)
        te.libro_modelo().save(cls.modelo)
        te.libro_matriz().save(cls.matriz)
        # «Uno»: valuación completa, diseño normal, con el total que calculó el Excel (se verifica abajo).
        te.libro_descripcion(puntos_cache=float(cls.esperado_uno())).save(os.path.join(cls.desc, 'Uno.xlsx'))
        # «Dos»: diseño corrido, con el idioma sin marcar (valuación incompleta).
        te.libro_descripcion(nombre='PUESTO DE PRUEBA DOS', corrido=True, marcas=dict(te.MARCAS, idioma=None)).save(
            os.path.join(cls.desc, 'Dos.xlsx'))
        te.libro_descripcion(nombre='MODELO').save(os.path.join(cls.desc, '2026 Modelo de prueba.xlsx'))     # se ignora
        cls.alias = os.path.join(cls.carpeta, 'alias.json')
        with open(cls.alias, 'w', encoding='utf-8') as f:
            json.dump({'Puesto con otro nombre': 'puesto de prueba dos'}, f)

    @staticmethod
    def esperado_uno():
        """Puntos que tendría el puesto «Uno» según la matriz sintética: niveles marcados + promedio de los puntos de nivel de sus blandas."""
        suma = sum(te.puntos_nivel(c, n, 6 if c == 'niveles_cargo' else 5) for c, n in te.MARCAS.items())
        return round(suma + te.puntos_blandas_uno(), 3)

    def importar(self, *extra, matriz=True, salida=None):
        args = ['--modelo', self.modelo, '--descripciones', self.desc]
        if matriz:
            args += ['--matriz', self.matriz, '--alias', self.alias]
        out = salida or io.StringIO()
        call_command('importar_puestos', *args, *extra, stdout=out)
        return out.getvalue()


class ImportacionTests(ImportacionBase):
    def test_importa_todo(self):
        texto = self.importar()
        self.assertIn('Importación terminada', texto)
        self.assertEqual(Factor.objects.count(), 13)
        self.assertEqual(FactorNivel.objects.count(), 11 * 5 + 6 + 5)     # 11 de 5 niveles + niveles a cargo (6) + blandas (5)
        self.assertEqual(Competencia.objects.filter(grupo='calidad').count(), 5)
        self.assertEqual(Competencia.objects.exclude(grupo='calidad').count(), 5)
        self.assertEqual(GradoSalarial.objects.count(), 3)
        self.assertEqual(Puesto.objects.filter(estado='vigente').count(), 2)        # el «Modelo» no es un puesto
        # Ranking: 5 filas -> «Uno» ya existe, «Con otro nombre» va por alias a «Dos», 2 pendientes (la repetida cuenta una vez)
        self.assertEqual(sorted(Puesto.objects.filter(estado='pendiente').values_list('nombre', flat=True)),
                         ['Puesto Pendiente Alfa', 'Puesto Pendiente Beta'])
        alfa = Puesto.objects.get(nombre='Puesto Pendiente Alfa')
        self.assertEqual(alfa.puntos_referencia, D('333'))
        self.assertIsNone(Puesto.objects.get(nombre='Puesto Pendiente Beta').puntos_referencia)
        self.assertEqual(alfa.departamento, 'Otro Depto')

    def test_parametros_ponderaciones_y_bitacora(self):
        self.importar()
        p = ParametrosCompensacion.actual()
        self.assertEqual((p.amplitud, p.progresion, p.puntos_totales), (D('0.25'), D('0.2'), D(te.PUNTOS_TOTALES)))
        edu = Factor.objects.get(codigo='educacion')
        self.assertTrue(edu.nivel_1_puntua)
        self.assertFalse(Factor.objects.get(codigo='idioma').nivel_1_puntua)
        self.assertTrue(Factor.objects.get(codigo='blandas').es_competencias)
        self.assertEqual(edu.niveles.get(numero=1).puntos, D('10.000'))
        self.assertEqual(Factor.objects.get(codigo='niveles_cargo').cantidad_niveles, 6)
        self.assertEqual(edu.niveles.get(numero=2).ejemplo, 'Ej.: ejemplo del nivel 2 de educacion')
        self.assertEqual(CambioCompensacion.objects.count(), 2)          # factores + grados, una fila cada uno

    def test_los_puntos_calculados_coinciden_con_los_del_excel(self):
        self.importar()
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        val = valuar_puesto(uno)
        self.assertFalse(val.incompleta)
        self.assertAlmostEqual(float(val.puntos), self.esperado_uno(), places=2)
        leido, _ = xl.leer_descripcion(os.path.join(self.desc, 'Uno.xlsx'))
        self.assertAlmostEqual(float(val.puntos), float(leido.valuacion.puntos_excel), places=2)
        # Datos del puesto, funciones, competencias y organigrama.
        self.assertEqual(uno.funciones.count(), 3)
        self.assertEqual(uno.competencias.filter(competencia__grupo='calidad').count(), 5)
        self.assertEqual(uno.competencias.filter(competencia__grupo__in=('todos', 'liderazgo')).count(), 5)
        self.assertEqual((uno.supervisor_inmediato, uno.asistente), ('Jefe de Prueba', 'Asistente de Prueba'))
        self.assertEqual(uno.archivo_origen, 'Uno.xlsx')
        self.assertEqual(uno.factores.get(factor__codigo='educacion').especificacion, 'Detalle de educacion')

    def test_valuacion_incompleta_no_recibe_grado(self):
        self.importar()
        dos = Puesto.objects.get(nombre='Puesto de Prueba Dos')
        info = puntos_y_grado(dos)
        self.assertTrue(info['incompleta'])
        self.assertIsNone(info['puntos'])
        self.assertIsNone(info['grado'])
        self.assertEqual(info['valuacion'].faltantes, ['idioma'])
        self.assertIsNone(dos.factores.get(factor__codigo='idioma').nivel)
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        info = puntos_y_grado(uno)
        self.assertFalse(info['incompleta'])
        self.assertIsNotNone(info['puntos'])
        self.assertIn(info['grado'].numero, (1, 2, 3))

    def test_puntos_de_referencia_en_pendientes(self):
        self.importar()
        info = puntos_y_grado(Puesto.objects.get(nombre='Puesto Pendiente Alfa'))
        self.assertTrue(info['es_referencia'])
        self.assertEqual(info['puntos'], D('333'))
        self.assertEqual(info['grado'].numero, 2)

    def test_idempotente(self):
        self.importar()
        antes = (Puesto.objects.count(), FactorNivel.objects.count(), Competencia.objects.count(), GradoSalarial.objects.count(),
                 PuestoFactor.objects.count(), PuestoCompetencia.objects.count(), CambioCompensacion.objects.count(),
                 list(Puesto.objects.order_by('id').values_list('nombre', 'estado', 'puntos_referencia', 'actualizado')))
        texto = self.importar()
        despues = (Puesto.objects.count(), FactorNivel.objects.count(), Competencia.objects.count(), GradoSalarial.objects.count(),
                   PuestoFactor.objects.count(), PuestoCompetencia.objects.count(), CambioCompensacion.objects.count(),
                   list(Puesto.objects.order_by('id').values_list('nombre', 'estado', 'puntos_referencia', 'actualizado')))
        self.assertEqual(antes, despues)
        self.assertIn('puestos sin cambios: 2', texto)

    def test_reimportar_actualiza_sin_duplicar(self):
        self.importar()
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        pk = uno.pk
        te.libro_descripcion(marcas=dict(te.MARCAS, educacion=4), competencias=[('Alfa Uno', 2)]).save(os.path.join(self.desc, 'Uno.xlsx'))
        try:
            self.importar()
        finally:
            te.libro_descripcion(puntos_cache=float(self.esperado_uno())).save(os.path.join(self.desc, 'Uno.xlsx'))
        self.assertEqual(Puesto.objects.filter(nombre='Puesto de Prueba Uno').count(), 1)
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        self.assertEqual(uno.pk, pk)
        self.assertEqual(uno.factores.get(factor__codigo='educacion').nivel.numero, 4)
        self.assertEqual(uno.competencias.filter(competencia__grupo__in=('todos', 'liderazgo')).count(), 1)

    def test_reimportar_conserva_asignaciones_y_evaluaciones(self):
        # Reimportar reemplaza funciones, factores y competencias del puesto, pero las evaluaciones cuelgan del factor / competencia
        # (no de PuestoFactor / PuestoCompetencia), así que el legajo las sigue viendo.
        self.importar()
        uno = Puesto.objects.get(nombre='Puesto de Prueba Uno')
        emp = Employee.objects.create(first_name='Ana', last_name='Inventada')
        PuestoAsignado.objects.create(employee=emp, puesto=uno)
        pf = uno.factores.select_related('factor').first()
        pc = uno.competencias.select_related('competencia').first()
        EvaluacionCompetencia.objects.create(employee=emp, puesto=uno, factor=pf.factor, estado='cumple')
        EvaluacionCompetencia.objects.create(employee=emp, puesto=uno, competencia=pc.competencia, estado='no_cumple')
        self.importar()
        self.assertEqual(PuestoAsignado.objects.get(employee=emp).puesto, uno)
        self.assertEqual(EvaluacionCompetencia.objects.filter(employee=emp, puesto=uno).count(), 2)
        from .views_legajo import _filas
        estados = {f['clave']: f['estado'] for f in _filas(emp, uno)}
        self.assertEqual(estados[f'f{pf.factor_id}'], 'cumple')
        self.assertEqual(estados[f'c{pc.competencia_id}'], 'no_cumple')

    def test_no_duplica_competencias_por_espacios_o_mayusculas(self):
        self.importar()
        self.assertEqual(Competencia.objects.filter(nombre__icontains='alfa').count(), 1)
        self.assertEqual(Competencia.objects.get(nombre__icontains='alfa').nombre, 'Alfa Uno')

    def test_simulacion_no_guarda_nada(self):
        texto = self.importar('--dry-run')
        self.assertIn('SIMULACIÓN', texto)
        self.assertIn('puestos creados: 2', texto)
        for modelo in (Puesto, Factor, FactorNivel, Competencia, GradoSalarial, CambioCompensacion):
            self.assertEqual(modelo.objects.count(), 0, modelo.__name__)
        self.assertFalse(ParametrosCompensacion.objects.exists())

    def test_sin_matriz_usa_la_hoja_del_modelo_y_no_crea_ranking(self):
        self.importar(matriz=False)
        self.assertEqual(Factor.objects.count(), 13)
        self.assertEqual(GradoSalarial.objects.count(), 0)
        self.assertEqual(Puesto.objects.filter(estado='pendiente').count(), 0)
        self.assertEqual(ParametrosCompensacion.actual().puntos_totales, D(te.PUNTOS_TOTALES))

    def test_un_archivo_roto_no_frena_a_los_demas(self):
        roto = os.path.join(self.desc, 'Roto.xlsx')
        with open(roto, 'wb') as f:
            f.write(b'no es un excel')
        try:
            texto = self.importar()
        finally:
            os.remove(roto)
        self.assertIn('archivos con error: 1', texto)
        self.assertEqual(Puesto.objects.filter(estado='vigente').count(), 2)

    def test_archivos_inexistentes_dan_error_claro(self):
        with self.assertRaises(CommandError):
            call_command('importar_puestos', '--modelo', os.path.join(self.carpeta, 'no-existe.xlsx'), stdout=io.StringIO())

    def test_textos_mas_largos_que_la_columna_se_recortan_con_aviso(self):
        # SQLite guarda cualquier largo, pero PostgreSQL rechaza el INSERT (error 500 al confirmar la importación): se recorta antes.
        largo = 'PUESTO LARGUISIMO ' + 'X' * 300
        wb = te.libro_descripcion(nombre=largo, area='A' * 150, depto='D' * 150)
        wb['Descripción del Puesto']['F11'] = 'C' * 150
        wb.save(os.path.join(self.desc, 'Largo.xlsx'))
        try:
            texto = self.importar()
            self.importar()                                              # volver a importar no lo duplica
        finally:
            os.remove(os.path.join(self.desc, 'Largo.xlsx'))
        p = Puesto.objects.get(nombre__startswith='Puesto Larguisimo')
        self.assertEqual(Puesto.objects.filter(nombre__startswith='Puesto Larguisimo').count(), 1)
        for campo in ('nombre', 'area', 'departamento', 'categoria_convenio'):
            self.assertLessEqual(len(getattr(p, campo)), Puesto._meta.get_field(campo).max_length, campo)
        self.assertIn('se recortó', texto)

    def test_competencia_que_no_esta_en_el_diccionario_se_crea_con_aviso(self):
        te.libro_descripcion(nombre='PUESTO DE PRUEBA TRES', competencias=[('Zeta Seis', 3)]).save(os.path.join(self.desc, 'Tres.xlsx'))
        try:
            texto = self.importar()
        finally:
            os.remove(os.path.join(self.desc, 'Tres.xlsx'))
        self.assertIn('Zeta Seis', texto)
        self.assertEqual(Competencia.objects.get(nombre='Zeta Seis').definicion, '')


class RestriccionesDeModeloTests(TestCase):
    def setUp(self):
        self.puesto = Puesto.objects.create(nombre='P')
        self.factor = Factor.objects.create(codigo='f', nombre='F')
        self.comp = Competencia.objects.create(nombre='C')
        self.emp = Employee.objects.create(first_name='Ana', last_name='Prueba')

    def test_evaluacion_exige_factor_o_competencia_pero_no_ambos(self):
        for kw in ({}, {'factor': self.factor, 'competencia': self.comp}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, **kw)
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, factor=self.factor, estado='cumple')
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, competencia=self.comp)

    def test_evaluacion_unica_por_empleado_puesto_y_factor(self):
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, factor=self.factor)
        with self.assertRaises(IntegrityError), transaction.atomic():
            EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, factor=self.factor)

    def test_un_puesto_por_legajo_y_borrado_en_cascada(self):
        PuestoAsignado.objects.create(employee=self.emp, puesto=self.puesto)
        otro = Puesto.objects.create(nombre='Q')
        with self.assertRaises(IntegrityError), transaction.atomic():
            PuestoAsignado.objects.create(employee=self.emp, puesto=otro)
        EvaluacionCompetencia.objects.create(employee=self.emp, puesto=self.puesto, factor=self.factor)
        self.puesto.delete()
        self.assertFalse(PuestoAsignado.objects.exists())
        self.assertFalse(EvaluacionCompetencia.objects.exists())

    def test_str_del_nivel_no_muestra_puntos(self):
        n = FactorNivel.objects.create(factor=self.factor, numero=2, puntos=D('77.123'))
        self.assertNotIn('77', str(n))


# ------------------------------------------------------------------------------------------------
# Admin: nada confidencial
# ------------------------------------------------------------------------------------------------
class AdminTests(ImportacionBase):
    def test_factores_y_compensaciones_no_estan_en_el_admin(self):
        from compensaciones import models as cm
        for modelo in (Factor, FactorNivel, cm.ParametrosCompensacion, cm.GradoSalarial, cm.CambioCompensacion):
            self.assertFalse(admin.site.is_registered(modelo), modelo.__name__)
        for modelo in (Puesto, Competencia, PuestoAsignado, EvaluacionCompetencia):
            self.assertTrue(admin.site.is_registered(modelo), modelo.__name__)

    def test_el_puesto_en_el_admin_no_muestra_puntos(self):
        self.importar()
        root = User.objects.create_superuser('root', 'r@example.com', 'x' * 12)
        self.client.force_login(root)
        alfa = Puesto.objects.get(nombre='Puesto Pendiente Alfa')
        r = self.client.get(reverse('admin:puestos_puesto_change', args=[alfa.pk]))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('puntos_referencia', r.content.decode())
        self.assertNotIn('333', r.content.decode())
        r = self.client.get(reverse('admin:puestos_puesto_changelist'))
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('333', r.content.decode())


# ------------------------------------------------------------------------------------------------
# Perfiles
# ------------------------------------------------------------------------------------------------
class PerfilesPuestosTests(TestCase):
    def claves(self, nombre):
        g = Group.objects.get(name=nombre)
        return {f'{p.content_type.app_label}.{p.codename}' for p in g.permissions.select_related('content_type')}

    def test_administracion_tiene_puestos_pero_no_compensaciones(self):
        c = self.claves(perfiles.PERFIL_ADMINISTRACION)
        for esperado in ('puestos.add_puesto', 'puestos.change_puesto', 'puestos.delete_puesto', 'puestos.change_competencia'):
            self.assertIn(esperado, c)
        self.assertFalse([k for k in c if k.startswith('compensaciones.')])

    def test_operacion_y_consulta_solo_ven_puestos(self):
        for nombre in (perfiles.PERFIL_OPERACION, perfiles.PERFIL_CONSULTA):
            c = self.claves(nombre)
            self.assertIn('puestos.view_puesto', c)
            self.assertIn('puestos.view_competencia', c)
            self.assertFalse([k for k in c if k.startswith('puestos.') and not k.split('.')[1].startswith('view_')], nombre)
            self.assertFalse([k for k in c if k.startswith('compensaciones.')], nombre)

    def test_perfil_compensaciones_solo_tiene_lo_suyo(self):
        c = self.claves(perfiles.PERFIL_COMPENSACIONES)
        self.assertEqual(c, {'compensaciones.ver_compensaciones', 'compensaciones.editar_compensaciones'})

    def test_ningun_otro_perfil_tiene_permisos_de_compensaciones(self):
        for nombre in perfiles.NOMBRES_PERFILES:
            if nombre != perfiles.PERFIL_COMPENSACIONES:
                self.assertFalse([k for k in self.claves(nombre) if k.startswith('compensaciones.')], nombre)

    def test_modelos_confidenciales_sin_permisos_de_modelo(self):
        from django.contrib.auth.models import Permission
        self.assertFalse(Permission.objects.filter(content_type__app_label='puestos', content_type__model__in=('factor', 'factornivel')))
        self.assertEqual(set(Permission.objects.filter(content_type__app_label='compensaciones').values_list('codename', flat=True)),
                         {'ver_compensaciones', 'editar_compensaciones'})
