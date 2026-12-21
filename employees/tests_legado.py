"""Pruebas del importador del sistema anterior (employees/legado + comando importar_sistema_anterior).

Usan una exportación SINTÉTICA chica (misma forma que legado.sqlite3: tablas <base>__<tabla>, columnas binarias como
<col>__archivo/__bytes/__tipo, archivos/ y manifiesto.json), sin datos reales.

Correr:  python manage.py test employees      (con DEBUG=True o SECRET_KEY definido en el entorno)
"""
import datetime as dt
import io
import json
import shutil
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings

from .legado import normalizar as N
from .legado.importador import Importador
from .models import (AbsenceCertificate, AttendanceDocument, AttendanceRecord, CaseEntry, Employee, EmployeeCase,
                     EmployeeCertification, EmployeeDegree, EmployeeDocument, EmployeeLanguage, EmploymentPeriod,
                     ExpenseBatch, ExpenseReport, FamilyMember, LeaveType, PaySlip, PositionHistory, SocialWork,
                     TerminationReasonCatalog)

try:
    import img2pdf  # noqa: F401 (solo en la PC)
    from PIL import Image
    HAY_IMG2PDF = True
except ImportError:  # pragma: no cover
    HAY_IMG2PDF = False

# Contenidos mínimos de archivos de prueba: alcanza con que empiecen con la firma del formato (la exportación detecta el tipo así).
PDF = b'%PDF-1.4\n%prueba\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'
JPG = b'\xff\xd8\xff\xe0\x00\x10JFIF\x00prueba-foto'
TIF = b'II*\x00\x08\x00\x00\x00prueba-tiff'
OLE_WORD = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'\x00' * 64 + 'WordDocument'.encode('utf-16-le') + b'\x00' * 32


# ======================================================================================== exportación sintética
class Exportacion:
    """Arma una carpeta con la forma de la exportación real: legado.sqlite3 + archivos/ + manifiesto.json."""

    def __init__(self, carpeta):
        self.carpeta = Path(carpeta)
        self.carpeta.mkdir(parents=True, exist_ok=True)
        self.tablas = {}
        self.n = 0
        self.por_contenido = {}

    def archivo(self, tabla, contenido, tipo):
        """Guarda un archivo como lo hace la exportación y devuelve las 3 columnas (__archivo, __bytes, __tipo)."""
        if not contenido:
            return None, 0, 'vacio'
        if (tabla, contenido) in self.por_contenido:      # como la real: cada archivo una sola vez por contenido
            return self.por_contenido[(tabla, contenido)]
        self.n += 1
        rel = f'archivos/{tabla.replace("__", "/")}/{self.n:02d}/{self.n:064d}.{tipo}'
        ruta = self.carpeta / rel
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(contenido)
        self.por_contenido[(tabla, contenido)] = (rel, len(contenido), tipo)
        return rel, len(contenido), tipo

    def fila(self, tabla, **valores):
        """Agrega una fila a la tabla (se crean las columnas con la unión de las claves de todas las filas)."""
        self.tablas.setdefault(tabla, []).append(valores)

    def bin(self, tabla, col, contenido, tipo, **valores):
        """Agrega una fila con una columna binaria, ya expandida en las tres columnas de la exportación real (__archivo, __bytes, __tipo)."""
        a, b, t = self.archivo(tabla, contenido, tipo)
        valores.update({f'{col}__archivo': a, f'{col}__bytes': b, f'{col}__tipo': t})
        self.fila(tabla, **valores)

    def escribir(self, manifiesto=True):
        """Vuelca todo a legado.sqlite3 (+ manifiesto.json) y devuelve la carpeta. Con manifiesto=False simula una exportación sin terminar."""
        cn = sqlite3.connect(self.carpeta / 'legado.sqlite3')
        for tabla, filas in self.tablas.items():
            cols = []
            for f in filas:
                cols += [c for c in f if c not in cols]
            cn.execute(f'create table "{tabla}" ({", ".join(chr(34) + c + chr(34) for c in cols)})')
            for f in filas:
                cn.execute(f'insert into "{tabla}" values ({", ".join("?" * len(cols))})', [f.get(c) for c in cols])
        cn.commit()
        cn.close()
        if manifiesto:
            m = {'exportado': '2026-11-12T00:00:00', 'tablas': {t: {'filas': len(f)} for t, f in self.tablas.items()}}
            (self.carpeta / 'manifiesto.json').write_text(json.dumps(m), encoding='utf-8')
        return self.carpeta


