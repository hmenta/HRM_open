"""Exporta el RRHH anterior (SQL Server: ar_acceso, bd_RRHH, bd_SyeGral) a una carpeta neutra. Corre en la PC, solo lee.

    <venv>\\Scripts\\python.exe deploy\\exportar_legado.py <carpeta_salida> --credenciales <archivo.ini>

El .ini (fuera del proyecto, nunca en el repositorio) tiene:
    [sql04]
    server = SERVIDOR-SQL.empresa.local
    user = ReadRRHH                (usuario de SQL Server, no de dominio)
    password = ...
    bases = ar_acceso,bd_RRHH,bd_SyeGral

Salida (la lee `manage.py importar_sistema_anterior`):
  legado.sqlite3   una tabla por tabla de origen, <base>__<tabla>, con todas las columnas. Las binarias (archivos guardados en la base)
                   pasan a <col>__archivo (ruta relativa), <col>__bytes y <col>__tipo (pdf, jpg, tif, png, doc, xls, docx, xlsx, zip,
                   7z, ole, bin; `vacio` si tiene 0 bytes).
  archivos/<base>/<tabla>/<ab>/<sha256>.<ext>   cada archivo una sola vez (por contenido).
  csv/<base>__<tabla>.csv  lo mismo en CSV (UTF-8 con BOM, separador ;) para abrir con Excel.
  manifiesto.json  origen, fecha, filas y bytes por tabla (verificadas contra el origen).
No se exportan claves: ar_acceso.usuarios.usu_password y ar_acceso.adconfig.ad_servicepassword quedan vacías.
Necesita pyodbc y el driver ODBC «SQL Server» de Windows (solo en la PC). La carpeta de salida se rehace entera.

Flujo completo de la migración: exportar (este script, en la PC) → convertir (`preparar_legado.py`, TIFF a PDF) →
importar (`manage.py importar_sistema_anterior`, dentro del servidor). Este paso no escribe nada en el origen: la conexión es
de solo lectura y todo lo que genera queda en la carpeta de salida.

Cada archivo guardado en la base se escribe una sola vez, nombrado por el SHA-256 de su contenido (si dos filas tienen el
mismo archivo, comparten el mismo path). El tipo se detecta por los primeros bytes («firma mágica»), no por una extensión.
"""
import argparse
import configparser
import csv
import datetime as dt
import decimal
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
import uuid

# Tipos de columna de SQL Server que guardan archivos (se exportan aparte, como archivo + tamaño + tipo).
BINARIOS = {'varbinary', 'binary', 'image'}
# (base, tabla, columna) que nunca se exportan: se vuelven NULL en el SELECT, así la clave ni sale del servidor.
SECRETOS = {('ar_acceso', 'usuarios', 'usu_password'), ('ar_acceso', 'adconfig', 'ad_servicepassword')}
# Firmas (primeros bytes) de los formatos que nos interesan, para ponerle extensión al archivo.
MAGIA = [(b'%PDF', 'pdf'), (b'\xff\xd8\xff', 'jpg'), (b'II*\x00', 'tif'), (b'MM\x00*', 'tif'), (b'\x89PNG', 'png'),
         (b'GIF8', 'gif'), (b'BM', 'bmp'), (b'\xd0\xcf\x11\xe0', 'ole'), (b'PK\x03\x04', 'zip'), (b'7z\xbc\xaf', '7z'),
         (b'Rar!', 'rar'), (b'{\\rtf', 'rtf')]


def tipo_de(datos):
    """Devuelve la extensión (sin punto) que corresponde a los bytes de un archivo, o 'bin' si no se reconoce.

    zip y ole son contenedores: miramos adentro para distinguir docx/xlsx y doc/xls (heurística sobre el principio del archivo).
    """
    for firma, ext in MAGIA:
        if datos.startswith(firma):
            if ext == 'zip':           # docx / xlsx van como zip: mirar el contenido
                if b'word/' in datos[:4000]:
                    return 'docx'
                if b'xl/' in datos[:4000]:
                    return 'xlsx'
            if ext == 'ole':           # .doc / .xls viejos
                if b'W\x00o\x00r\x00d' in datos[:20000]:
                    return 'doc'
                if b'W\x00o\x00r\x00k\x00b\x00o\x00o\x00k' in datos[:20000]:
                    return 'xls'
            return ext
    return 'bin'


