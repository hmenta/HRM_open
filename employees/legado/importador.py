"""Importación completa del sistema anterior (bd_RRHH + bd_SyeGral) al RRHH nuevo. Ver el contrato de la migración.

Idempotente: cada registro se busca por su clave (nro de legajo, legacy_key, (legajo, fecha), (legajo, liquidación), nro de
lote...) y solo se escribe si cambió algo. Todo corre en una transacción: si algo falla no queda nada a medias en la base
(los archivos ya ubicados se reutilizan en la corrida siguiente). Con simular=True la transacción se deshace al final y no se
escribe nada en disco.

Orden de los pasos (cada uno es un método del Importador, todos dentro de la misma transacción):
  catálogos → legajos (+ historial de ingresos) → grupo familiar → formación → casos → documentos → recibos → tipos de
  novedad → novedades → comprobantes → licencias → viáticos → resto de las tablas (solo para el informe).
Los legajos van primero porque todo lo demás cuelga de ellos (self.legajos: nro de legajo → Employee).

Convenciones del código:
  R / S           prefijos de las tablas de la exportación: bd_RRHH__ y bd_SyeGral__.
  `t`             la `Tabla` del informe de la tabla de origen que se está procesando (cuenta creadas, salteadas, avisos).
  _sincronizar    patrón común: se arma la lista de lo deseado [(clave, campos)] y se crea/actualiza solo lo que difiere.
  legacy_data     lo que no tiene campo propio en el sistema nuevo se guarda crudo en un JSON del registro, para no perderlo.
Cuando hay un dato dudoso se importa igual y se deja un aviso en el informe; solo se saltea lo que no se puede guardar.
"""
import datetime as dt
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from ..models import (AbsenceCertificate, AbsenceCertificateDocument, AttendanceDocument, AttendanceRecord, CaseEntry,
                      CompanySettings, Employee, EmployeeCase, EmployeeCertification, EmployeeDegree, EmployeeDocument,
                      EmployeeLanguage, EmploymentPeriod, ExpenseBatch, ExpenseReport, FamilyMember, LeaveType, PaySlip,
                      PositionHistory, SocialWork, TerminationReasonCatalog, ruta_legajo)
from . import normalizar as N
from .archivos import Archivos
from .fuente import Fuente
from .informe import Informe, Tabla

R = 'bd_RRHH__'
S = 'bd_SyeGral__'

# Columnas del legajo que tienen un campo propio (el resto va a legacy_data con su nombre original).
_LEGAJO_MAPEADAS = {
    'leg_nroleg', 'ent_codent', 'tpue_id', 'leg_fecingr', 'leg_CUIL', 'leg_nrocta', 'leg_regconductor', 'leg_tiporeg',
    'leg_artfapto', 'leg_gruposangre', 'leg_factor', 'leg_obsmedicas', 'leg_benefapellido', 'leg_benefnombre',
    'leg_beneffecnac', 'leg_benefnrodoc', 'leg_emergencia', 'leg_ultnivestudio', 'leg_estfinalizado', 'leg_estencurso',
    'leg_fecegre', 'leg_motivo', 'leg_sueldobruto', 'leg_banco', 'leg_cbu', 'leg_prepaga', 'leg_prepagaplan', 'leg_tipocta',
}
# Ídem para las tablas de SyeGral (entidad, persona, domicilio) que se vuelcan en el legajo.
_ENTIDAD_MAPEADAS = {'ent_codent', 'ent_apellido', 'ent_nombre', 'ent_imagen__archivo', 'ent_imagen__bytes', 'ent_imagen__tipo'}
_PERSONA_MAPEADAS = {'ent_codent', 'entp_sexo', 'entp_fecnac', 'testc_codestc', 'entp_paisnac'}
_DOMICILIO_MAPEADAS = {'ent_codent', 'entd_calle', 'entd_altura', 'entd_piso', 'entd_dpto', 'entd_localidad', 'entd_codpos'}

# Motivos de LegLicencias → AbsenceCertificate.reason
# Código del motivo en el sistema viejo → motivo del certificado nuevo. Los que no están acá quedan como 'OTRO'.
_MOTIVO_LICENCIA = {5: 'ENFERMEDAD', 13: 'MUDANZA', 2: 'ESTUDIO', 24: 'FAMILIAR'}

# Fotos: formatos que el navegador muestra
_FORMATOS_FOTO = {'jpg', 'png', 'gif', 'bmp', 'webp'}
# Si el mismo archivo de foto lo usan tantas personas o más, es la imagen genérica del sistema viejo.
FOTO_GENERICA_DESDE = 3

# Tablas que no se migran a propósito (con el motivo que aparece en el informe).
_SIN_DESTINO = {
    R + 'ART': 'catálogo de ART sin uso en el legajo (no hay dónde cargarlo)',
    R + 'TipoCarreras': 'catálogo sin uso (ninguna tabla lo referencia)',
    S + 'TipoPer': 'catálogo de tipos de entidad (todas son personas)',
}


def _vacio(v):
    """True si es None o un texto en blanco."""
    return v is None or (isinstance(v, str) and v.strip() == '')


def _limpio(fila, excluir):
    """Columnas de la fila que no se mapearon y tienen valor (para legacy_data)."""
    res = {}
    for k, v in fila.items():
        if k == '__fila' or k in excluir or _vacio(v):
            continue
        res[k] = v.strip() if isinstance(v, str) else v
    return res


def _igual(actual, nuevo):
    """Compara el valor de un campo del modelo con el nuevo. Para archivos compara el nombre (FieldFile vs. texto)."""
    if hasattr(actual, 'storage') and hasattr(actual, 'name'):   # FieldFile
        actual = actual.name or ''
        nuevo = nuevo or ''
    return actual == nuevo


def _hora_o_nada(valor):
    """Hora de entrada/salida de una novedad; 00:00 es «sin hora» en el sistema viejo."""
    h = N.hora(valor)
    return None if h is None or h == dt.time(0, 0) else h


def _orden_legajo(nro):
    """Clave para ordenar números de legajo: los numéricos por valor y primero; los que no son número, después y como texto."""
    n = N.entero(nro)
    return (0, n, '') if n is not None else (1, 0, str(nro))