def exportacion_de_prueba(carpeta):
    """Exportación sintética. Personas y legajos:

      E1 → 318 (2010-2015, Renuncia) y E5 → 320 (2020, activo): misma persona (mismo DNI y correo) → un Employee «320»
      E2 → 100, E3 → 101, E4 → 102 (sin fecha de ingreso): comparten la foto genérica
      E7 → 315 (sin fecha de ingreso) y E8 → 370 (2019, activo): misma persona (mismo DNI) → «370»
      E9 → 112 «García» y E10 → 297 «García López»: misma persona por el CUIL (E10 no tiene DNI cargado) → «297»
      E6: persona sin legajo (proveedor)
    """
    e = Exportacion(carpeta)
    R, S = 'bd_RRHH__', 'bd_SyeGral__'
    # --- catálogos
    for i, d in ((1, 'Soltero/a'), (2, 'Casado/a')):
        e.fila(S + 'TipoEstadoCivil', TEciv_Id=i, TEciv_codigo=str(i), TEciv_descrip=d, TEciv_estado='A')
    e.fila(S + 'Pais', Pais_Id=1, Pais_codigo='AR', Pais_descrip='Argentina', Pais_estado='A', CodExtPais=None)
    for i, d in ((1, 'Laboral'), (2, 'Particular'), (3, 'Celular')):
        e.fila(S + 'TipoTel', TTel_Id=i, TTel_codigo=str(i), TTel_descrip=d, TTel_estado='A')
    e.fila(S + 'TipoDocumento', TDoc_Id=1, TDoc_codigo='DNI', TDoc_descrip='DNI', TDoc_estado='A', TDoc_codigoafip=96)
    e.fila(S + 'TipoIdioma', tidio_id=1, tidio_idioma='Inglés')
    e.fila(S + 'TipoPer', tper_codper=1, tper_persona='Empleado')
    e.fila(R + 'Bancos', ban_id=72, ban_banco='Santander RIO', ban_logo__archivo=None, ban_logo__bytes=None, ban_logo__tipo=None)
    e.fila(R + 'TipoParentesco', tparen_id=1, tparen_parentesco='Hijo/a')
    e.fila(R + 'TipoParentesco', tparen_id=2, tparen_parentesco='Cónyuge')
    e.fila(R + 'TipoTitulos', ttit_id=1, ttit_titulo='Técnico electrónico')
    e.fila(R + 'TipoCertificaciones', tcert_id=1, tcert_certificacion='Soldadura')
    e.fila(R + 'TipoPuestos', tpue_id=0, tpue_codigo='0', tpue_descrip='N/A', tpue_estado='A')
    e.fila(R + 'TipoPuestos', tpue_id=1, tpue_codigo='TEC', tpue_descrip='Técnico', tpue_estado='A')
    e.fila(R + 'TipoDocAttachs', tdoca_id='DNI', tdoca_descrip='DNI', tdoca_obligatorio=1)
    e.fila(R + 'TipoDocAttachs', tdoca_id='AT', tdoca_descrip='Alta Temprana', tdoca_obligatorio=1)
    e.fila(R + 'TipoLicencias', tlic_motivoid=5, tlic_motivo='Enfermedad', tlic_color=255)
    e.fila(R + 'TipoLicencias', tlic_motivoid=13, tlic_motivo='Mudanza', tlic_color=-2147483643)
    e.fila(R + 'TipoLicencias', tlic_motivoid=30, tlic_motivo='Vacaciones', tlic_color=0xFF0000)
    e.fila(R + 'ObraSociales', obso_id=1, obso_nrosigla='OSDE', obso_descripcion='OSDE', obso_codobras='1')
    e.fila(R + 'ObraSociales', obso_id=2, obso_nrosigla='SM', obso_descripcion='Swiss Medical', obso_codobras='2')
    e.fila(R + 'ART', art_id=1, art_art='ART1', art_descrip='Una ART', art_codigoanses='1')
    e.fila(R + 'TipoCarreras', tcar_id=1, tcar_descrip='Ingeniería')
    e.fila('ar_acceso__usuarios', usu_login='admin', usu_password=None)

    # --- personas
    generica = e.archivo(S + 'Entidad', JPG + b'-generica', 'jpg')
    nada = (None, None, None)
    personas = (
        ('E1', ' Pérez ', ' Ana ', e.archivo(S + 'Entidad', JPG, 'jpg')),
        ('E2', 'Gómez', 'Luis', generica), ('E3', 'Ruiz', 'Eva', generica), ('E4', 'Sosa', 'Juan', generica),
        ('E5', 'Pérez', 'Ana', nada), ('E6', 'Proveedor', 'SA', nada), ('E7', 'Díaz', 'Pablo', nada),
        ('E8', 'Díaz', 'Pablo', nada), ('E9', 'García', 'Marta', nada), ('E10', 'García López', 'Marta', nada),
    )
    for cod, ape, nom, (a, b, t) in personas:
        e.fila(S + 'Entidad', ent_codent=cod, ent_tipent=1, ent_apellido=ape, ent_nombre=nom, ent_Activo='S',
               ent_imagen__archivo=a, ent_imagen__bytes=b, ent_imagen__tipo=t, ent_razonsocial=f'{ape} {nom}',
               ent_fantasia=None)
        e.fila(S + 'EntPersona', ent_codent=cod, entp_sexo='F' if cod in ('E1', 'E3', 'E5', 'E9', 'E10') else 'M',
               entp_fecnac='1985-04-02T00:00:00', testc_codestc=2 if cod == 'E1' else 0, ttrat_codtrat=0, entp_lugnac=0,
               entp_paisnac=1 if cod == 'E1' else 0, entp_provnac=0, entp_gruposang=None, entp_factorsang=None,
               entp_fisjur='F')
        e.fila(S + 'EntTipoEnt', tper_codigo=1, entte_codexterno=None, ent_codent=cod)
    for cod, dni in (('E1', '30.111.222      '), ('E5', '30111222'), ('E2', '28333444'), ('E7', '20555666'),
                     ('E8', '20.555.666'), ('E9', '25111222')):
        e.fila(S + 'EntDocumento', ent_codent=cod, tdoc_coddoc=1, entdc_nrodoc=dni, entdc_predeterminado=1)
    for tmail, cod, mail, pred in ((1, 'E1', 'ANA@Ejemplo.com ', 1), (1, 'E5', 'ana@ejemplo.com', 1),
                                   (1, 'E2', 'luis@ejemplo.com', 1), (2, 'E2', 'luis.otro@ejemplo.com', 0),
                                   (1, 'E3', 'esto no es un correo', 1), (1, 'E6', 'ventas@proveedor.com', 1),
                                   (1, 'E4', 'compartido@ejemplo.com', 1), (1, 'E8', 'compartido@ejemplo.com', 1),
                                   (1, 'E9', 'marta.vieja@ejemplo.com', 1), (1, 'E10', 'marta@ejemplo.com', 1)):
        e.fila(S + 'EntMail', TMail_Id=tmail, ent_codent=cod, entm_mail=mail, entm_predeterminado=pred, entm_contacto=0)
    for i, (tipo, num, pred) in enumerate(((3, '11 5555-0001', 1), (2, '4444-0002', 1), (1, '4444-0003', 0),
                                           (3, '11 5555-0009', 0)), 1):
        e.fila(S + 'EntTelefono', entt_id=i, TTel_Id=tipo, ent_codent='E1', ente_sucursal=None, entt_nrotel=num,
               entt_interno=0, entt_predeterminado=pred, entt_contacto=0)
    e.fila(S + 'EntDomicilio', TDom_Id=1, ent_codent='E1', ente_sucursal=None, entd_calle='Calle Falsa', entd_altura='123',
           entd_piso='2', entd_dpto='B', entd_localidad='Springfield', entd_codpos='1234', entd_predeterminado=1,
           entd_contacto=0, prov_codprov=None, pais_codpais=None, entd_id=1)

    # --- legajos
    base = dict(tpue_id=0, leg_estado=None, leg_nrocta=None, leg_regconductor='False', leg_tiporeg=None, leg_viaticos='0',
                leg_artfapto=None, leg_gruposangre=None, leg_factor=None, leg_aspecto=None, leg_carnetart=2, leg_carnetos=0,
                leg_obsmedicas=None, leg_benefapellido=None, leg_benefnombre=None, leg_beneffecnac=None, leg_benefpaisnac=0,
                leg_beneftipdoc=0, leg_benefnrodoc=None, leg_emergencia=None, leg_ultnivestudio=None, leg_estfinalizado=0,
                leg_estencurso=0, leg_fecegre=None, leg_motivo=None, leg_sueldobruto='0', leg_banco=0, leg_cbu=None,
                leg_contratacion=0, leg_prepaga=None, leg_prepagaplan=None, leg_tipocta=None, leg_CUIL=None)
    legajos = (
        ('318', 'E1', '2010-03-01', {'leg_fecegre': '2015-07-10T00:00:00', 'leg_motivo': 'Renuncia ',
                                     'leg_CUIL': '27301112224', 'leg_carnetart': 1}),
        ('320', 'E5', '2020-01-02', {'leg_CUIL': '27-30111222-4', 'leg_sueldobruto': '150000.50', 'tpue_id': 1,
                                     'leg_banco': 72, 'leg_tipocta': 'Ahorro Sueldo', 'leg_cbu': '0720000000000000000001',
                                     'leg_regconductor': 'True', 'leg_tiporeg': 'B1', 'leg_gruposangre': 'A',
                                     'leg_factor': '+', 'leg_estfinalizado': 1, 'leg_ultnivestudio': 'Secundario',
                                     'leg_benefapellido': 'Pérez', 'leg_benefnombre': 'José',
                                     'leg_beneffecnac': '1960-01-01T00:00:00', 'leg_artfapto': '2019-12-20T00:00:00',
                                     'leg_emergencia': 'Llamar a José'}),
        ('100', 'E2', '2001-01-01', {'leg_fecegre': '2002-01-01T00:00:00', 'leg_motivo': 'Despido FPP '}),
        ('101', 'E3', '2001-01-01', {'leg_fecegre': '2002-01-01T00:00:00', 'leg_motivo': 'No se presentó. Se lo despidió.'}),
        ('102', 'E4', None, {'leg_fecegre': '2002-01-01T00:00:00', 'leg_motivo': 'Se mudó a la luna'}),
        ('315', 'E7', None, {'leg_fecegre': '2005-01-01T00:00:00', 'leg_motivo': 'D'}),
        ('370', 'E8', '2019-05-01', {}),
        ('112', 'E9', '2003-01-01', {'leg_fecegre': '2004-01-01T00:00:00', 'leg_motivo': 'FPP', 'leg_CUIL': '27-25111222-3'}),
        ('297', 'E10', '2016-01-01', {'leg_CUIL': '27251112223'}),
    )
    for nro, cod, ingreso, extra in legajos:
        e.fila(R + 'Legajo', **{**base, 'leg_nroleg': nro, 'ent_codent': cod, 'leg_fecingr': ingreso, **extra})

    # --- hijos del legajo (los del 318 cuelgan del Employee «320»)
    fam = dict(legf_fecnac=None, tdoc_id=0, legf_nrodoc=None, legf_vive=1, legf_anses=0, legf_prepaga=0)
    e.fila(R + 'LegFamilia', **{**fam, 'leg_nroleg': '318', 'legf_orden': 1, 'legf_apynom': 'Pérez Tomás', 'tparen_id': 1,
                                'legf_fecnac': '2012-05-05', 'tdoc_id': 1, 'legf_nrodoc': '50111222', 'legf_anses': 1})
    e.fila(R + 'LegFamilia', **{**fam, 'leg_nroleg': '318', 'legf_orden': 2, 'legf_apynom': 'López Raúl', 'tparen_id': 2,
                                'legf_prepaga': 1})
    e.fila(R + 'LegFamilia', **{**fam, 'leg_nroleg': '320', 'legf_orden': 1, 'legf_apynom': 'Pérez  Tomás', 'tparen_id': 1,
                                'legf_fecnac': '2012-05-05', 'tdoc_id': 1, 'legf_nrodoc': '50111222', 'legf_anses': 1})
    e.fila(R + 'LegFamilia', **{**fam, 'leg_nroleg': '999', 'legf_orden': 1, 'legf_apynom': 'Huérfano', 'tparen_id': 1})
    e.fila(R + 'LegIdioma', leg_nroleg='318', tidio_id=1, legi_habla=1, legi_escribe=0)
    e.fila(R + 'LegTitulos', leg_nroleg='318', ttit_id=1, legt_instituto='ENET 1 ')
    e.fila(R + 'LegCertificaciones', leg_nroleg='318', tcert_id=1, tcert_fecha='2014-06-01T00:00:00')
    e.fila(R + 'LegPuestos', leg_nroleg='320', legp_fecdesde='2020-01-02T00:00:00', tpue_id=1)
    e.fila(R + 'LegCasos', leg_nroleg='318', legc_nroid=1, legc_fechainicio='2014-01-01T00:00:00', legc_caso='Reclamo',
           legc_estado='C', legc_fechacierre='2014-02-01T00:00:00')
    e.fila(R + 'LegCasos', leg_nroleg='320', legc_nroid=1, legc_fechainicio='2021-01-01T00:00:00', legc_caso='Otro reclamo',
           legc_estado='A', legc_fechacierre=None)
    e.fila(R + 'LegCasosDetalle', leg_nroleg='318', legc_nroid=1, legcd_fecha='2014-01-05T10:30:00', legcd_detalle='Se habló',
           usu_login='rrhh')
    # Documentos: 318/1 PDF (choca con 320/1), 318/2 TIFF, 318/3 vacío, 318/5 dos veces (orden repetido)
    adj = dict(lega_nombreattach=None, lega_fecha=None)
    e.bin(R + 'LegAttachs', 'lega_docbinario', PDF + b'dni', 'pdf', **{**adj, 'leg_nroleg': '318', 'lega_orden': 1,
          'tdoca_id': 'DNI', 'lega_nombreattach': 'DNI frente', 'lega_fecha': '2010-03-01T00:00:00'})
    e.bin(R + 'LegAttachs', 'lega_docbinario', TIF, 'tif', **{**adj, 'leg_nroleg': '318', 'lega_orden': 2, 'tdoca_id': 'AT'})
    e.bin(R + 'LegAttachs', 'lega_docbinario', b'', 'vacio', **{**adj, 'leg_nroleg': '318', 'lega_orden': 3, 'tdoca_id': 'DNI'})
    e.bin(R + 'LegAttachs', 'lega_docbinario', PDF + b'cinco-a', 'pdf', **{**adj, 'leg_nroleg': '318', 'lega_orden': 5,
          'tdoca_id': 'DNI', 'lega_nombreattach': 'A'})
    e.bin(R + 'LegAttachs', 'lega_docbinario', PDF + b'cinco-b', 'pdf', **{**adj, 'leg_nroleg': '318', 'lega_orden': 5,
          'tdoca_id': 'DNI', 'lega_nombreattach': 'B'})
    e.bin(R + 'LegAttachs', 'lega_docbinario', PDF + b'dni-nuevo', 'pdf', **{**adj, 'leg_nroleg': '320', 'lega_orden': 1,
          'tdoca_id': 'DNI', 'lega_nombreattach': 'DNI nuevo'})
    # Word viejo que la exportación marcó como «ole»
    e.bin(R + 'LegAttachs', 'lega_docbinario', OLE_WORD, 'ole', **{**adj, 'leg_nroleg': '100', 'lega_orden': 1,
          'tdoca_id': 'AT', 'lega_nombreattach': 'alta.doc'})
    # Recibos (del legajo 318)
    for etiqueta, cont in (('Septiempre 2020', b'r1'), ('Sueldo Mayo 2021', b'r2'), ('03/2019', b'r3'),
                           ('Vacaciones', b'r4'), ('SAC 2020', b'r5'), ('Vacaciones', b'r4')):
        e.bin(R + 'LegRecibos', 'legr_recibo', PDF + cont, 'pdf', leg_nroleg='318', legr_liquidacion=etiqueta)
    e.bin(R + 'LegRecibos', 'legr_recibo', b'', 'vacio', leg_nroleg='318', legr_liquidacion='Junio 2020')
    # Novedades: el 3/1 aparece dos veces (se juntan)
    nov = dict(novf_username='rrhh', novf_day='Jueves', novf_comments=None, novf_department='Lab', novf_latedays=0,
               novf_earlydays=0, novf_autoarrival=0, novf_autoexit=0, novf_workingday=1, novf_absenseday=0, legli_nrosec=0,
               tlic_motivoid=0, novf_in=None, nov_out=None, nov_hours=None)
    e.fila(R + 'NovedadesFichadas', **{**nov, 'leg_nroleg': '318', 'novf_fecha': '2014-01-02T00:00:00',
                                       'novf_in': '08:15:00', 'nov_out': '17:00:00.0000000', 'nov_hours': '08:45:00',
                                       'novf_latedays': 1})
    e.fila(R + 'NovedadesFichadas', **{**nov, 'leg_nroleg': '318', 'novf_fecha': '2014-01-03T00:00:00',
                                       'tlic_motivoid': 30, 'novf_absenseday': 1, 'novf_in': '00:00:00.0000000',
                                       'nov_out': '00:00:00.0000000', 'nov_hours': '00:00:00.0000000'})   # 00:00 = sin hora
    e.fila(R + 'NovedadesFichadas', **{**nov, 'leg_nroleg': '318', 'novf_fecha': '2014-01-03T00:00:00',
                                       'novf_comments': 'Vacaciones de verano'})
    e.fila(R + 'NovedadesFichadas', **{**nov, 'leg_nroleg': '320', 'novf_fecha': '2020-02-03T00:00:00', 'tlic_motivoid': 77})
    e.bin(R + 'NovedadesAttachs', 'nova_docbinario', PDF + b'c1', 'pdf', leg_nroleg='318', novf_fecha='2014-01-03T00:00:00',
          nova_orden=1, nova_nombrearchivo='certificado.pdf')
    e.bin(R + 'NovedadesAttachs', 'nova_docbinario', b'', 'vacio', leg_nroleg='318', novf_fecha='2014-01-03T00:00:00',
          nova_orden=2, nova_nombrearchivo='vacio.pdf')
    e.bin(R + 'NovedadesAttachs', 'nova_docbinario', JPG + b'c3', 'jpg', leg_nroleg='318', novf_fecha='2014-02-10T00:00:00',
          nova_orden=1, nova_nombrearchivo='suelto.jpg')
    # Licencias (certificados de ausencia)
    lic = dict(legli_observaciones=None, legli_fullday=1, legli_hdesde=None, legli_hhasta=None, legli_nombrearchivo=None)
    e.bin(R + 'LegLicencias', 'legli_certificado', PDF + b'l1', 'pdf', **{**lic, 'leg_nroleg': '318', 'legli_nrosec': 1,
          'legli_fdesde': '2014-03-01T00:00:00', 'legli_fhasta': '2014-03-05T00:00:00', 'tlic_motivoid': 5})
    e.bin(R + 'LegLicencias', 'legli_certificado', b'%', 'bin', **{**lic, 'leg_nroleg': '370', 'legli_nrosec': 3,
          'legli_fdesde': '2019-06-01T00:00:00', 'legli_fhasta': '2019-06-02T00:00:00', 'tlic_motivoid': 13})
    e.bin(R + 'LegLicencias', 'legli_certificado', b'', 'vacio', **{**lic, 'leg_nroleg': '318', 'legli_nrosec': 2,
          'legli_fdesde': '2014-04-01T00:00:00', 'legli_fhasta': None, 'tlic_motivoid': 30, 'legli_fullday': 0,
          'legli_hdesde': '09:00', 'legli_hhasta': '12:00', 'legli_observaciones': 'Trámite'})
    # Viáticos: dos rendiciones del 318 en el lote 1 (se suman)
    e.fila(R + 'ViaticosLote', vial_nrolote=1, vial_fecha='2014-05-01T00:00:00', vial_detalle='Mayo', vial_cantreg=2,
           vial_totalrend='120.50')
    e.fila(R + 'ViaticosLote', vial_nrolote=2, vial_fecha='2020-05-01T00:00:00', vial_detalle=None, vial_cantreg=1,
           vial_totalrend='50')
    e.fila(R + 'ViaticosRendicion', vial_nrolote=1, leg_nroleg='318', viar_fdesde='2014-04-01T00:00:00',
           viar_fhasta='2014-04-10T00:00:00', viar_monto='100.50', viar_detalle='Viaje a Córdoba')
    e.fila(R + 'ViaticosRendicion', vial_nrolote=1, leg_nroleg='318', viar_fdesde='2014-04-11T00:00:00',
           viar_fhasta='2014-04-20T00:00:00', viar_monto='20', viar_detalle='Taxi')
    e.fila(R + 'ViaticosRendicion', vial_nrolote=2, leg_nroleg='320', viar_fdesde=None, viar_fhasta=None, viar_monto='50',
           viar_detalle=None)
    e.fila(R + 'ViaticosRendicion', vial_nrolote=51, leg_nroleg='100', viar_fdesde=None, viar_fhasta=None, viar_monto='7.25',
           viar_detalle='Lote sin cabecera')
    return e