def valor(v):
    """Pasa un valor leído por pyodbc a algo que SQLite y el CSV aceptan (fechas a ISO, Decimal y UUID a texto)."""
    if v is None or isinstance(v, (int, float, str)):
        return v
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, decimal.Decimal):
        return str(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    return str(v)


def conectar(cfg, base):
    """Abre la conexión de solo lectura a una base del servidor. `cfg` es la sección [sql04] del .ini.

    pyodbc se importa acá adentro para que el resto del módulo se pueda importar (y probar) sin el driver.
    """
    import pyodbc
    cs = (f"DRIVER={{SQL Server}};SERVER={cfg['server']};DATABASE={base};UID={cfg['user']};PWD={{{cfg['password']}}};"
          'APP=exportacion-rrhh')
    cn = pyodbc.connect(cs, timeout=20, readonly=True)
    # timeout de cada consulta (no de la conexión): las tablas con archivos tardan.
    cn.timeout = 900
    return cn


def main(argv=None):
    """Exporta todas las tablas de las bases indicadas. Devuelve 1 si alguna tabla no cuadra con el origen, 0 si todo bien."""
    p = argparse.ArgumentParser(description='Exporta el RRHH anterior (solo lectura).')
    p.add_argument('salida', help='Carpeta donde dejar la exportación (se rehace).')
    p.add_argument('--credenciales', required=True, help='Archivo .ini con la sección [sql04] (fuera del proyecto).')
    a = p.parse_args(argv)
    ini = configparser.ConfigParser(interpolation=None)
    if not ini.read(a.credenciales, encoding='utf-8') or 'sql04' not in ini:
        sys.exit(f'No pude leer la sección [sql04] de {a.credenciales}')
    cfg = ini['sql04']
    bases = [b.strip() for b in cfg.get('bases', 'ar_acceso,bd_RRHH,bd_SyeGral').split(',') if b.strip()]

    # La carpeta de salida se rehace entera: si existe se borra, así no quedan restos de una exportación anterior.
    destino = os.path.abspath(a.salida)
    if os.path.exists(destino):
        shutil.rmtree(destino)
    os.makedirs(os.path.join(destino, 'csv'))
    lite = sqlite3.connect(os.path.join(destino, 'legado.sqlite3'))
    manifiesto = {'origen': cfg['server'], 'bases': bases, 'exportado': dt.datetime.now().isoformat(timespec='seconds'),
                  'excluido': ['.'.join(s) for s in sorted(SECRETOS)], 'tablas': {}}
    t0 = time.time()
    for base in bases:
        cn = conectar(cfg, base)
        cur = cn.cursor()
        cur.execute("select t.name from sys.tables t where t.is_ms_shipped = 0 and t.name <> 'sysdiagrams' order by t.name")
        tablas = [r[0] for r in cur.fetchall()]
        # Una tabla del origen = una tabla en legado.sqlite3 (<base>__<tabla>) + un CSV.
        for nombre in tablas:
            cur.execute("""select c.name, ty.name from sys.columns c join sys.types ty on ty.user_type_id = c.user_type_id
                           where c.object_id = object_id(?) order by c.column_id""", f'dbo.{nombre}')
            cols = cur.fetchall()
            # Las columnas binarias se reemplazan por tres: ruta del archivo, tamaño y tipo.
            binarias = [c for c, t in cols if t in BINARIOS]
            salida = []
            for c, _t in cols:
                salida += [c + '__archivo', c + '__bytes', c + '__tipo'] if c in binarias else [c]
            tabla_lite = f'{base}__{nombre}'
            lite.execute(f'create table "{tabla_lite}" ({", ".join(chr(34) + s + chr(34) for s in salida)})')
            # Los secretos salen como NULL desde el servidor. Se pide también datalength() de cada binaria para verificar
            # luego que se leyeron todos los bytes.
            selects = [f'cast(null as varchar(1)) as [{c}]' if (base, nombre, c) in SECRETOS else f'[{c}]' for c, _t in cols]
            selects += [f'datalength([{b}]) as [__largo_{b}]' for b in binarias]
            cur.execute(f"select {', '.join(selects)} from [{nombre}]")
            nombres = [d[0] for d in cur.description]
            n_filas = n_bytes = n_arch = 0
            with open(os.path.join(destino, 'csv', tabla_lite + '.csv'), 'w', encoding='utf-8-sig', newline='') as f_csv:
                w = csv.writer(f_csv, delimiter=';')
                w.writerow(salida)
                while True:
                    # De a pocos registros: las filas con archivos pueden pesar mucho y no queremos todo en memoria.
                    lote = cur.fetchmany(25)
                    if not lote:
                        break
                    for fila in lote:
                        reg = dict(zip(nombres, fila))
                        out = []
                        for c, _t in cols:
                            v = reg[c]
                            if c not in binarias:
                                out.append(valor(v))
                                continue
                            if v is None:
                                out += [None, None, None]
                                continue
                            datos = bytes(v)
                            esperado = reg[f'__largo_{c}']
                            # Control de integridad: si los bytes leídos no coinciden con el largo que informa la base, se corta todo.
                            if esperado is not None and len(datos) != esperado:
                                sys.exit(f'{base}.{nombre}.{c}: se leyeron {len(datos)} bytes y la base dice {esperado}')
                            if not datos:
                                out += [None, 0, 'vacio']
                                continue
                            # El archivo se guarda por contenido (sha256): no se duplica si aparece en varias filas.
                            sha = hashlib.sha256(datos).hexdigest()
                            ext = tipo_de(datos)
                            rel = f'archivos/{base}/{nombre}/{sha[:2]}/{sha}.{ext}'
                            ruta = os.path.join(destino, *rel.split('/'))
                            if not os.path.exists(ruta):
                                os.makedirs(os.path.dirname(ruta), exist_ok=True)
                                with open(ruta, 'wb') as f:
                                    f.write(datos)
                            out += [rel, len(datos), ext]
                            n_bytes += len(datos)
                            n_arch += 1
                        lite.execute(f'insert into "{tabla_lite}" values ({", ".join("?" * len(out))})', out)
                        w.writerow(['' if x is None else x for x in out])
                        n_filas += 1
            lite.commit()
            # Verificación final de la tabla: filas exportadas vs. filas que tiene el origen ahora.
            cur.execute(f'select count(*) from [{nombre}]')
            en_origen = cur.fetchone()[0]
            manifiesto['tablas'][tabla_lite] = {'filas': n_filas, 'archivos': n_arch, 'bytes': n_bytes, 'filas_origen': en_origen}
            marca = '' if en_origen == n_filas else f'   ¡DIFERENCIA! origen {en_origen}'
            print(f'{tabla_lite:45} {n_filas:7} filas {n_arch:6} archivos {n_bytes / 1048576:9.1f} MB  ({time.time() - t0:5.0f} s){marca}',
                  flush=True)
        cn.close()
    lite.close()
    with open(os.path.join(destino, 'manifiesto.json'), 'w', encoding='utf-8') as f:
        json.dump(manifiesto, f, ensure_ascii=False, indent=1)
    tot = sum(i['bytes'] for i in manifiesto['tablas'].values())
    dif = [t for t, i in manifiesto['tablas'].items() if i['filas'] != i['filas_origen']]
    print(f"LISTO: {len(manifiesto['tablas'])} tablas, {sum(i['filas'] for i in manifiesto['tablas'].values())} filas, "
          f'{tot / 1073741824:.2f} GB de archivos en {time.time() - t0:.0f} s' + (f'  ¡{len(dif)} tablas con diferencias!' if dif else ''))
    return 1 if dif else 0


if __name__ == '__main__':
    sys.exit(main())