class Importador:
    """Corre la importación completa y devuelve el `Informe`.

    Parámetros: carpeta (la exportación), convertidos (carpeta con los TIFF pasados a PDF), simular (deshace todo al final),
    sin_archivos (solo datos), media_root (destino de los archivos; por defecto settings.MEDIA_ROOT) y log (función para mostrar avance).
    """
    def __init__(self, carpeta, convertidos=None, simular=False, sin_archivos=False, media_root=None, log=None):
        self.carpeta = Path(carpeta)
        self.convertidos = Path(convertidos) if convertidos else None
        self.simular = simular
        self.sin_archivos = sin_archivos
        self.media_root = Path(media_root or settings.MEDIA_ROOT)
        self.log = log or (lambda *a, **k: None)
        self.informe = Informe()
        self.legajos = {}            # nro de legajo -> Employee
        self.fuente = None
        self.archivos = None

    # ================================================================== principal
    def correr(self):
        """Ejecuta todos los pasos en una sola transacción y devuelve el informe.

        En simulación se hace rollback al final. Si no, los archivos reemplazados se borran recién cuando la transacción se
        confirma (on_commit), para que un fallo no deje registros apuntando a archivos ya borrados.
        """
        self.fuente = Fuente(self.carpeta)
        self.archivos = Archivos(self.fuente, self.media_root, self.convertidos, simular=self.simular)
        self.informe.extra.update({
            'simulacion': self.simular,
            'sin_archivos': self.sin_archivos,
            'legado': str(self.fuente.carpeta),
            'convertidos': str(self.convertidos) if self.convertidos else None,
            'media_root': str(self.media_root),
            'manifiesto': bool(self.fuente.manifiesto),
            'exportado': (self.fuente.manifiesto or {}).get('exportado'),
        })
        if not self.fuente.manifiesto:
            self.log('Aviso: la exportación no tiene manifiesto.json (¿todavía se está escribiendo?).')
        if not self.convertidos:
            n_tif = self._contar_tif()
            if n_tif:
                self.log(f'Aviso: hay {n_tif} archivos TIFF y no se indicó --convertidos: se guardan como TIFF '
                         '(correr deploy/preparar_legado.py en la PC para pasarlos a PDF).')
        try:
            with transaction.atomic():
                self._reservar_archivos_existentes()
                for titulo, paso in (
                    ('Catálogos', self._catalogos),
                    ('Legajos', self._legajos),
                    ('Grupo familiar', self._familia),
                    ('Idiomas, títulos, certificaciones y puestos', self._formacion),
                    ('Casos', self._casos),
                    ('Documentos', self._documentos),
                    ('Recibos', self._recibos),
                    ('Tipos de novedad', self._tipos_novedad),
                    ('Novedades de asistencia', self._novedades),
                    ('Comprobantes de novedades', self._comprobantes),
                    ('Licencias', self._licencias),
                    ('Viáticos', self._viaticos),
                    ('Resto de las tablas', self._resto),
                ):
                    t0 = time.time()
                    paso()
                    self.log(f'  {titulo}: {time.time() - t0:.1f} s')
                if self.simular:
                    transaction.set_rollback(True)
                else:
                    transaction.on_commit(self._despues_de_confirmar)
        finally:
            self.fuente.cerrar()
        self.informe.extra['archivos'] = self.archivos.resumen()
        self.informe.terminar()
        return self.informe

    def _contar_tif(self):
        """Cuántos archivos TIFF hay en la exportación (para avisar si falta --convertidos)."""
        n = 0
        for tabla, col in ((R + 'LegAttachs', 'lega_docbinario'), (R + 'LegRecibos', 'legr_recibo'),
                           (R + 'NovedadesAttachs', 'nova_docbinario')):
            if self.fuente.existe(tabla) and f'{col}__tipo' in self.fuente.columnas(tabla):
                n += self.fuente.cn.execute(f'select count(*) from "{tabla}" where "{col}__tipo" = \'tif\'').fetchone()[0]
        return n

    def _tabla(self, nombre, destino):
        """La `Tabla` del informe para una tabla de origen, con su cantidad de filas y la del manifiesto."""
        return self.informe.tabla(nombre, destino, origen=self.fuente.contar(nombre),
                                  manifiesto=self.fuente.filas_manifiesto(nombre))

    @staticmethod
    def _nombres_en_uso():
        """Nombres de archivo (relativos a MEDIA_ROOT) que hoy usan registros de la base."""
        nombres = set()
        for modelo, campo in ((EmployeeDocument, 'document'), (PaySlip, 'file'), (AttendanceDocument, 'file'),
                              (AbsenceCertificateDocument, 'file'), (Employee, 'photo'), (CompanySettings, 'logo')):
            nombres.update(n for n in modelo.objects.values_list(campo, flat=True) if n)
        return nombres

    def _reservar_archivos_existentes(self):
        """Avisa a `Archivos` qué nombres ya están ocupados, para no pisarlos ni repetirlos."""
        self.archivos.reservar(self._nombres_en_uso())

    def _despues_de_confirmar(self):
        """Se ejecuta al confirmar la transacción: borra los archivos que quedaron reemplazados y ya nadie usa."""
        self.archivos.borrar_reemplazados(self._nombres_en_uso())

    def _sincronizar(self, t, modelo, existentes, deseados):
        """Crea lo que falta y actualiza lo que cambió, en bloque (bulk_create / bulk_update).

        `existentes` es {clave: objeto} de lo que ya hay en la base; se completa con los creados y se devuelve.
        `deseados` es [(clave, campos)]. Cuenta cada resultado en `t` (creada / actualizada / sin cambios).
        """
        nuevos, cambiados, campos_cambiados = [], [], set()
        for clave, campos in deseados:
            obj = existentes.get(clave)
            if obj is None:
                obj = modelo(**campos)
                nuevos.append(obj)
                existentes[clave] = obj
                t.resultado(True, None)
                continue
            cambios = []
            for k, v in campos.items():
                if not _igual(getattr(obj, k), v):
                    setattr(obj, k, v)
                    cambios.append(k)
            if cambios:
                cambiados.append(obj)
                campos_cambiados.update(cambios)
            t.resultado(False, cambios)
        if nuevos:
            modelo.objects.bulk_create(nuevos, batch_size=500)
            if any(o.pk is None for o in nuevos):      # base sin RETURNING: recargar las claves
                raise RuntimeError('La base no devolvió los ids de bulk_create (SQLite < 3.35?).')
        if cambiados:
            modelo.objects.bulk_update(cambiados, sorted(campos_cambiados), batch_size=500)
        return existentes

    @staticmethod
    def _nro(fila):
        """Número de legajo de una fila (texto, o None)."""
        return N.texto(fila.get('leg_nroleg'))

    def _legajo(self, t, fila, campo='leg_nroleg'):
        """Employee del legajo al que apunta la fila; si no existe, la saltea en `t` y devuelve None."""
        nro = N.texto(fila.get(campo))
        emp = self.legajos.get(nro) if nro else None
        if emp is None:
            t.saltear('el legajo no existe en la tabla Legajo', nro)
        return emp

    # ================================================================== catálogos
    def _catalogos(self):
        """Carga en self.cat los catálogos chicos (parentescos, países, bancos...) como {id: nombre} para traducir ids a texto, y crea las obras sociales."""
        f = self.fuente
        cat = {}
        for clave, tabla, k, v in (
            ('parentesco', R + 'TipoParentesco', 'tparen_id', 'tparen_parentesco'),
            ('tipo_doc', S + 'TipoDocumento', 'TDoc_Id', 'TDoc_descrip'),
            ('idioma', S + 'TipoIdioma', 'tidio_id', 'tidio_idioma'),
            ('titulo', R + 'TipoTitulos', 'ttit_id', 'ttit_titulo'),
            ('certificacion', R + 'TipoCertificaciones', 'tcert_id', 'tcert_certificacion'),
            ('puesto', R + 'TipoPuestos', 'tpue_id', 'tpue_descrip'),
            ('tipo_adjunto', R + 'TipoDocAttachs', 'tdoca_id', 'tdoca_descrip'),
            ('estado_civil', S + 'TipoEstadoCivil', 'TEciv_Id', 'TEciv_descrip'),
            ('pais', S + 'Pais', 'Pais_Id', 'Pais_descrip'),
            ('tipo_tel', S + 'TipoTel', 'TTel_Id', 'TTel_descrip'),
            ('tipo_mail', S + 'TipoMail', 'TMail_Id', 'TMail_descrip'),
            ('tipo_dom', S + 'TipoDomicilio', 'TDom_Id', 'TDom_descrip'),
            ('banco', R + 'Bancos', 'ban_id', 'ban_banco'),
            ('licencia', R + 'TipoLicencias', 'tlic_motivoid', 'tlic_motivo'),
        ):
            cat[clave] = f.catalogo(tabla, k, v)
            if tabla != R + 'TipoLicencias' and f.existe(tabla):   # TipoLicencias tiene su propio destino (LeaveType)
                t = self._tabla(tabla, 'catálogo (búsqueda)')
                t.usadas = t.origen
        self.cat = cat

        # Obras sociales → catálogo SocialWork (el legajo no dice a cuál pertenece cada uno).
        t = self._tabla(R + 'ObraSociales', 'SocialWork (catálogo)')
        existentes = {s.name.lower(): s for s in SocialWork.objects.all()}
        for fila in f.filas(R + 'ObraSociales'):
            nombre = N.texto_o_vacio(fila.get('obso_descripcion'), 100) or N.texto_o_vacio(fila.get('obso_nrosigla'), 100)
            if not nombre:
                t.saltear('sin nombre')
                continue
            if nombre.lower() in existentes:
                t.resultado(False, None)
                continue
            existentes[nombre.lower()] = SocialWork.objects.create(name=nombre)
            t.resultado(True, None)

    def _nombre_catalogo(self, clave, valor):
        """Nombre de un valor de catálogo; '' si es 0, vacío, no existe o es «N/A»."""
        if valor is None or N.entero(valor) == 0 or str(valor).strip() in ('', '0'):
            return ''
        nombre = self.cat[clave].get(str(valor).strip(), '')
        if nombre.upper() in ('N/A', 'NA', '-'):
            return ''
        return nombre

    # ================================================================== legajos
    def _legajos(self):
        """Un Employee por PERSONA: los legajos viejos con el mismo DNI o CUIL (reingresos) se unifican en el más reciente
        y los anteriores pasan al historial de ingresos (EmploymentPeriod)."""
        f = self.fuente
        t = self._tabla(R + 'Legajo', 'Employee (+ historial de ingresos)')
        t_ent = self._tabla(S + 'Entidad', 'Employee (nombre, foto)')
        t_per = self._tabla(S + 'EntPersona', 'Employee (datos personales)')
        t_doc = self._tabla(S + 'EntDocumento', 'Employee.dni')
        t_dom = self._tabla(S + 'EntDomicilio', 'Employee (domicilio)')
        t_mail = self._tabla(S + 'EntMail', 'Employee.email')
        t_tel = self._tabla(S + 'EntTelefono', 'Employee (teléfonos)')
        t_tipoent = self._tabla(S + 'EntTipoEnt', 'verificación entidad ↔ legajo')

        def por_ent(tabla):
            res = defaultdict(list)
            for fila in f.filas(tabla):
                res[N.texto(fila.get('ent_codent'))].append(fila)
            return res

        fuentes = {
            'entidades': {N.texto(x['ent_codent']): x for x in f.filas(S + 'Entidad')},
            'personas': {N.texto(x['ent_codent']): x for x in f.filas(S + 'EntPersona')},
            'documentos': por_ent(S + 'EntDocumento'), 'domicilios': por_ent(S + 'EntDomicilio'),
            'telefonos': por_ent(S + 'EntTelefono'),
        }
        mails, tipoent = por_ent(S + 'EntMail'), por_ent(S + 'EntTipoEnt')
        # Foto genérica: el mismo archivo en FOTO_GENERICA_DESDE personas o más.
        fuentes['usos_foto'] = Counter(N.texto(x.get('ent_imagen__archivo')) for x in fuentes['entidades'].values()
                                       if x.get('ent_imagen__archivo'))
        self.motivos = {m.name: m for m in TerminationReasonCatalog.objects.all()}
        self.motivos_texto, self.motivos_dudosos = Counter(), Counter()

        # --- 1) un plan por fila de Legajo
        planes = {}
        for fila in sorted(f.filas(R + 'Legajo'), key=lambda x: (_orden_legajo(N.texto(x.get('leg_nroleg'))), x['__fila'])):
            nro = N.texto(fila.get('leg_nroleg'))
            if not nro:
                t.saltear('sin número de legajo', f'fila {fila["__fila"]}')
                continue
            if nro in planes:
                t.saltear('número de legajo repetido', nro)
                continue
            planes[nro] = self._plan_legajo(t, t_ent, nro, fila, fuentes)
            for te in tipoent.get(planes[nro]['cod'], []):
                externo = N.texto(te.get('entte_codexterno'))
                if externo and externo != nro:
                    t_tipoent.avisar('EntTipoEnt apunta a otro número de legajo', f'{nro}≠{externo}')

        # --- 2) agrupar por persona (DNI o CUIL en dígitos) y ordenar cada grupo del ingreso más viejo al más reciente
        grupos = self._agrupar(planes)
        self.rango = {}
        for grupo in grupos:
            for i, nro in enumerate(reversed(grupo)):
                self.rango[nro] = i              # 0 = legajo actual de la persona

        # --- 3) a qué Employee de la base corresponde cada grupo (por nro de legajo, historial, DNI o CUIL)
        todos = list(Employee.objects.all())
        por_leg = {e.employee_leg: e for e in todos if e.employee_leg}
        por_periodo = {p.employee_leg: p.employee for p in EmploymentPeriod.objects.select_related('employee')
                       if p.employee_leg}
        por_dni = {e.dni: e for e in todos if e.dni}
        por_cuil = {e.cuil: e for e in todos if e.cuil}
        reclamados = set()
        datos = []          # (grupo, emp existente o None, campos, legacy, foto, congelado)
        for grupo in grupos:
            actual = grupo[-1]
            campos, legacy, foto = self._unificar(t, grupo, planes)
            emp = (next((por_leg[n] for n in reversed(grupo) if n in por_leg), None)
                   or next((por_periodo[n] for n in reversed(grupo) if n in por_periodo), None))
            if emp is None and campos['dni'] in por_dni:
                emp = por_dni[campos['dni']]
                t.avisar('se unió con un legajo ya cargado con el mismo DNI', f'{actual}→{emp.employee_leg}')
            if emp is None and campos['cuil'] in por_cuil:
                emp = por_cuil[campos['cuil']]
                t.avisar('se unió con un legajo ya cargado con el mismo CUIL', f'{actual}→{emp.employee_leg}')
            if emp is not None and emp.pk in reclamados:
                for n in grupo:
                    t.saltear('choca con otra persona ya importada (mismo legajo, DNI o CUIL)', n)
                continue
            congelado = False
            if emp is not None:
                reclamados.add(emp.pk)
                for n in grupo[:-1]:
                    if n in por_leg and por_leg[n].pk != emp.pk:
                        t.avisar('un legajo anterior quedó importado como persona aparte: revisar', n)
                # La persona ya tiene en el sistema nuevo un legajo que no es de este grupo (reingreso registrado después
                # de migrar, o legajo cargado a mano): no se tocan sus datos actuales, solo se completan historial e hijos.
                congelado = bool(emp.employee_leg) and emp.employee_leg not in grupo
            datos.append((grupo, emp, campos, legacy, foto, congelado))

        # --- 4) correos: uno por persona; el mismo correo en dos personas → queda en la del ingreso más reciente
        procesadas = set()
        for grupo, emp, campos, legacy, foto, congelado in datos:
            correos, invalidos = [], []
            cods = []
            for n in reversed(grupo):
                if planes[n]['cod'] not in cods:
                    cods.append(planes[n]['cod'])
            for i, cod in enumerate(cods):
                if cod in procesadas:
                    continue
                procesadas.add(cod)
                for m in sorted(mails.get(cod, []), key=lambda d: (not N.booleano(d.get('entm_predeterminado')), d['__fila'])):
                    c = (N.texto(m.get('entm_mail')) or '').lower()
                    if not c:
                        t_mail.saltear('correo vacío', grupo[-1])
                    elif c in correos or c in invalidos:
                        if i > 0:
                            t_mail.saltear('correo repetido por reingreso: queda el del legajo actual', '/'.join(grupo))
                        else:
                            t_mail.saltear('correo repetido en la misma persona', grupo[-1])
                    else:
                        try:
                            validate_email(c)
                            correos.append(c)
                        except ValidationError:
                            invalidos.append(c)
                            t_mail.saltear('correo con formato inválido (queda en legacy_data)', grupo[-1])
            if invalidos:
                legacy['entm_mail_invalido'] = invalidos if len(invalidos) > 1 else invalidos[0]
            campos['email'] = correos[0][:254] if correos else None
            if len(correos) > 1:
                legacy['EntMail_otros'] = correos[1:]
                t_mail.usadas += len(correos) - 1
            if correos:
                t_mail.usadas += 1
            if congelado:
                campos['email'] = emp.email or None
        dueno = {}
        for grupo, emp, campos, legacy, foto, congelado in datos:
            c = campos['email']
            if c:
                clave = (campos['hire_date'] or dt.date.min, _orden_legajo(grupo[-1]))
                if c not in dueno or clave > dueno[c][0]:
                    dueno[c] = (clave, grupo[-1])
        for grupo, emp, campos, legacy, foto, congelado in datos:
            c = campos['email']
            if c and dueno[c][1] != grupo[-1] and not congelado:
                legacy['correo_en_otro_legajo'] = {'correo': c, 'queda_en_legajo': dueno[c][1]}
                campos['email'] = None
                t_mail.usadas -= 1
                t_mail.saltear('el mismo correo en dos personas distintas: queda en el legajo más reciente (anotado en '
                               'legacy_data)', f'{grupo[-1]}→{dueno[c][1]}')

        # --- 5) valores únicos (DNI, CUIL, correo) que ya tiene OTRO legajo de la base cargado a mano: no se pisan
        mios = {emp.pk for _g, emp, *_ in datos if emp is not None}
        ajenos = {campo: {getattr(e, campo): e.employee_leg for e in todos if getattr(e, campo) and e.pk not in mios}
                  for campo in ('dni', 'cuil', 'email')}
        for grupo, emp, campos, legacy, foto, congelado in datos:
            for campo in ('dni', 'cuil', 'email'):
                v = campos[campo]
                if v and v in ajenos[campo] and not congelado:
                    legacy[f'{campo}_en_otro_legajo'] = {'valor': v, 'legajo': ajenos[campo][v]}
                    campos[campo] = None
                    t.avisar(f'{campo} que ya usa otro legajo cargado a mano (queda en legacy_data)', grupo[-1])
                    if campo == 'email':
                        t_mail.usadas -= 1
                        t_mail.saltear('el correo ya lo usa otro legajo cargado a mano (queda en legacy_data)', grupo[-1])

        # Los valores únicos que cambian se vacían antes, para que no choquen si dos legajos los intercambian.
        cambian = defaultdict(set)
        for grupo, emp, campos, legacy, foto, congelado in datos:
            if emp is None or congelado:
                continue
            for campo in ('dni', 'cuil', 'email', 'employee_leg'):
                nuevo = grupo[-1] if campo == 'employee_leg' else campos[campo]
                if (getattr(emp, campo) or None) != nuevo:
                    cambian[campo].add(emp.pk)
        for campo, pks in cambian.items():
            Employee.objects.filter(pk__in=pks).update(**{campo: None})
            for _g, emp, *_ in datos:
                if emp is not None and emp.pk in pks:
                    setattr(emp, campo, None)

        # --- 6) guardar personas e historial de ingresos
        t_hist = Tabla('historial', 'EmploymentPeriod')
        existentes_hist = {(p.employee_id, p.employee_leg): p for p in EmploymentPeriod.objects.all()}
        hist_deseados = []
        unificados = []
        for grupo, emp, campos, legacy, foto, congelado in datos:
            actual = grupo[-1]
            creado = emp is None
            if congelado:
                t.resultado(False, None)
                t.avisar('la persona ya tiene un legajo más nuevo en el sistema nuevo: sus datos actuales no se tocan',
                         f'{"/".join(grupo)}→{emp.employee_leg}')
                foto = None
            if creado:
                emp = Employee(employee_leg=actual)
            if foto:
                carpeta = ruta_legajo(Employee(employee_leg=actual))
                previa = emp.photo.name if (emp.photo and emp.photo.name) else ''
                # Solo se reemplaza una foto puesta por el importador (foto.jpg, foto-2.jpg...). Una subida desde el formulario
                # también queda en la carpeta del legajo pero con otro nombre (foto_Ab12Cd3.jpg, retrato.png...): esa no se toca.
                if previa and not re.fullmatch(re.escape(carpeta) + r'/foto(-\d+)?\.[a-z0-9]+', previa):
                    t_ent.avisar('ya tiene otra foto cargada en el sistema nuevo: no se reemplaza', actual)
                else:
                    nombre = self.archivos.ubicar(previa, carpeta, 'foto', foto[0], foto[1])
                    if nombre is None:
                        t_ent.avisar('la foto no está en la exportación', actual)
                    else:
                        campos['photo'] = nombre
            campos['legacy_data'] = legacy
            if not creado and hasattr(emp, 'puesto_asignado'):
                campos.pop('position', None)      # ya se le eligió el puesto en el sistema nuevo
            if not congelado:
                forzados = [c for c, pks in cambian.items() if not creado and emp.pk in pks]
                cambios = list(forzados)
                for k, v in campos.items():
                    if not _igual(getattr(emp, k), v):
                        setattr(emp, k, v)
                        if k not in cambios:
                            cambios.append(k)
                if creado or cambios:
                    emp.save()
                t.resultado(creado, cambios)
            for n in grupo:
                self.legajos[n] = emp
            # legajos anteriores → historial
            for n in grupo[:-1]:
                t.usadas += 1
                hist_deseados.append(((emp.pk, n), self._periodo(t, emp, n, planes[n], planes[actual])))
            if len(grupo) > 1:
                sin_fecha = [n for n in grupo if planes[n]['campos']['hire_date'] is None]
                nombres = {N.clave_texto(f"{planes[n]['campos']['last_name']} {planes[n]['campos']['first_name']}")
                           for n in grupo}
                unificados.append({'legajo_actual': actual, 'anteriores': grupo[:-1],
                                   'nombre_distinto': len(nombres) > 1, 'sin_fecha_de_ingreso': sin_fecha})
                t.avisar('reingreso: legajos unificados en una persona', '/'.join(grupo))
        self._sincronizar(t_hist, EmploymentPeriod, existentes_hist, hist_deseados)
        self.informe.extra['reingresos_unificados'] = unificados
        self.informe.extra['historial_de_ingresos (EmploymentPeriod)'] = {
            'creados': t_hist.creadas, 'actualizados': t_hist.actualizadas, 'sin_cambios': t_hist.sin_cambios}
        self.informe.extra['motivos_de_baja'] = dict(self.motivos_texto.most_common())
        self.informe.extra['motivos_de_baja_dudosos (quedan como Otro)'] = dict(self.motivos_dudosos.most_common())

        # --- 7) cuentas de las tablas de SyeGral volcadas en el legajo
        ents_usadas = {planes[n]['cod'] for n in self.legajos}

        def contar(tbl, filas_por_ent, usadas=True):
            for cod, lista in filas_por_ent.items():
                if cod in ents_usadas:
                    if usadas:
                        tbl.usadas += len(lista)
                else:
                    for _ in lista:
                        tbl.saltear('persona sin legajo (no es empleado)', cod)
        contar(t_ent, {c: [x] for c, x in fuentes['entidades'].items()})
        contar(t_per, {c: [x] for c, x in fuentes['personas'].items()})
        contar(t_doc, fuentes['documentos'])
        contar(t_dom, fuentes['domicilios'])
        contar(t_tel, fuentes['telefonos'])
        contar(t_tipoent, tipoent)
        contar(t_mail, mails, usadas=False)       # las de los empleados ya se contaron una por una

    # ------------------------------------------------------------------ legajos: piezas
    _PERSONALES = ('dni', 'cuil', 'sex', 'birth_date', 'marital_status', 'birth_country', 'phone', 'mobile_phone')
    _DOMICILIO = ('street', 'street_number', 'floor', 'apartment', 'city', 'postal_code')

    def _agrupar(self, planes):
        """Grupos de legajos de la misma persona (mismo DNI o mismo CUIL, en dígitos), cada uno ordenado del ingreso más
        viejo al más reciente (sin fecha de ingreso = el más viejo)."""
        padre = {n: n for n in planes}

        # Union-find con compresión de caminos: devuelve el representante del grupo de `n`.
        def raiz(n):
            while padre[n] != n:
                padre[n] = padre[padre[n]]
                n = padre[n]
            return n
        primero = {}
        for nro, p in planes.items():
            for clave in (('dni', p['campos']['dni']), ('cuil', N.solo_digitos(p['campos']['cuil']))):
                if not clave[1]:
                    continue
                if clave in primero:
                    padre[raiz(nro)] = raiz(primero[clave])
                else:
                    primero[clave] = nro
        grupos = defaultdict(list)
        for nro in planes:
            grupos[raiz(nro)].append(nro)

        def orden(n):
            return (planes[n]['campos']['hire_date'] or dt.date.min, _orden_legajo(n))
        return sorted((sorted(g, key=orden) for g in grupos.values()), key=lambda g: _orden_legajo(g[-1]))

    def _unificar(self, t, grupo, planes):
        """Campos del Employee de un grupo: los del legajo actual; los datos personales que falten, del legajo anterior."""
        p = planes[grupo[-1]]
        campos, legacy, foto = dict(p['campos']), dict(p['legacy']), p['foto']
        for n in reversed(grupo[:-1]):
            pa = planes[n]['campos']
            completados = [k for k in self._PERSONALES if campos.get(k) in (None, '') and pa.get(k) not in (None, '')]
            for k in completados:
                campos[k] = pa[k]
            if all(campos.get(k) in (None, '') for k in self._DOMICILIO) and any(pa.get(k) for k in self._DOMICILIO):
                for k in self._DOMICILIO:
                    campos[k] = pa.get(k)
                completados.append('domicilio')
            if foto is None and planes[n]['foto']:
                foto = planes[n]['foto']
                completados.append('foto')
            for k in ('EntTelefono_otros', 'EntDomicilio', 'EntDomicilio_otros', 'EntDocumento_otros'):
                if k not in legacy and k in planes[n]['legacy']:
                    legacy[k] = planes[n]['legacy'][k]
            if completados:
                t.avisar('datos personales completados con el legajo anterior (' + ', '.join(completados) + ')',
                         f'{grupo[-1]}←{n}')
        return campos, legacy, foto

    def _periodo(self, t, emp, nro, plan, actual):
        """Campos del EmploymentPeriod de un legajo anterior."""
        c = plan['campos']
        legacy = dict(plan['legacy'])
        legacy.update(_limpio(plan['fila'], set()))          # todas las columnas crudas del legajo viejo
        if N.clave_texto(f"{c['last_name']} {c['first_name']}") != \
                N.clave_texto(f"{actual['campos']['last_name']} {actual['campos']['first_name']}"):
            legacy['ent_apellido'], legacy['ent_nombre'] = c['last_name'], c['first_name']
            t.avisar('reingreso con apellido o nombre distinto (queda el del legajo actual; el otro en el historial)',
                     f"{actual['campos']['employee_leg']}/{nro}")
        if c['is_active']:
            t.avisar('legajo anterior de un reingreso sin fecha de egreso', nro)
        return {
            'employee_id': emp.pk, 'employee_leg': nro, 'hire_date': c['hire_date'],
            'termination_date': c['termination_date'], 'termination_reason_rel_id': c['termination_reason_rel_id'],
            'termination_notes': c['termination_notes'], 'position': c['position'], 'legacy_data': legacy,
        }

    def _plan_legajo(self, t, t_ent, nro, fila, fuentes):
        """Todo lo que sale de una fila de Legajo + su Entidad (sin correo: se resuelve por persona)."""
        cod = N.texto(fila.get('ent_codent'))
        ent = fuentes['entidades'].get(cod) or {}
        per = fuentes['personas'].get(cod) or {}
        if not ent:
            t.avisar('sin fila en Entidad (sin nombre)', nro)
        legacy = {}
        legacy.update(_limpio(fila, _LEGAJO_MAPEADAS))
        legacy.update(_limpio(ent, _ENTIDAD_MAPEADAS))
        legacy.update(_limpio(per, _PERSONA_MAPEADAS))

        campos = {
            'employee_leg': nro,
            'legacy_id': cod or '',
            'last_name': N.texto_o_vacio(ent.get('ent_apellido'), 100),
            'first_name': N.texto_o_vacio(ent.get('ent_nombre'), 100),
        }
        # --- persona
        sexo = (N.texto(per.get('entp_sexo')) or '').upper()
        if sexo and sexo not in ('F', 'M'):
            t.avisar('sexo con un valor desconocido (queda vacío, el original en legacy_data)', nro)
            legacy['entp_sexo'] = sexo
            sexo = ''
        campos['sex'] = sexo
        campos['birth_date'] = N.fecha(per.get('entp_fecnac'))
        campos['marital_status'] = self._nombre_catalogo('estado_civil', per.get('testc_codestc'))[:30]
        campos['birth_country'] = self._nombre_catalogo('pais', per.get('entp_paisnac'))[:80]

        # --- documento (tipo 1 = DNI)
        docs = sorted(fuentes['documentos'].get(cod, []),
                      key=lambda d: (not N.booleano(d.get('entdc_predeterminado')), d['__fila']))
        dni, otros_docs = None, []
        for d in docs:
            numero = N.texto(d.get('entdc_nrodoc'))
            if N.entero(d.get('tdoc_coddoc')) == 1 and dni is None and N.solo_digitos(numero):
                dni = N.solo_digitos(numero)[:20]
            else:
                otros_docs.append(_limpio(d, {'ent_codent'}))
        if otros_docs:
            legacy['EntDocumento_otros'] = otros_docs
        campos['dni'] = dni or None
        cuil = N.formatear_cuil(fila.get('leg_CUIL'))
        if cuil and len(N.solo_digitos(cuil)) != 11:
            t.avisar('CUIL sin 11 dígitos (queda como vino)', nro)
        campos['cuil'] = cuil[:20] if cuil else None

        # --- domicilio (uno por persona)
        doms = sorted(fuentes['domicilios'].get(cod, []),
                      key=lambda d: (not N.booleano(d.get('entd_predeterminado')), d['__fila']))
        dom = doms[0] if doms else {}
        for campo, col, largo in (('street', 'entd_calle', 150), ('street_number', 'entd_altura', 20),
                                  ('floor', 'entd_piso', 10), ('apartment', 'entd_dpto', 10),
                                  ('city', 'entd_localidad', 100), ('postal_code', 'entd_codpos', 20)):
            valor = N.texto(dom.get(col))
            if valor and len(valor) > largo:
                t.avisar(f'{col} más largo que el campo nuevo (recortado; el original en legacy_data)', nro)
                legacy[col] = valor
            campos[campo] = valor[:largo] if valor else None
        campos['state'] = None
        if dom:
            extra = _limpio(dom, _DOMICILIO_MAPEADAS)
            if extra:
                legacy['EntDomicilio'] = extra
        if len(doms) > 1:
            legacy['EntDomicilio_otros'] = [_limpio(d, {'ent_codent'}) for d in doms[1:]]

        # --- teléfonos: 3 Celular → mobile_phone, 2 Particular → phone; el resto a legacy_data
        tels = sorted(fuentes['telefonos'].get(cod, []), key=lambda d: (not N.booleano(d.get('entt_predeterminado')),
                                                                          N.entero(d.get('entt_id')) or 0, d['__fila']))
        celular = particular = None
        otros_tels = []
        for tel in tels:
            numero = N.texto(tel.get('entt_nrotel'))
            tipo = N.entero(tel.get('TTel_Id'))
            interno = N.entero(tel.get('entt_interno'))
            if not numero:
                continue
            if tipo == 3 and celular is None and not interno:
                celular = numero
            elif tipo == 2 and particular is None and not interno:
                particular = numero
            else:
                otros_tels.append({'tipo': self.cat['tipo_tel'].get(str(tipo), str(tipo)), 'numero': numero,
                                   **({'interno': interno} if interno else {})})
        if otros_tels:
            legacy['EntTelefono_otros'] = otros_tels
        campos['mobile_phone'] = (celular or '')[:50]
        campos['phone'] = particular[:50] if particular else None

        # --- laboral
        campos['hire_date'] = N.fecha(fila.get('leg_fecingr'))
        if campos['hire_date'] is None:
            t.avisar('sin fecha de ingreso', nro)
        campos['termination_date'] = N.fecha(fila.get('leg_fecegre'))
        campos['is_active'] = _vacio(fila.get('leg_fecegre'))
        if campos['termination_date'] and campos['hire_date'] and campos['termination_date'] < campos['hire_date']:
            t.avisar('fecha de egreso anterior a la de ingreso', nro)
        motivo_original = N.texto(fila.get('leg_motivo'))
        campos['termination_notes'] = (motivo_original or '')[:200]
        motivo, reconocido = N.motivo_baja(motivo_original)
        if motivo:
            self.motivos_texto[motivo] += 1
            if not reconocido:
                self.motivos_dudosos[motivo_original] += 1
            if motivo not in self.motivos:
                self.motivos[motivo] = TerminationReasonCatalog.objects.create(name=motivo)
            campos['termination_reason_rel_id'] = self.motivos[motivo].pk
        else:
            campos['termination_reason_rel_id'] = None
            if not campos['is_active']:
                t.avisar('dado de baja sin motivo', nro)
        campos['position'] = self._nombre_catalogo('puesto', fila.get('tpue_id'))[:100]
        campos['hiring_type'] = ''

        # --- sensibles
        campos['gross_salary'] = N.decimal(fila.get('leg_sueldobruto'), cero_es_vacio=True)
        campos['bank_name'] = self._nombre_catalogo('banco', fila.get('leg_banco'))[:100]
        campos['bank_account_type'] = N.texto_o_vacio(fila.get('leg_tipocta'), 50)
        campos['bank_account_number'] = N.texto_o_vacio(fila.get('leg_nrocta'), 50)
        campos['cbu'] = N.texto_o_vacio(fila.get('leg_cbu'), 30)
        grupo = (N.texto_o_vacio(fila.get('leg_gruposangre')) + N.texto_o_vacio(fila.get('leg_factor'))).replace(' ', '')
        if not grupo:
            grupo = (N.texto_o_vacio(per.get('entp_gruposang')) + N.texto_o_vacio(per.get('entp_factorsang'))).replace(' ', '')
        campos['blood_type'] = grupo[:10]
        campos['medical_notes'] = N.texto_o_vacio(fila.get('leg_obsmedicas'))
        campos['medical_fit_date'] = N.fecha(fila.get('leg_artfapto'))
        campos['health_plan'] = N.texto_o_vacio(fila.get('leg_prepaga'), 100)
        campos['health_plan_tier'] = N.texto_o_vacio(fila.get('leg_prepagaplan'), 50)
        ape, nom = N.texto_o_vacio(fila.get('leg_benefapellido')), N.texto_o_vacio(fila.get('leg_benefnombre'))
        campos['beneficiary_name'] = (f'{ape}, {nom}' if ape and nom else ape or nom)[:120]
        campos['beneficiary_birth_date'] = N.fecha(fila.get('leg_beneffecnac'))
        campos['beneficiary_document'] = N.texto_o_vacio(fila.get('leg_benefnrodoc'), 30)

        # --- estudios, registro, emergencia
        campos['education_level'] = N.texto_o_vacio(fila.get('leg_ultnivestudio'), 100)
        campos['education_completed'] = N.booleano(fila.get('leg_estfinalizado'))
        campos['studying'] = N.booleano(fila.get('leg_estencurso'))
        campos['driver_license'] = N.booleano(fila.get('leg_regconductor'))
        campos['driver_license_class'] = N.texto_o_vacio(fila.get('leg_tiporeg'), 20)
        campos['emergency_contact'] = N.texto_o_vacio(fila.get('leg_emergencia'))

        # --- foto
        foto = None
        if not self.sin_archivos:
            arch, tipo = N.texto(ent.get('ent_imagen__archivo')), N.texto(ent.get('ent_imagen__tipo'))
            if tipo == 'vacio':
                t_ent.avisar('foto vacía (0 bytes): sin foto', nro)
            elif arch and fuentes['usos_foto'][arch] >= FOTO_GENERICA_DESDE:
                t_ent.avisar('foto genérica (la misma imagen en varias personas): sin foto', nro)
                legacy['ent_imagen'] = 'genérica: no se importó'
            elif arch and (tipo or '').lower() not in _FORMATOS_FOTO:
                t_ent.avisar(f'foto en formato {tipo} (el navegador no la muestra): sin foto', nro)
                legacy['ent_imagen'] = f'formato {tipo}: no se importó (queda en la exportación)'
            elif arch:
                foto = (arch, tipo)
        return {'nro': nro, 'cod': cod, 'fila': fila, 'campos': campos, 'legacy': legacy, 'foto': foto}

    def _ordenar(self, filas, campo='leg_nroleg'):
        """Primero las filas de los legajos actuales y después las de los anteriores (reingresos), sin perder el orden."""
        return sorted(filas, key=lambda x: self.rango.get(N.texto(x.get(campo)), 0))

    # ================================================================== familia y formación
    def _familia(self):
        """Grupo familiar. La clave es (persona, orden); si el orden se repite entre legajos de un reingreso, se renumera."""
        t = self._tabla(R + 'LegFamilia', 'FamilyMember')
        existentes = {(m.employee_id, m.order): m for m in FamilyMember.objects.all()}
        deseados, vistos, personas = [], set(), {}
        for fila in self._ordenar(self.fuente.filas(R + 'LegFamilia', orden='leg_nroleg, legf_orden, rowid')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            nombre = N.texto_o_vacio(fila.get('legf_apynom'), 100)
            # Reingreso: el mismo familiar cargado en el legajo anterior no se repite.
            quien = (emp.pk, N.clave_texto(nombre), N.fecha(fila.get('legf_fecnac')))
            if nombre and quien in personas and personas[quien] != self._nro(fila):
                t.saltear('familiar repetido en otro legajo de la misma persona (reingreso)', self._nro(fila))
                continue
            personas.setdefault(quien, self._nro(fila))
            orden = N.entero(fila.get('legf_orden')) or 0
            while (emp.pk, orden) in vistos:      # orden repetido (en el mismo legajo o entre legajos de un reingreso)
                t.avisar('orden repetido en el grupo familiar (se renumeró)', self._nro(fila))
                orden += 100
            vistos.add((emp.pk, orden))
            if not nombre:
                t.avisar('familiar sin nombre', self._nro(fila))
            deseados.append(((emp.pk, orden), {
                'employee_id': emp.pk, 'order': orden, 'full_name': nombre,
                'relationship': self._nombre_catalogo('parentesco', fila.get('tparen_id'))[:30],
                'birth_date': N.fecha(fila.get('legf_fecnac')),
                'document_type': self._nombre_catalogo('tipo_doc', fila.get('tdoc_id'))[:30],
                'document_number': N.texto_o_vacio(fila.get('legf_nrodoc'), 20),
                'alive': N.booleano(fila.get('legf_vive')),
                'anses': N.booleano(fila.get('legf_anses')),
                'in_health_plan': N.booleano(fila.get('legf_prepaga')),
            }))
        self._sincronizar(t, FamilyMember, existentes, deseados)

    def _formacion(self):
        """Idiomas, títulos, certificaciones e historial de puestos: cuatro tablas parecidas, cada una con su clave natural para no duplicar."""
        f = self.fuente
        # Idiomas
        t = self._tabla(R + 'LegIdioma', 'EmployeeLanguage')
        existentes = {(x.employee_id, x.language): x for x in EmployeeLanguage.objects.all()}
        deseados, vistos = [], set()
        for fila in self._ordenar(f.filas(R + 'LegIdioma')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            idioma = (self._nombre_catalogo('idioma', fila.get('tidio_id')) or f"Idioma {fila.get('tidio_id')}")[:50]
            if (emp.pk, idioma) in vistos:
                t.saltear('idioma repetido en el mismo legajo', self._nro(fila))
                continue
            vistos.add((emp.pk, idioma))
            deseados.append(((emp.pk, idioma), {'employee_id': emp.pk, 'language': idioma,
                                                'speaks': bool(N.booleano(fila.get('legi_habla'))),
                                                'writes': bool(N.booleano(fila.get('legi_escribe')))}))
        self._sincronizar(t, EmployeeLanguage, existentes, deseados)

        # Títulos
        t = self._tabla(R + 'LegTitulos', 'EmployeeDegree')
        existentes = {(x.employee_id, x.title, x.institution): x for x in EmployeeDegree.objects.all()}
        deseados, vistos = [], set()
        for fila in self._ordenar(f.filas(R + 'LegTitulos')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            titulo = (self._nombre_catalogo('titulo', fila.get('ttit_id')) or f"Título {fila.get('ttit_id')}")[:100]
            inst = N.texto_o_vacio(fila.get('legt_instituto'), 100)
            clave = (emp.pk, titulo, inst)
            if clave in vistos:
                t.saltear('título repetido en el mismo legajo', self._nro(fila))
                continue
            vistos.add(clave)
            deseados.append((clave, {'employee_id': emp.pk, 'title': titulo, 'institution': inst}))
        self._sincronizar(t, EmployeeDegree, existentes, deseados)

        # Certificaciones
        t = self._tabla(R + 'LegCertificaciones', 'EmployeeCertification')
        existentes = {(x.employee_id, x.name, x.date): x for x in EmployeeCertification.objects.all()}
        deseados, vistos = [], set()
        for fila in self._ordenar(f.filas(R + 'LegCertificaciones')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            nombre = (self._nombre_catalogo('certificacion', fila.get('tcert_id'))
                      or f"Certificación {fila.get('tcert_id')}")[:100]
            clave = (emp.pk, nombre, N.fecha(fila.get('tcert_fecha')))
            if clave in vistos:
                t.saltear('certificación repetida', self._nro(fila))
                continue
            vistos.add(clave)
            deseados.append((clave, {'employee_id': emp.pk, 'name': nombre, 'date': clave[2]}))
        self._sincronizar(t, EmployeeCertification, existentes, deseados)

        # Historial de puestos
        t = self._tabla(R + 'LegPuestos', 'PositionHistory')
        existentes = {(x.employee_id, x.since, x.position): x for x in PositionHistory.objects.all()}
        deseados, vistos = [], set()
        for fila in self._ordenar(f.filas(R + 'LegPuestos')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            desde = N.fecha(fila.get('legp_fecdesde'))
            if desde is None:
                t.saltear('sin fecha desde', self._nro(fila))
                continue
            puesto = (self._nombre_catalogo('puesto', fila.get('tpue_id')) or f"Puesto {fila.get('tpue_id')}")[:100]
            clave = (emp.pk, desde, puesto)
            if clave in vistos:
                t.saltear('puesto repetido', self._nro(fila))
                continue
            vistos.add(clave)
            deseados.append((clave, {'employee_id': emp.pk, 'since': desde, 'position': puesto}))
        self._sincronizar(t, PositionHistory, existentes, deseados)

    # ================================================================== casos
    def _casos(self):
        """Casos del legajo y sus anotaciones. Los casos se numeran por persona; si dos legajos de un reingreso repiten el número, se suma 1000."""
        f = self.fuente
        t = self._tabla(R + 'LegCasos', 'EmployeeCase')
        existentes = {(c.employee_id, c.number): c for c in EmployeeCase.objects.all()}
        deseados, vistos, origen = [], set(), {}
        for fila in self._ordenar(f.filas(R + 'LegCasos')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            nroid = N.entero(fila.get('legc_nroid'))
            if nroid is None or (self._nro(fila), nroid) in origen:
                t.saltear('caso sin número o repetido', self._nro(fila))
                continue
            numero = nroid
            while (emp.pk, numero) in vistos:      # reingreso: los dos legajos tienen un caso con el mismo número
                numero += 1000
                t.avisar('número de caso repetido entre legajos de la misma persona (se renumeró)', self._nro(fila))
            vistos.add((emp.pk, numero))
            origen[(self._nro(fila), nroid)] = (emp.pk, numero)
            estado = (N.texto(fila.get('legc_estado')) or 'A').upper()
            deseados.append(((emp.pk, numero), {
                'employee_id': emp.pk, 'number': numero,
                'title': N.texto_o_vacio(fila.get('legc_caso'), 200) or '(sin título)',
                'opened_on': N.fecha(fila.get('legc_fechainicio')),
                'is_open': estado != 'C',
                'closed_on': N.fecha(fila.get('legc_fechacierre')),
            }))
        casos = self._sincronizar(t, EmployeeCase, existentes, deseados)

        t = self._tabla(R + 'LegCasosDetalle', 'CaseEntry')
        tz = timezone.get_default_timezone()
        existentes = {(e.case_id, e.date, e.detail): e for e in CaseEntry.objects.all()}
        deseados, vistos = [], set()
        for fila in self._ordenar(f.filas(R + 'LegCasosDetalle')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            caso = casos.get(origen.get((self._nro(fila), N.entero(fila.get('legc_nroid')))))
            if caso is None:
                t.saltear('el caso no existe', self._nro(fila))
                continue
            fecha = N.fecha_hora(fila.get('legcd_fecha'))
            if fecha is None:
                t.saltear('anotación sin fecha', self._nro(fila))
                continue
            fecha = timezone.make_aware(fecha, tz)
            detalle = N.texto_o_vacio(fila.get('legcd_detalle'))
            clave = (caso.pk, fecha, detalle)
            if clave in vistos:
                t.saltear('anotación repetida', self._nro(fila))
                continue
            vistos.add(clave)
            deseados.append((clave, {'case_id': caso.pk, 'date': fecha, 'detail': detalle,
                                     'user': N.texto_o_vacio(fila.get('usu_login'), 50)}))
        self._sincronizar(t, CaseEntry, existentes, deseados)

    # ================================================================== documentos
    def _sin_archivos(self, t):
        """Con --sin-archivos: cuenta como salteadas todas las filas de la tabla (que solo tiene archivos)."""
        for _ in range(t.origen):
            t.saltear('no se importan archivos (--sin-archivos)')

    def _documentos(self):
        """Documentos del legajo (LegAttachs). La clave es '<legajo>/<orden>' (legacy_key) y el archivo va a legajos/<nro>/documentos/."""
        t = self._tabla(R + 'LegAttachs', 'EmployeeDocument')
        if self.sin_archivos:
            return self._sin_archivos(t)
        existentes = {d.legacy_key: d for d in EmployeeDocument.objects.exclude(legacy_key='')}
        deseados, vistos = [], set()
        for fila in self._ordenar(self.fuente.filas(R + 'LegAttachs', orden='leg_nroleg, lega_orden, rowid')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            orden = N.entero(fila.get('lega_orden'))
            clave = f'{self._nro(fila)}/{orden}'
            n = 2
            while clave in vistos:
                clave = f'{self._nro(fila)}/{orden}-{n}'
                n += 1
            if n > 2:
                t.avisar('orden de adjunto repetido en el mismo legajo (clave con sufijo)', clave)
            vistos.add(clave)
            tipo_arch = N.texto(fila.get('lega_docbinario__tipo'))
            if tipo_arch == 'vacio':
                t.saltear('archivo vacío (0 bytes)', clave)
                continue
            if not fila.get('lega_docbinario__archivo'):
                t.saltear('sin archivo', clave)
                continue
            tipo_doc = (self._nombre_catalogo('tipo_adjunto', fila.get('tdoca_id'))
                        or N.texto_o_vacio(fila.get('tdoca_id')))[:60]
            nombre_adj = N.texto_o_vacio(fila.get('lega_nombreattach'))
            obj = existentes.get(clave)
            archivo = self.archivos.ubicar(obj.document.name if obj else '', ruta_legajo(emp, 'documentos'),
                                           f'{orden}-{N.slug(tipo_doc or "documento", 40, "documento")}',
                                           fila['lega_docbinario__archivo'], tipo_arch)
            if archivo is None:
                t.saltear('el archivo no está en la exportación', clave)
                continue
            if archivo.endswith(('.bin', '.ole')):
                t.avisar('formato no reconocido: se guarda tal cual para descargar', clave)
            elif tipo_arch == 'ole':
                t.avisar(f'Office viejo que la exportación marcó «ole»: se guarda como {archivo.rsplit(".", 1)[1]}', clave)
            deseados.append((clave, {
                'employee_id': emp.pk, 'legacy_key': clave,
                'title': (nombre_adj or tipo_doc or 'Documento')[:100],
                'doc_type': tipo_doc,
                'document_date': N.fecha(fila.get('lega_fecha')),
                'original_name': nombre_adj[:150],
                'document': archivo,
            }))
        self._sincronizar(t, EmployeeDocument, existentes, deseados)

    # ================================================================== recibos
    def _recibos(self):
        """Recibos de sueldo. Se identifican por (persona, etiqueta de la liquidación); el período se deduce del texto de la etiqueta."""
        t = self._tabla(R + 'LegRecibos', 'PaySlip')
        if self.sin_archivos:
            return self._sin_archivos(t)
        existentes = {(p.employee_id, p.label): p for p in PaySlip.objects.all()}
        deseados, vistos = [], {}
        cuenta = Counter()
        sin_fecha = Counter()
        for fila in self._ordenar(self.fuente.filas(R + 'LegRecibos', orden='leg_nroleg, rowid')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            etiqueta = N.texto_o_vacio(fila.get('legr_liquidacion'), 150) or 'Recibo'
            arch = fila.get('legr_recibo__archivo')
            tipo = N.texto(fila.get('legr_recibo__tipo'))
            clave = (emp.pk, etiqueta)
            if clave in vistos:
                # Misma liquidación y mismo archivo = duplicado exacto (se saltea). Mismo nombre con otro archivo: se conserva con «(2)».
                if vistos[clave] == arch:
                    t.saltear('recibo repetido (misma liquidación y mismo archivo)', self._nro(fila))
                    continue
                n = 2
                while (emp.pk, f'{etiqueta} ({n})'[:150]) in vistos:
                    n += 1
                etiqueta = f'{etiqueta[:144]} ({n})'
                clave = (emp.pk, etiqueta)
                t.avisar('misma liquidación con otro archivo (se agregó «(2)» al nombre)', self._nro(fila))
            vistos[clave] = arch
            if tipo == 'vacio':
                t.saltear('archivo vacío (0 bytes)', self._nro(fila))
                continue
            if not arch:
                t.saltear('sin archivo', self._nro(fila))
                continue
            periodo, anio = N.periodo_recibo(etiqueta)
            if periodo:
                cuenta['con mes y año'] += 1
            elif anio:
                cuenta['solo año (carpeta del año, período vacío)'] += 1
                t.avisar('recibo con año pero sin mes (período vacío)', self._nro(fila))
            else:
                cuenta['sin fecha (carpeta sin-fecha)'] += 1
                sin_fecha[etiqueta] += 1
                t.avisar('recibo sin período deducible (carpeta sin-fecha)', self._nro(fila))
            obj = existentes.get(clave)
            archivo = self.archivos.ubicar(obj.file.name if obj else '',
                                           ruta_legajo(emp, 'recibos', str(anio) if anio else 'sin-fecha'),
                                           N.slug(etiqueta, 70, 'recibo'), arch, tipo)
            if archivo is None:
                t.saltear('el archivo no está en la exportación', self._nro(fila))
                continue
            deseados.append((clave, {'employee_id': emp.pk, 'label': etiqueta, 'period': periodo, 'file': archivo}))
        self._sincronizar(t, PaySlip, existentes, deseados)
        self.informe.extra['recibos_periodo'] = dict(cuenta)
        # Los textos de las liquidaciones sin fecha no se guardan: muchos traen el nombre de la persona.
        self.informe.extra['recibos_sin_fecha (liquidaciones distintas)'] = len(sin_fecha)

    # ================================================================== novedades
    def _tipos_novedad(self):
        """Tipos de novedad (TipoLicencias → LeaveType), con el color convertido de formato Windows a #rrggbb. La clave es el código viejo."""
        t = self._tabla(R + 'TipoLicencias', 'LeaveType')
        existentes = {x.code: x for x in LeaveType.objects.exclude(code__isnull=True)}
        deseados, vistos = [], set()
        for fila in self.fuente.filas(R + 'TipoLicencias'):
            code = N.entero(fila.get('tlic_motivoid'))
            if code is None or code in vistos:
                t.saltear('código vacío o repetido', fila.get('tlic_motivoid'))
                continue
            vistos.add(code)
            deseados.append((code, {'code': code, 'name': N.texto_o_vacio(fila.get('tlic_motivo'), 100) or f'Tipo {code}',
                                    'color': N.color_windows(fila.get('tlic_color'))}))
        self.tipos_novedad = self._sincronizar(t, LeaveType, existentes, deseados)

    def _novedades(self):
        """Novedades de asistencia (una por persona y día → AttendanceRecord).

        Si el sistema viejo tiene dos el mismo día se juntan en una, completando los campos vacíos de la primera.
        """
        t = self._tabla(R + 'NovedadesFichadas', 'AttendanceRecord')
        existentes = {(r.employee_id, r.date): r for r in AttendanceRecord.objects.all()}
        deseados, por_clave = [], {}
        sin_destino = Counter()
        for fila in self._ordenar(self.fuente.filas(R + 'NovedadesFichadas', orden='leg_nroleg, novf_fecha, rowid')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            fecha = N.fecha(fila.get('novf_fecha'))
            if fecha is None:
                t.saltear('novedad sin fecha', self._nro(fila))
                continue
            for col in ('novf_username', 'novf_department', 'legli_nrosec'):
                if not _vacio(fila.get(col)) and N.entero(fila.get(col)) != 0:
                    sin_destino[col] += 1
            codigo = N.entero(fila.get('tlic_motivoid'))
            tipo = None
            if codigo:
                tipo = self.tipos_novedad.get(codigo)
                if tipo is None:
                    t.avisar('código de novedad que no está en TipoLicencias (queda sin tipo)', codigo)
            campos = {
                'employee_id': emp.pk, 'date': fecha, 'leave_type_id': tipo.pk if tipo else None,
                # El sistema viejo guarda 00:00 cuando no hay hora (20 162 de 22 848 novedades): eso es «sin dato», no medianoche.
                'time_in': _hora_o_nada(fila.get('novf_in')), 'time_out': _hora_o_nada(fila.get('nov_out')),
                'hours': '' if N.horas_hhmm(fila.get('nov_hours')) in ('00:00', None) else N.horas_hhmm(fila.get('nov_hours')),
                'late_arrival': bool(N.booleano(fila.get('novf_latedays'))),
                'early_departure': bool(N.booleano(fila.get('novf_earlydays'))),
                'auto_arrival': bool(N.booleano(fila.get('novf_autoarrival'))),
                'auto_exit': bool(N.booleano(fila.get('novf_autoexit'))),
                'working_day': N.booleano(fila.get('novf_workingday')),
                'absence': bool(N.booleano(fila.get('novf_absenseday'))),
                'comments': N.texto_o_vacio(fila.get('novf_comments'), 200),
            }
            clave = (emp.pk, fecha)
            if clave in por_clave:      # dos novedades el mismo día: se completan los vacíos de la primera
                primera = por_clave[clave]
                for k, v in campos.items():
                    if v not in (None, '', False) and primera.get(k) in (None, '', False):
                        primera[k] = v
                t.usadas += 1
                t.avisar('dos novedades el mismo día (se juntaron en una)', f'{self._nro(fila)} {fecha}')
                continue
            por_clave[clave] = campos
            deseados.append((clave, campos))
        self.registros = self._sincronizar(t, AttendanceRecord, existentes, deseados)
        if sin_destino:
            self.informe.extra['novedades: columnas sin campo en el modelo (quedan en la exportación)'] = dict(sin_destino)

    def _comprobantes(self):
        """Comprobantes (archivos) de las novedades. Cuelgan de la novedad del mismo día si existe; si no, quedan sueltos con aviso."""
        t = self._tabla(R + 'NovedadesAttachs', 'AttendanceDocument')
        if self.sin_archivos:
            return self._sin_archivos(t)
        existentes = {(d.employee_id, d.date, d.order): d for d in AttendanceDocument.objects.all()}
        deseados, vistos = [], set()
        for fila in self._ordenar(self.fuente.filas(R + 'NovedadesAttachs', orden='leg_nroleg, novf_fecha, nova_orden, rowid')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            fecha = N.fecha(fila.get('novf_fecha'))
            if fecha is None:
                t.saltear('comprobante sin fecha', self._nro(fila))
                continue
            orden = N.entero(fila.get('nova_orden')) or 0
            while (emp.pk, fecha, orden) in vistos:
                orden += 100
                t.avisar('orden de comprobante repetido (se renumeró)', f'{self._nro(fila)} {fecha}')
            vistos.add((emp.pk, fecha, orden))
            tipo = N.texto(fila.get('nova_docbinario__tipo'))
            if tipo == 'vacio':
                t.saltear('archivo vacío (0 bytes)', f'{self._nro(fila)} {fecha}')
                continue
            if not fila.get('nova_docbinario__archivo'):
                t.saltear('sin archivo', f'{self._nro(fila)} {fecha}')
                continue
            registro = self.registros.get((emp.pk, fecha))
            if registro is None:
                t.avisar('comprobante sin novedad ese día (queda suelto, sin novedad asociada)', f'{self._nro(fila)} {fecha}')
            clave = (emp.pk, fecha, orden)
            obj = existentes.get(clave)
            archivo = self.archivos.ubicar(obj.file.name if obj else '', ruta_legajo(emp, 'novedades', str(fecha.year)),
                                           f'{fecha.isoformat()}-{orden}', fila['nova_docbinario__archivo'], tipo)
            if archivo is None:
                t.saltear('el archivo no está en la exportación', f'{self._nro(fila)} {fecha}')
                continue
            deseados.append((clave, {
                'employee_id': emp.pk, 'record_id': registro.pk if registro else None, 'date': fecha, 'order': orden,
                'file': archivo, 'original_name': N.texto_o_vacio(fila.get('nova_nombrearchivo'), 150),
            }))
        self._sincronizar(t, AttendanceDocument, existentes, deseados)

    # ================================================================== licencias (LegLicencias → certificados)
    def _licencias(self):
        """Licencias del sistema viejo → certificados de ausencia (con su archivo).

        El motivo se traduce con _MOTIVO_LICENCIA; el tipo original y el horario van al texto de observaciones.
        """
        t = self._tabla(R + 'LegLicencias', 'AbsenceCertificate + documento')
        existentes = {(c.employee_id, c.start_date, c.end_date, c.reason): c for c in AbsenceCertificate.objects.all()}
        for fila in self._ordenar(self.fuente.filas(R + 'LegLicencias')):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            desde = N.fecha(fila.get('legli_fdesde'))
            hasta = N.fecha(fila.get('legli_fhasta')) or desde
            if desde is None:
                t.saltear('licencia sin fecha', self._nro(fila))
                continue
            codigo = N.entero(fila.get('tlic_motivoid'))
            motivo = _MOTIVO_LICENCIA.get(codigo, 'OTRO')
            nrosec = N.entero(fila.get('legli_nrosec'))
            partes = []
            if motivo == 'OTRO':
                partes.append(f"Tipo: {self.cat['licencia'].get(str(codigo), codigo)}")
            if N.texto(fila.get('legli_observaciones')):
                partes.append(N.texto(fila.get('legli_observaciones')))
            if N.entero(fila.get('legli_fullday')) == 0 and (N.texto(fila.get('legli_hdesde')) or N.texto(fila.get('legli_hhasta'))):
                partes.append(f"Horario: {N.texto_o_vacio(fila.get('legli_hdesde'))} a {N.texto_o_vacio(fila.get('legli_hhasta'))}")
            partes.append(f'Sistema anterior: licencia nro {nrosec}')
            campos = {'employee_id': emp.pk, 'reason': motivo, 'start_date': desde, 'end_date': hasta,
                      'observations': '\n'.join(partes)}
            # Clave natural del certificado: no hay un id estable en el sistema viejo, así que se identifica por persona, fechas y motivo.
            clave = (emp.pk, desde, hasta, motivo)
            cert = existentes.get(clave)
            creado = cert is None
            cambios = []
            if creado:
                cert = AbsenceCertificate.objects.create(**campos)
                existentes[clave] = cert
            else:
                for k, v in campos.items():
                    if not _igual(getattr(cert, k), v):
                        setattr(cert, k, v)
                        cambios.append(k)
                if cambios:
                    cert.save()
            # documento
            arch, tipo = fila.get('legli_certificado__archivo'), N.texto(fila.get('legli_certificado__tipo'))
            if self.sin_archivos:
                t.avisar('certificado sin archivo (--sin-archivos)', self._nro(fila))
            elif tipo == 'vacio' or not arch:
                t.avisar('licencia sin archivo de certificado', self._nro(fila))
            elif (N.entero(fila.get('legli_certificado__bytes')) or 0) < 16:
                t.avisar('certificado truncado en el sistema anterior (menos de 16 bytes): no se importa el archivo',
                         self._nro(fila))
            else:
                doc = cert.documents.first() if not creado else None
                nombre = self.archivos.ubicar(doc.file.name if doc else '', ruta_legajo(emp, 'licencias'),
                                              str(nrosec if nrosec is not None else desde.isoformat()), arch, tipo)
                if nombre is None:
                    t.avisar('el certificado no está en la exportación', self._nro(fila))
                elif doc is None:
                    AbsenceCertificateDocument.objects.create(certificate=cert, file=nombre)
                    if not creado:
                        cambios.append('documento')
                elif doc.file.name != nombre:
                    doc.file = nombre
                    doc.save(update_fields=['file'])
                    cambios.append('documento')
            t.resultado(creado, cambios)

    # ================================================================== viáticos
    def _viaticos(self):
        """Viáticos: lotes (ExpenseBatch) y rendiciones por persona (ExpenseReport). Dos rendiciones de la misma persona en un lote se suman."""
        f = self.fuente
        t = self._tabla(R + 'ViaticosLote', 'ExpenseBatch')
        existentes = {b.number: b for b in ExpenseBatch.objects.all()}
        deseados, vistos = [], set()
        for fila in f.filas(R + 'ViaticosLote'):
            numero = N.entero(fila.get('vial_nrolote'))
            if numero is None or numero < 0 or numero in vistos:
                t.saltear('lote sin número o repetido', fila.get('vial_nrolote'))
                continue
            vistos.add(numero)
            deseados.append((numero, {'number': numero, 'date': N.fecha(fila.get('vial_fecha')),
                                      'detail': N.texto_o_vacio(fila.get('vial_detalle'), 100),
                                      'item_count': N.entero(fila.get('vial_cantreg')),
                                      'total': N.decimal(fila.get('vial_totalrend'))}))
        lotes = self._sincronizar(t, ExpenseBatch, existentes, deseados)

        t = self._tabla(R + 'ViaticosRendicion', 'ExpenseReport')
        existentes = {(r.batch_id, r.employee_id): r for r in ExpenseReport.objects.all()}
        deseados, por_clave = [], {}
        for fila in f.filas(R + 'ViaticosRendicion', orden='vial_nrolote, leg_nroleg, rowid'):
            emp = self._legajo(t, fila)
            if emp is None:
                continue
            numero = N.entero(fila.get('vial_nrolote'))
            lote = lotes.get(numero)
            if lote is None and numero is not None and numero >= 0:
                # La rendición apunta a un lote que no está en ViaticosLote: se crea el lote vacío para no perderla.
                lote = lotes[numero] = ExpenseBatch.objects.create(number=numero, detail='(lote sin cabecera en el sistema anterior)')
                t.avisar('el lote no estaba en ViaticosLote: se creó vacío', numero)
            if lote is None:
                t.saltear('rendición sin número de lote', self._nro(fila))
                continue
            monto = N.decimal(fila.get('viar_monto'))
            if monto is None:
                t.avisar('rendición sin monto (queda en 0)', self._nro(fila))
            campos = {'batch_id': lote.pk, 'employee_id': emp.pk, 'date_from': N.fecha(fila.get('viar_fdesde')),
                      'date_to': N.fecha(fila.get('viar_fhasta')), 'amount': monto or 0,
                      'detail': N.texto_o_vacio(fila.get('viar_detalle'), 200)}
            clave = (lote.pk, emp.pk)
            if clave in por_clave:     # dos rendiciones de la misma persona en el mismo lote: se suman
                p = por_clave[clave]
                p['amount'] = (p['amount'] or 0) + (monto or 0)
                if campos['date_from'] and (not p['date_from'] or campos['date_from'] < p['date_from']):
                    p['date_from'] = campos['date_from']
                if campos['date_to'] and (not p['date_to'] or campos['date_to'] > p['date_to']):
                    p['date_to'] = campos['date_to']
                if campos['detail'] and campos['detail'] not in p['detail']:
                    p['detail'] = f"{p['detail']} / {campos['detail']}".strip(' /')[:200]
                t.usadas += 1
                t.avisar('dos rendiciones de la misma persona en el mismo lote (se sumaron)',
                         f"lote {fila.get('vial_nrolote')} legajo {self._nro(fila)}")
                continue
            por_clave[clave] = campos
            deseados.append((clave, campos))
        self._sincronizar(t, ExpenseReport, existentes, deseados)

    # ================================================================== resto
    def _resto(self):
        """Toda tabla de la exportación que no se tocó aparece igual en el informe, con el motivo."""
        for tabla in sorted(self.fuente.tablas):
            if tabla in self.informe.tablas:
                continue
            origen = self.fuente.contar(tabla)
            if tabla.startswith('ar_acceso__'):
                destino, motivo = 'no se migra', 'usuarios y permisos del programa viejo (no se migran)'
            elif tabla in _SIN_DESTINO:
                destino, motivo = 'no se migra', _SIN_DESTINO[tabla]
            elif origen == 0:
                destino, motivo = 'vacía', ''
            else:
                destino, motivo = 'no se migra', 'tabla sin destino en el RRHH nuevo'
            t = self._tabla(tabla, destino)
            for _ in range(origen):
                t.saltear(motivo)