# ======================================================================================== funciones puras
class NormalizarTests(TestCase):
    """Funciones puras de legado.normalizar: casos reales de textos sucios (recibos, motivos de baja) y valores sueltos."""
    def test_periodo_de_los_recibos(self):
        casos = {
            'Septiempre 2020': (dt.date(2020, 9, 1), 2020),
            'Septimbre 2019': (dt.date(2019, 9, 1), 2019),
            'Setiembre 2018': (dt.date(2018, 9, 1), 2018),
            'Sueldo Mayo 2021': (dt.date(2021, 5, 1), 2021),
            'SUELDO DICIEMBRE 2015': (dt.date(2015, 12, 1), 2015),
            '03/2019': (dt.date(2019, 3, 1), 2019),
            '3-2019': (dt.date(2019, 3, 1), 2019),
            '2019-11': (dt.date(2019, 11, 1), 2019),
            'Liquidación 202004': (dt.date(2020, 4, 1), 2020),
            'Horas extra 092017': (dt.date(2017, 9, 1), 2017),
            'Recibo Tareas Adicionales 122019': (dt.date(2019, 12, 1), 2019),
            'Decreto 841-2022 Fulano.pdf': (None, 2022),
            'Junio aguinaldo Fulano.pdf': (None, None),
            'Agosoto 2017': (dt.date(2017, 8, 1), 2017),
            'Ene 2016': (dt.date(2016, 1, 1), 2016),
            'Mayo 21': (dt.date(2021, 5, 1), 2021),
            '1er SAC 2020': (dt.date(2020, 6, 1), 2020),
            'Aguinaldo 2do semestre 2019': (dt.date(2019, 12, 1), 2019),
            'SAC 2020': (None, 2020),
            'Vacaciones': (None, None),
            'Liquidación final': (None, None),
            '': (None, None),
        }
        for texto, esperado in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(N.periodo_recibo(texto), esperado)

    def test_motivo_de_baja(self):
        casos = {
            'Renuncia ': 'Renuncia', 'RENUNCIA': 'Renuncia', 'renuncia': 'Renuncia',
            'Despido': 'Despido', 'Despido sin causa ': 'Despido', 'D': 'Despido', 'despido': 'Despido',
            'Desvinculado': 'Desvinculación', 'Desvinculada': 'Desvinculación', 'Desvinculación': 'Desvinculación',
            'FPP': 'Fin de práctica profesional', 'Fin Práctica profesionalizante': 'Fin de práctica profesional',
            'Fin de práctica': 'Fin de práctica profesional', 'Despido FPP ': 'Fin de práctica profesional',
            'Despido FPP?': 'Fin de práctica profesional', 'Pasante': 'Fin de práctica profesional',
            'Fin de pasantía ': 'Fin de práctica profesional',
            'Fin período de prueba': 'Fin del período de prueba', 'Fin de período de prueba ': 'Fin del período de prueba',
            'Reestructuración': 'Reestructuración', 'Restructuración': 'Reestructuración',
            'Fin de Contrato Temporal': 'Fin de contrato', 'Fallecido': 'Fallecimiento',
            'xx': 'Otro', 'otros': 'Otro', 'No se presentó. Se lo despidió.': 'Otro',
        }
        for texto, esperado in casos.items():
            with self.subTest(texto=texto):
                self.assertEqual(N.motivo_baja(texto), (esperado, True))
        self.assertEqual(N.motivo_baja('Se mudó a la luna'), ('Otro', False))
        self.assertEqual(N.motivo_baja(None), (None, True))

    def test_valores_sueltos(self):
        self.assertEqual(N.formatear_cuil('20301112224'), '20-30111222-4')
        self.assertEqual(N.formatear_cuil('20-30111222-4'), '20-30111222-4')
        self.assertEqual(N.formatear_cuil('2030111'), '2030111')
        self.assertEqual(N.color_windows(255), '#ff0000')
        self.assertEqual(N.color_windows(0xFF0000), '#0000ff')
        self.assertEqual(N.color_windows(0x00FF80), '#80ff00')
        self.assertEqual(N.color_windows(-2147483643), '')
        self.assertEqual(N.hora('08:15:00.0000000'), dt.time(8, 15))
        self.assertEqual(N.horas_hhmm('08:45:00'), '08:45')
        self.assertEqual(N.fecha('2015-07-10T00:00:00'), dt.date(2015, 7, 10))
        self.assertIsNone(N.fecha('1900-01-01T00:00:00'))
        self.assertEqual(N.decimal('0', cero_es_vacio=True), None)
        self.assertEqual(N.decimal('150000.5'), Decimal('150000.50'))
        self.assertIs(N.booleano('True'), True)
        self.assertIs(N.booleano(0), False)
        self.assertEqual(N.slug('Sueldo Mayo 2021'), 'sueldo-mayo-2021')
        self.assertEqual(N.slug('03/2019'), '03-2019')
        self.assertEqual(N.slug('Ñandú / Pérez'), 'nandu-perez')


# ======================================================================================== importador
class _Base(TestCase):
    """Prepara una carpeta temporal con la exportación de prueba y un MEDIA_ROOT propio; borra todo al terminar."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='legado-prueba-'))
        self.media = self.tmp / 'datos' / 'media'
        self.media.mkdir(parents=True)
        self.export = exportacion_de_prueba(self.tmp / 'legado')
        self.legado = self.export.escribir()
        ajuste = override_settings(MEDIA_ROOT=str(self.media))
        ajuste.enable()
        self.addCleanup(ajuste.disable)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Las fotos de la exportación de prueba no son imágenes de verdad: no se arma su miniatura (eso se prueba en tests_fotos).
        sin_miniatura = mock.patch('employees.fotos.actualizar_miniatura', return_value=False)
        sin_miniatura.start()
        self.addCleanup(sin_miniatura.stop)

    def importar(self, **kw):
        """Corre el Importador ejecutando los on_commit (el borrado de archivos reemplazados ocurre ahí)."""
        with self.captureOnCommitCallbacks(execute=True):
            return Importador(self.legado, media_root=self.media, **kw).correr()

    def archivos_media(self):
        """Rutas (relativas a MEDIA_ROOT) de todos los archivos que hay en disco."""
        return sorted(p.relative_to(self.media).as_posix() for p in self.media.rglob('*') if p.is_file())


class ImportadorLegadoTests(_Base):
    """Importación de punta a punta sobre la exportación sintética: datos, reingresos, archivos, idempotencia y comando."""
    def test_legajo_con_datos_de_todas_las_tablas(self):
        self.importar()
        e = Employee.objects.get(employee_leg='320')
        self.assertEqual((e.last_name, e.first_name, e.legacy_id), ('Pérez', 'Ana', 'E5'))
        self.assertEqual((e.dni, e.cuil, e.email), ('30111222', '27-30111222-4', 'ana@ejemplo.com'))
        self.assertEqual((e.sex, e.birth_date), ('F', dt.date(1985, 4, 2)))
        # datos personales que el legajo actual no tiene: se completan con los del legajo anterior (318)
        self.assertEqual((e.marital_status, e.birth_country), ('Casado/a', 'Argentina'))
        self.assertEqual((e.mobile_phone, e.phone), ('11 5555-0001', '4444-0002'))
        self.assertEqual((e.street, e.street_number, e.floor, e.apartment, e.city, e.postal_code, e.state),
                         ('Calle Falsa', '123', '2', 'B', 'Springfield', '1234', None))
        self.assertEqual(e.photo.name, 'legajos/320/foto.jpg')
        self.assertTrue((self.media / 'legajos/320/foto.jpg').is_file())
        # datos laborales y sensibles: los del legajo actual
        self.assertEqual((e.hire_date, e.termination_date, e.is_active, e.termination_reason_rel),
                         (dt.date(2020, 1, 2), None, True, None))
        self.assertEqual((e.position, e.gross_salary), ('Técnico', Decimal('150000.50')))
        self.assertEqual((e.bank_name, e.bank_account_type, e.cbu), ('Santander RIO', 'Ahorro Sueldo', '0720000000000000000001'))
        self.assertEqual((e.blood_type, e.medical_fit_date), ('A+', dt.date(2019, 12, 20)))
        self.assertEqual((e.beneficiary_name, e.beneficiary_birth_date), ('Pérez, José', dt.date(1960, 1, 1)))
        self.assertEqual((e.driver_license, e.driver_license_class), (True, 'B1'))
        self.assertEqual((e.education_level, e.education_completed, e.studying), ('Secundario', True, False))
        self.assertEqual(e.emergency_contact, 'Llamar a José')
        # lo que no tiene campo propio queda en legacy_data con el nombre original
        ld = e.legacy_data
        self.assertEqual((ld['leg_carnetart'], ld['ent_razonsocial']), (2, 'Pérez Ana'))
        self.assertEqual(ld['EntTelefono_otros'], [{'tipo': 'Laboral', 'numero': '4444-0003'},
                                                   {'tipo': 'Celular', 'numero': '11 5555-0009'}])
        self.assertEqual(ld['EntDomicilio']['entd_id'], 1)
        e100 = Employee.objects.get(employee_leg='100')
        self.assertEqual((e100.is_active, e100.position, e100.gross_salary, e100.cuil), (False, '', None, None))
        self.assertIsNone(e100.phone)
        # una persona = un legajo; la persona sin legajo (proveedor) no se importa
        self.assertEqual(sorted(Employee.objects.values_list('employee_leg', flat=True)),
                         ['100', '101', '102', '297', '320', '370'])

    def test_reingresos_unificados_en_una_persona(self):
        inf = self.importar()
        self.assertEqual(Employee.objects.count(), 6)
        self.assertEqual(EmploymentPeriod.objects.count(), 3)
        # 318 → historial de 320 (mismo DNI y mismo correo)
        e = Employee.objects.get(employee_leg='320')
        p = e.employment_history.get()
        self.assertEqual((p.employee_leg, p.hire_date, p.termination_date, p.termination_reason_rel.name,
                          p.termination_notes, p.position),
                         ('318', dt.date(2010, 3, 1), dt.date(2015, 7, 10), 'Renuncia', 'Renuncia', ''))
        self.assertEqual((p.legacy_data['leg_fecingr'], p.legacy_data['leg_CUIL'], p.legacy_data['leg_carnetart']),
                         ('2010-03-01', '27301112224', 1))
        self.assertNotIn('ent_apellido', p.legacy_data)
        # 315 (sin fecha de ingreso = el más viejo) → historial de 370
        e370 = Employee.objects.get(employee_leg='370')
        p = e370.employment_history.get()
        self.assertEqual((p.employee_leg, p.hire_date, p.termination_date, p.termination_reason_rel.name),
                         ('315', None, dt.date(2005, 1, 1), 'Despido'))
        self.assertEqual((e370.dni, e370.hire_date, e370.is_active), ('20555666', dt.date(2019, 5, 1), True))
        # 112 «García» → historial de 297 «García López»: se unen por el CUIL; el DNI sale del legajo viejo
        e297 = Employee.objects.get(employee_leg='297')
        self.assertEqual((e297.last_name, e297.dni, e297.cuil), ('García López', '25111222', '27-25111222-3'))
        p = e297.employment_history.get()
        self.assertEqual((p.employee_leg, p.legacy_data['ent_apellido'], p.termination_reason_rel.name),
                         ('112', 'García', 'Fin de práctica profesional'))
        self.assertEqual((e297.email, e297.legacy_data['EntMail_otros']), ('marta@ejemplo.com', ['marta.vieja@ejemplo.com']))
        # el informe lista los grupos (solo números de legajo)
        self.assertEqual(inf.extra['reingresos_unificados'], [
            {'legajo_actual': '297', 'anteriores': ['112'], 'nombre_distinto': True, 'sin_fecha_de_ingreso': []},
            {'legajo_actual': '320', 'anteriores': ['318'], 'nombre_distinto': False, 'sin_fecha_de_ingreso': []},
            {'legajo_actual': '370', 'anteriores': ['315'], 'nombre_distinto': False, 'sin_fecha_de_ingreso': ['315']},
        ])
        t = inf.tablas['bd_RRHH__Legajo']
        self.assertEqual((t.origen, t.creadas, t.usadas), (9, 6, 3))
        self.assertEqual(inf.extra['historial_de_ingresos (EmploymentPeriod)']['creados'], 3)
        # correos: dentro del grupo queda el del legajo actual; entre personas distintas, el del ingreso más reciente
        mails = inf.tablas['bd_SyeGral__EntMail']
        self.assertEqual(dict(mails.salteadas), {
            'correo repetido por reingreso: queda el del legajo actual': 1,
            'correo con formato inválido (queda en legacy_data)': 1,
            'el mismo correo en dos personas distintas: queda en el legajo más reciente (anotado en legacy_data)': 1,
            'persona sin legajo (no es empleado)': 1})
        e102 = Employee.objects.get(employee_leg='102')
        self.assertIsNone(e102.email)
        self.assertEqual(e102.legacy_data['correo_en_otro_legajo'],
                         {'correo': 'compartido@ejemplo.com', 'queda_en_legajo': '370'})
        self.assertEqual(e370.email, 'compartido@ejemplo.com')
        self.assertEqual(Employee.objects.get(employee_leg='101').legacy_data['entm_mail_invalido'], 'esto no es un correo')
        # DNI y CUIL vacíos quedan en NULL (nunca '')
        self.assertFalse(Employee.objects.filter(dni='').exists() or Employee.objects.filter(cuil='').exists())

    def test_motivos_de_baja_y_foto_generica(self):
        inf = self.importar()
        motivo = {e.employee_leg: (e.termination_reason_rel.name if e.termination_reason_rel else None, e.termination_notes)
                  for e in Employee.objects.all()}
        self.assertEqual(motivo['100'], ('Fin de práctica profesional', 'Despido FPP'))
        self.assertEqual(motivo['101'], ('Otro', 'No se presentó. Se lo despidió.'))
        self.assertEqual(motivo['102'], ('Otro', 'Se mudó a la luna'))
        self.assertEqual(inf.extra['motivos_de_baja_dudosos (quedan como Otro)'], {'Se mudó a la luna': 1})
        self.assertEqual(set(TerminationReasonCatalog.objects.values_list('name', flat=True)),
                         {'Renuncia', 'Fin de práctica profesional', 'Otro', 'Despido'})
        # la foto que comparten 3 personas es la genérica: no se importa
        for nro in ('100', '101', '102'):
            self.assertFalse(Employee.objects.get(employee_leg=nro).photo)
        self.assertEqual(inf.tablas['bd_SyeGral__Entidad'].avisos[
            'foto genérica (la misma imagen en varias personas): sin foto'], 3)
        self.assertIsNone(Employee.objects.get(employee_leg='102').hire_date)
        self.assertEqual(sorted(SocialWork.objects.values_list('name', flat=True)), ['OSDE', 'Swiss Medical'])

    def test_familia_formacion_casos(self):
        inf = self.importar()
        e = Employee.objects.get(employee_leg='320')
        hijo, conyuge = FamilyMember.objects.filter(employee=e).order_by('order')
        self.assertEqual((hijo.full_name, hijo.relationship, hijo.birth_date, hijo.document_type, hijo.document_number),
                         ('Pérez  Tomás', 'Hijo/a', dt.date(2012, 5, 5), 'DNI', '50111222'))
        self.assertEqual((hijo.alive, hijo.anses, hijo.in_health_plan), (True, True, False))
        self.assertEqual((conyuge.order, conyuge.relationship, conyuge.document_type, conyuge.in_health_plan),
                         (2, 'Cónyuge', '', True))
        t = inf.tablas['bd_RRHH__LegFamilia']
        self.assertEqual(t.salteadas['el legajo no existe en la tabla Legajo'], 1)
        self.assertEqual(t.salteadas['familiar repetido en otro legajo de la misma persona (reingreso)'], 1)
        idioma = EmployeeLanguage.objects.get(employee=e)
        self.assertEqual((idioma.language, idioma.speaks, idioma.writes), ('Inglés', True, False))
        self.assertEqual(EmployeeDegree.objects.get(employee=e).institution, 'ENET 1')
        self.assertEqual(EmployeeCertification.objects.get(employee=e).date, dt.date(2014, 6, 1))
        self.assertEqual(PositionHistory.objects.get().position, 'Técnico')
        # los dos legajos tienen un caso 1: el del legajo anterior se renumera
        casos = {c.number: c for c in EmployeeCase.objects.filter(employee=e)}
        self.assertEqual(sorted(casos), [1, 1001])
        self.assertEqual((casos[1].title, casos[1].is_open), ('Otro reclamo', True))
        self.assertEqual((casos[1001].title, casos[1001].is_open, casos[1001].closed_on), ('Reclamo', False, dt.date(2014, 2, 1)))
        anot = CaseEntry.objects.get()
        self.assertEqual((anot.case, anot.detail, anot.user), (casos[1001], 'Se habló', 'rrhh'))
        self.assertEqual(anot.date.astimezone(dt.timezone(dt.timedelta(hours=-3))).hour, 10)

    def test_novedades_comprobantes_licencias_viaticos(self):
        inf = self.importar()
        colores = dict(LeaveType.objects.values_list('code', 'color'))
        self.assertEqual(colores, {5: '#ff0000', 13: '', 30: '#0000ff'})
        e = Employee.objects.get(employee_leg='320')
        r2 = AttendanceRecord.objects.get(employee=e, date=dt.date(2014, 1, 2))
        self.assertEqual((r2.time_in, r2.time_out, r2.hours, r2.late_arrival, r2.working_day),
                         (dt.time(8, 15), dt.time(17, 0), '08:45', True, True))
        r3 = AttendanceRecord.objects.get(employee=e, date=dt.date(2014, 1, 3))   # dos filas el mismo día → una
        self.assertEqual((r3.leave_type.name, r3.absence, r3.comments), ('Vacaciones', True, 'Vacaciones de verano'))
        self.assertEqual((r3.time_in, r3.time_out, r3.hours), (None, None, ''))     # el 00:00 del sistema viejo es «sin hora»
        self.assertEqual(AttendanceRecord.objects.filter(employee=e).count(), 3)
        t = inf.tablas['bd_RRHH__NovedadesFichadas']
        self.assertEqual((t.creadas, t.usadas), (3, 1))
        self.assertEqual(t.avisos['código de novedad que no está en TipoLicencias (queda sin tipo)'], 1)
        # comprobantes: uno con novedad, uno suelto, uno vacío (salteado); en la carpeta del legajo actual
        c1 = AttendanceDocument.objects.get(employee=e, date=dt.date(2014, 1, 3))
        self.assertEqual((c1.record, c1.original_name, c1.file.name),
                         (r3, 'certificado.pdf', 'legajos/320/novedades/2014/2014-01-03-1.pdf'))
        suelto = AttendanceDocument.objects.get(employee=e, date=dt.date(2014, 2, 10))
        self.assertIsNone(suelto.record)
        self.assertEqual(suelto.file.name, 'legajos/320/novedades/2014/2014-02-10-1.jpg')
        t = inf.tablas['bd_RRHH__NovedadesAttachs']
        self.assertEqual(t.salteadas['archivo vacío (0 bytes)'], 1)
        self.assertEqual(t.avisos['comprobante sin novedad ese día (queda suelto, sin novedad asociada)'], 1)
        # licencias → certificados de ausencia
        enf, otro = AbsenceCertificate.objects.filter(employee=e).order_by('start_date')
        self.assertEqual((enf.reason, enf.start_date, enf.end_date), ('ENFERMEDAD', dt.date(2014, 3, 1), dt.date(2014, 3, 5)))
        self.assertEqual(enf.documents.get().file.name, 'legajos/320/licencias/1.pdf')
        self.assertEqual((otro.reason, otro.end_date), ('OTRO', dt.date(2014, 4, 1)))
        self.assertIn('Tipo: Vacaciones', otro.observations)
        self.assertIn('Horario: 09:00 a 12:00', otro.observations)
        self.assertFalse(otro.documents.exists())
        mudanza = AbsenceCertificate.objects.get(employee__employee_leg='370')
        self.assertEqual(mudanza.reason, 'MUDANZA')
        self.assertFalse(mudanza.documents.exists())      # el certificado de 1 byte no sirve
        self.assertEqual(inf.tablas['bd_RRHH__LegLicencias'].avisos[
            'certificado truncado en el sistema anterior (menos de 16 bytes): no se importa el archivo'], 1)
        # viáticos: las dos rendiciones del mismo lote se suman
        lote = ExpenseBatch.objects.get(number=1)
        self.assertEqual((lote.detail, lote.item_count, lote.total), ('Mayo', 2, Decimal('120.50')))
        rend = ExpenseReport.objects.get(batch=lote, employee=e)
        self.assertEqual((rend.amount, rend.date_from, rend.date_to, rend.detail),
                         (Decimal('120.50'), dt.date(2014, 4, 1), dt.date(2014, 4, 20), 'Viaje a Córdoba / Taxi'))
        self.assertEqual(ExpenseReport.objects.filter(employee=e).count(), 2)
        # la rendición de un lote que no está en ViaticosLote no se pierde: se crea el lote vacío
        huerfana = ExpenseReport.objects.get(batch__number=51)
        self.assertEqual((huerfana.employee.employee_leg, huerfana.amount), ('100', Decimal('7.25')))
        self.assertEqual(inf.tablas['bd_RRHH__ViaticosRendicion'].avisos['el lote no estaba en ViaticosLote: se creó vacío'], 1)

    def test_documentos_recibos_y_rutas_de_media(self):
        inf = self.importar()
        docs = {d.legacy_key: d for d in EmployeeDocument.objects.all()}
        self.assertEqual(docs.pop('100/1').document.name, 'legajos/100/documentos/1-alta-temprana.doc')   # «ole» → .doc
        self.assertEqual(sorted(docs), ['318/1', '318/2', '318/5', '318/5-2', '320/1'])
        self.assertEqual({d.employee.employee_leg for d in docs.values()}, {'320'})
        d1 = docs['318/1']
        self.assertEqual((d1.title, d1.doc_type, d1.document_date, d1.original_name),
                         ('DNI frente', 'DNI', dt.date(2010, 3, 1), 'DNI frente'))
        # todo en la carpeta del legajo actual; el legajo actual se ubica primero y el anterior choca → «-2»
        self.assertEqual(docs['320/1'].document.name, 'legajos/320/documentos/1-dni.pdf')
        self.assertEqual(d1.document.name, 'legajos/320/documentos/1-dni-2.pdf')
        self.assertEqual((docs['318/2'].title, docs['318/2'].document.name),
                         ('Alta Temprana', 'legajos/320/documentos/2-alta-temprana.tif'))   # sin convertir: queda TIFF
        self.assertEqual(docs['318/5'].document.name, 'legajos/320/documentos/5-dni.pdf')
        self.assertEqual(docs['318/5-2'].document.name, 'legajos/320/documentos/5-dni-2.pdf')
        self.assertEqual(inf.tablas['bd_RRHH__LegAttachs'].salteadas['archivo vacío (0 bytes)'], 1)
        self.assertEqual((self.media / 'legajos/320/documentos/1-dni-2.pdf').read_bytes(), PDF + b'dni')

        recibos = {p.label: (p.period, p.file.name) for p in PaySlip.objects.all()}
        self.assertEqual(recibos, {
            'Septiempre 2020': (dt.date(2020, 9, 1), 'legajos/320/recibos/2020/septiempre-2020.pdf'),
            'Sueldo Mayo 2021': (dt.date(2021, 5, 1), 'legajos/320/recibos/2021/sueldo-mayo-2021.pdf'),
            '03/2019': (dt.date(2019, 3, 1), 'legajos/320/recibos/2019/03-2019.pdf'),
            'Vacaciones': (None, 'legajos/320/recibos/sin-fecha/vacaciones.pdf'),
            'SAC 2020': (None, 'legajos/320/recibos/2020/sac-2020.pdf'),
        })
        t = inf.tablas['bd_RRHH__LegRecibos']
        self.assertEqual(t.salteadas['recibo repetido (misma liquidación y mismo archivo)'], 1)
        self.assertEqual(t.salteadas['archivo vacío (0 bytes)'], 1)
        self.assertEqual(inf.extra['recibos_periodo'], {'con mes y año': 3, 'sin fecha (carpeta sin-fecha)': 1,
                                                         'solo año (carpeta del año, período vacío)': 1})
        for nombre in self.archivos_media():
            self.assertTrue(nombre.startswith(('legajos/320/', 'legajos/100/')), nombre)

    def test_cuentas_del_informe_cuadran_con_el_manifiesto(self):
        inf = self.importar()
        for nombre, t in inf.tablas.items():
            with self.subTest(tabla=nombre):
                self.assertTrue(t.cuadra, t.como_dict())
                self.assertEqual(t.origen, t.manifiesto)
        # todas las tablas de la exportación aparecen en el informe
        self.assertEqual(set(inf.tablas), set(self.export.tablas))
        self.assertEqual(inf.tablas['ar_acceso__usuarios'].total_salteadas, 1)
        self.assertEqual(inf.tablas['bd_RRHH__TipoCarreras'].destino, 'no se migra')

    def _conteo(self):
        return {m.__name__: m.objects.count() for m in (Employee, EmploymentPeriod, EmployeeDocument, PaySlip,
                                                        AttendanceRecord, AttendanceDocument, FamilyMember,
                                                        AbsenceCertificate, ExpenseReport, CaseEntry, EmployeeCase,
                                                        LeaveType)}

    def test_idempotente(self):
        """Correr dos veces lo mismo no crea ni actualiza nada, ni toca los archivos ya ubicados."""
        self.importar()
        conteo = self._conteo()
        antes = {p: (self.media / p).stat().st_mtime_ns for p in self.archivos_media()}
        inf = self.importar()
        for nombre, t in inf.tablas.items():
            with self.subTest(tabla=nombre):
                self.assertEqual((t.creadas, t.actualizadas), (0, 0), t.como_dict())
        self.assertEqual(inf.extra['historial_de_ingresos (EmploymentPeriod)'],
                         {'creados': 0, 'actualizados': 0, 'sin_cambios': 3})
        self.assertEqual(conteo, self._conteo())
        self.assertEqual(antes, {p: (self.media / p).stat().st_mtime_ns for p in self.archivos_media()})
        a = inf.extra['archivos']
        self.assertEqual((a['enlazados (hard-link)'], a['copiados']), (0, 0))

    def test_reconoce_legajos_que_ya_estan_en_el_historial(self):
        # Después de migrar, la persona del 320 se va y vuelve a entrar en el sistema nuevo con el legajo 999:
        # el 320 queda en su historial. Volver a importar no duplica ni le pisa los datos actuales.
        self.importar()
        e = Employee.objects.get(employee_leg='320')
        e.is_active, e.termination_date = False, dt.date(2024, 1, 31)
        e.save()
        e.registrar_reingreso(dt.date(2025, 3, 1), employee_leg='999')
        conteo = self._conteo()
        inf = self.importar()
        self.assertEqual(conteo, self._conteo())
        e.refresh_from_db()
        self.assertEqual((e.employee_leg, e.hire_date, e.is_active), ('999', dt.date(2025, 3, 1), True))
        self.assertEqual(sorted(e.employment_history.values_list('employee_leg', flat=True)), ['318', '320'])
        t = inf.tablas['bd_RRHH__Legajo']
        self.assertEqual((t.creadas, t.actualizadas), (0, 0))
        self.assertEqual(t.avisos['la persona ya tiene un legajo más nuevo en el sistema nuevo: sus datos actuales no se tocan'], 1)
        self.assertEqual(EmployeeDocument.objects.filter(employee=e).count(), 5)
        self.assertEqual(EmployeeDocument.objects.count(), 6)

    def test_actualiza_lo_que_cambio_en_el_origen(self):
        self.importar()
        cn = sqlite3.connect(self.legado / 'legado.sqlite3')
        cn.execute("update bd_RRHH__Legajo set leg_emergencia = 'Otro contacto' where leg_nroleg = '320'")
        cn.execute("update bd_RRHH__Legajo set leg_motivo = 'Despido' where leg_nroleg = '318'")
        cn.commit()
        cn.close()
        inf = self.importar()
        t = inf.tablas['bd_RRHH__Legajo']
        self.assertEqual((t.creadas, t.actualizadas), (0, 1))
        self.assertEqual(dict(t.campos_actualizados), {'emergency_contact': 1})
        self.assertEqual(Employee.objects.get(employee_leg='320').emergency_contact, 'Otro contacto')
        self.assertEqual(inf.extra['historial_de_ingresos (EmploymentPeriod)']['actualizados'], 1)
        self.assertEqual(EmploymentPeriod.objects.get(employee_leg='318').termination_reason_rel.name, 'Despido')

    def test_simular_no_deja_nada(self):
        inf = self.importar(simular=True)
        self.assertGreater(inf.tablas['bd_RRHH__Legajo'].creadas, 0)
        self.assertGreater(inf.extra['archivos']['a enlazar o copiar (simulación)'], 0)
        for modelo in (Employee, EmploymentPeriod, EmployeeDocument, PaySlip, AttendanceRecord, AttendanceDocument,
                       LeaveType, TerminationReasonCatalog, SocialWork, ExpenseBatch):
            self.assertEqual(modelo.objects.count(), 0, modelo.__name__)
        self.assertEqual(self.archivos_media(), [])

    def test_sin_archivos(self):
        inf = self.importar(sin_archivos=True)
        self.assertEqual(Employee.objects.count(), 6)
        self.assertFalse(Employee.objects.get(employee_leg='320').photo)
        self.assertEqual((EmployeeDocument.objects.count(), PaySlip.objects.count(), AttendanceDocument.objects.count()),
                         (0, 0, 0))
        self.assertEqual(inf.tablas['bd_RRHH__LegRecibos'].salteadas['no se importan archivos (--sin-archivos)'], 7)
        self.assertEqual(self.archivos_media(), [])
        # y después la importación completa agrega lo que faltaba sin duplicar
        inf = self.importar()
        self.assertEqual(inf.tablas['bd_RRHH__Legajo'].creadas, 0)
        self.assertEqual(PaySlip.objects.count(), 5)

    def test_tiff_convertidos_y_cambio_de_tiff_a_pdf(self):
        self.importar()
        doc = EmployeeDocument.objects.get(legacy_key='318/2')
        self.assertTrue(doc.document.name.endswith('.tif'))
        # aparece la conversión: el documento pasa a PDF y el TIFF viejo se borra de media
        tif_rel = self.export.tablas['bd_RRHH__LegAttachs'][1]['lega_docbinario__archivo']
        conv = self.tmp / 'convertidos'
        pdf_rel = tif_rel[:-4] + '.pdf'
        (conv / pdf_rel).parent.mkdir(parents=True)
        (conv / pdf_rel).write_bytes(PDF + b'convertido')
        (conv / 'conversiones.json').write_text(json.dumps({tif_rel: pdf_rel}), encoding='utf-8')
        inf = self.importar(convertidos=conv)
        doc.refresh_from_db()
        self.assertEqual(doc.document.name, 'legajos/320/documentos/2-alta-temprana.pdf')
        self.assertEqual(inf.tablas['bd_RRHH__LegAttachs'].actualizadas, 1)
        self.assertFalse((self.media / 'legajos/320/documentos/2-alta-temprana.tif').exists())
        self.assertEqual(inf.extra['archivos']['TIFF convertidos a PDF'], 1)

    def test_reutiliza_archivos_de_una_corrida_interrumpida(self):
        # Un archivo quedó en disco (sin registro) y es igual al de origen: se usa en vez de crear «-2».
        destino = self.media / 'legajos/320/documentos/1-dni.pdf'
        destino.parent.mkdir(parents=True)
        destino.write_bytes(PDF + b'dni-nuevo')
        # Otro quedó con contenido distinto: no se pisa, se usa el nombre siguiente.
        otro = self.media / 'legajos/320/recibos/2019/03-2019.pdf'
        otro.parent.mkdir(parents=True)
        otro.write_bytes(b'otra cosa')
        self.importar()
        self.assertEqual(EmployeeDocument.objects.get(legacy_key='320/1').document.name, 'legajos/320/documentos/1-dni.pdf')
        self.assertEqual(PaySlip.objects.get(label='03/2019').file.name, 'legajos/320/recibos/2019/03-2019-2.pdf')
        self.assertEqual(otro.read_bytes(), b'otra cosa')

    def test_copia_si_no_se_puede_enlazar_y_no_toca_la_exportacion(self):
        antes = {p: p.stat().st_mtime_ns for p in self.legado.rglob('*')}
        with mock.patch('employees.legado.archivos.os.link', side_effect=OSError('otro disco')):
            inf = self.importar()
        a = inf.extra['archivos']
        self.assertEqual(a['enlazados (hard-link)'], 0)
        self.assertGreater(a['copiados'], 0)
        self.assertEqual(antes, {p: p.stat().st_mtime_ns for p in self.legado.rglob('*')})
        self.assertFalse(any(p.name.endswith('.tmp') for p in self.media.rglob('*')))

    def test_no_pisa_una_foto_cargada_en_el_sistema_nuevo(self):
        self.importar()
        Employee.objects.filter(employee_leg='320').update(photo='employees/photos/nueva.jpg')
        inf = self.importar()
        self.assertEqual(Employee.objects.get(employee_leg='320').photo.name, 'employees/photos/nueva.jpg')
        self.assertEqual(inf.tablas['bd_SyeGral__Entidad'].avisos[
            'ya tiene otra foto cargada en el sistema nuevo: no se reemplaza'], 1)
        # una foto subida desde el formulario queda en la carpeta del legajo con el sufijo del almacenamiento: tampoco se pisa
        subida = self.media / 'legajos/320/foto_Ab12Cd3.jpg'
        subida.write_bytes(JPG + b'subida-a-mano')
        Employee.objects.filter(employee_leg='320').update(photo='legajos/320/foto_Ab12Cd3.jpg')
        inf = self.importar()
        self.assertEqual(Employee.objects.get(employee_leg='320').photo.name, 'legajos/320/foto_Ab12Cd3.jpg')
        self.assertTrue(subida.is_file())
        self.assertEqual(inf.tablas['bd_SyeGral__Entidad'].avisos[
            'ya tiene otra foto cargada en el sistema nuevo: no se reemplaza'], 1)

    def test_comando(self):
        """El comando importar_sistema_anterior: primero simulando (con informe JSON) y después de verdad."""
        salida = io.StringIO()
        call_command('importar_sistema_anterior', str(self.legado), '--simular', stdout=salida)
        texto = salida.getvalue()
        self.assertIn('Simulación terminada', texto)
        self.assertIn('bd_RRHH__LegRecibos', texto)
        self.assertIn('Reingresos unificados: 297←112, 320←318, 370←315', texto)
        informes = list((self.media.parent / 'informes').glob('sistema-anterior-*-simulacion.json'))
        self.assertEqual(len(informes), 1)
        datos = json.loads(informes[0].read_text(encoding='utf-8'))
        self.assertTrue(datos['simulacion'])
        self.assertEqual(datos['tablas']['bd_RRHH__Legajo']['creadas'], 6)
        self.assertEqual(len(datos['reingresos_unificados']), 3)
        self.assertEqual(Employee.objects.count(), 0)
        # de verdad
        salida = io.StringIO()
        call_command('importar_sistema_anterior', str(self.legado), stdout=salida)
        self.assertIn('Importación terminada', salida.getvalue())
        self.assertEqual(Employee.objects.count(), 6)


# ======================================================================================== conversión TIFF → PDF
@unittest.skipUnless(HAY_IMG2PDF, 'img2pdf no está instalado (solo hace falta en la PC)')
class PrepararLegadoTests(TestCase):
    """deploy/preparar_legado.py: pasa los TIFF a PDF sin modificar la exportación, informa los que no pudo y no rehace lo ya hecho.
    Se saltea si img2pdf no está instalado (solo hace falta en la PC).
    """
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='legado-tif-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _tiff(self, paginas):
        buf = io.BytesIO()
        imgs = [Image.new('RGB', (40, 30), (i * 60, 100, 200)) for i in range(paginas)]
        imgs[0].save(buf, format='TIFF', compression='tiff_lzw', save_all=True, append_images=imgs[1:])
        return buf.getvalue()

    def test_convierte_sin_tocar_la_exportacion(self):
        import importlib.util
        ruta = Path(__file__).resolve().parent.parent / 'deploy' / 'preparar_legado.py'
        spec = importlib.util.spec_from_file_location('preparar_legado', ruta)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        e = Exportacion(self.tmp / 'legado')
        tif3 = e.archivo('bd_RRHH__LegAttachs', self._tiff(3), 'tif')[0]
        tif1 = e.archivo('bd_RRHH__LegRecibos', self._tiff(1), 'tif')[0]
        roto = e.archivo('bd_RRHH__NovedadesAttachs', b'II*\x00 roto', 'tif')[0]
        e.fila('bd_RRHH__Legajo', leg_nroleg='1')
        legado = e.escribir()
        antes = {p: p.stat().st_mtime_ns for p in legado.rglob('*')}
        salida = self.tmp / 'convertidos'
        with mock.patch('sys.stdout', new_callable=io.StringIO):
            mod.main([str(legado), '--salida', str(salida), '--procesos', '1'])
        self.assertEqual(antes, {p: p.stat().st_mtime_ns for p in legado.rglob('*')})
        mapa = json.loads((salida / 'conversiones.json').read_text(encoding='utf-8'))
        self.assertEqual(set(mapa), {tif3, tif1})
        pdf = (salida / mapa[tif3]).read_bytes()
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertEqual(len(mod._PAGINA.findall(pdf)), 3)
        errores = json.loads((salida / 'conversiones-errores.json').read_text(encoding='utf-8'))
        self.assertEqual(list(errores), [roto])
        # segunda corrida: no rehace nada
        mtime = (salida / mapa[tif3]).stat().st_mtime_ns
        with mock.patch('sys.stdout', new_callable=io.StringIO):
            mod.main([str(legado), '--salida', str(salida), '--procesos', '1'])
        self.assertEqual(mtime, (salida / mapa[tif3]).stat().st_mtime_ns)
        resumen = json.loads((salida / 'conversiones-resumen.json').read_text(encoding='utf-8'))
        self.assertEqual((resumen['ya_estaba'], resumen['convertido'], resumen['error']), (2, 0, 1))
