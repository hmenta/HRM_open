"""Paso previo a la migración (corre en la PC, no en el servidor): pasa a PDF sin pérdida los TIFF de la exportación.

    <venv>\\Scripts\\python.exe deploy\\preparar_legado.py <carpeta_legado> [--salida <carpeta>] [--procesos N] [--rehacer]

- Lee cada .tif de <carpeta_legado>/archivos/ (documentos, recibos, comprobantes...) y escribe el PDF en la carpeta de
  salida con la misma ruta relativa (por defecto <carpeta_legado>/../convertidos). La exportación NO se modifica.
- img2pdf no recomprime con pérdida: las páginas quedan con los mismos píxeles (los TIFF LZW se guardan con Flate) y
  los TIFF de varias páginas dan un PDF con las mismas páginas (se verifica la cantidad).
- Deja conversiones.json {ruta_tif: ruta_pdf} (rutas relativas, con /) que usa el importador
  (`manage.py importar_sistema_anterior <legado> --convertidos <salida>`); lo que no se pudo convertir queda en
  conversiones-errores.json y el importador usa el TIFF original.
- Se puede volver a correr: no rehace los PDF que ya están (salvo --rehacer).

Necesita img2pdf y Pillow (solo en la PC: `pip install img2pdf`; no hace falta en el contenedor).

Flujo: exportar_legado.py → este script → `manage.py importar_sistema_anterior --convertidos`. Los TIFF se pasan a PDF
porque los navegadores no los muestran; el importador reemplaza cada TIFF por su PDF si figura en conversiones.json.
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

# Cuenta las páginas de un PDF generado por img2pdf (cada página tiene /Type /Page; /Pages no cuenta por el lookahead).
_PAGINA = re.compile(rb'/Type\s*/Page(?![a-z])')


def convertir(origen, destino, rehacer=False):
    """Convierte un TIFF. Devuelve (estado, páginas, bytes_tif, bytes_pdf, error)."""
    import img2pdf
    from PIL import Image

    origen, destino = Path(origen), Path(destino)
    tam_tif = origen.stat().st_size
    # Si el PDF ya está y es más nuevo que el TIFF, no se rehace (permite retomar una corrida interrumpida).
    if not rehacer and destino.is_file() and destino.stat().st_size > 0 and destino.stat().st_mtime >= origen.stat().st_mtime:
        return 'ya_estaba', None, tam_tif, destino.stat().st_size, None
    try:
        with Image.open(origen) as im:
            paginas = getattr(im, 'n_frames', 1)
        with open(origen, 'rb') as f:
            pdf = img2pdf.convert(f.read())
        # Verificación: el PDF tiene que tener tantas páginas como cuadros el TIFF; si no, se descarta.
        encontradas = len(_PAGINA.findall(pdf))
        if encontradas != paginas:
            raise ValueError(f'el PDF tiene {encontradas} páginas y el TIFF {paginas}')
        destino.parent.mkdir(parents=True, exist_ok=True)
        # Se escribe a un .tmp y se renombra: un corte a mitad de camino no deja un PDF a medias.
        temporal = destino.with_name(destino.name + '.tmp')
        with open(temporal, 'wb') as f:
            f.write(pdf)
        os.replace(temporal, destino)
        return 'convertido', paginas, tam_tif, len(pdf), None
    except Exception as e:  # noqa: BLE001 - se informa y se sigue con el resto
        return 'error', None, tam_tif, 0, f'{type(e).__name__}: {e}'[:300]


def main(argv=None):
    """Recorre los TIFF de la exportación, los convierte (en paralelo) y deja los JSON con el resultado."""
    p = argparse.ArgumentParser(description='Pasa a PDF (sin pérdida) los TIFF de la exportación del RRHH anterior.')
    p.add_argument('legado', help='Carpeta de la exportación (la que tiene legado.sqlite3 y archivos/).')
    p.add_argument('--salida', help='Carpeta de los PDF (por defecto: <legado>/../convertidos).')
    p.add_argument('--procesos', type=int, default=max(1, min(6, (os.cpu_count() or 2) - 1)))
    p.add_argument('--rehacer', action='store_true', help='Vuelve a convertir aunque el PDF ya exista.')
    a = p.parse_args(argv)
    for flujo in (sys.stdout, sys.stderr):      # la consola de Windows (cp1252) no tiene «→»
        if hasattr(flujo, 'reconfigure'):
            flujo.reconfigure(errors='replace')

    legado = Path(a.legado).resolve()
    archivos = legado / 'archivos'
    if not archivos.is_dir():
        sys.exit(f'No encuentro {archivos}: la carpeta tiene que ser la exportación del sistema anterior.')
    salida = Path(a.salida).resolve() if a.salida else legado.parent / 'convertidos'
    if salida == legado or legado in salida.parents:
        sys.exit('La carpeta de salida no puede estar dentro de la exportación (no se modifica).')
    salida.mkdir(parents=True, exist_ok=True)

    # Los TIFF se buscan por extensión en archivos/ (el exportador ya les puso la extensión según su contenido).
    tifs = sorted(q for q in archivos.rglob('*') if q.is_file() and q.suffix.lower() in ('.tif', '.tiff'))
    print(f'{len(tifs)} TIFF en {archivos}  →  {salida}  ({a.procesos} procesos)', flush=True)
    t0 = time.time()
    conversiones, errores = {}, {}
    cuenta = {'convertido': 0, 'ya_estaba': 0, 'error': 0}
    bytes_tif = bytes_pdf = paginas = 0
    pares = []
    for tif in tifs:
        rel = tif.relative_to(legado).as_posix()
        pares.append((tif, rel, Path(rel).with_suffix('.pdf').as_posix()))

    def resultados():
        """(rel, rel_pdf, resultado) a medida que terminan. Con un solo proceso no se arma el pool (y anda importado desde
        cualquier lado, por ejemplo desde las pruebas)."""
        if a.procesos <= 1:
            for tif, rel, rel_pdf in pares:
                yield rel, rel_pdf, convertir(str(tif), str(salida / rel_pdf), a.rehacer)
            return
        with ProcessPoolExecutor(max_workers=a.procesos) as ex:
            trabajos = {ex.submit(convertir, str(tif), str(salida / rel_pdf), a.rehacer): (rel, rel_pdf)
                        for tif, rel, rel_pdf in pares}
            for fut in as_completed(trabajos):
                yield (*trabajos[fut], fut.result())

    # Se juntan los resultados a medida que llegan: el mapa conversiones.json solo incluye los que quedaron bien.
    for i, (rel, rel_pdf, res) in enumerate(resultados(), 1):
        estado, pags, b_tif, b_pdf, error = res
        cuenta[estado] += 1
        if estado == 'error':
            errores[rel] = error
            print(f'  NO SE PUDO: {rel}: {error}', flush=True)
            continue
        conversiones[rel] = rel_pdf
        bytes_tif += b_tif
        bytes_pdf += b_pdf
        paginas += pags or 0
        if i % 100 == 0:
            print(f'  {i}/{len(tifs)}  ({time.time() - t0:.0f} s)', flush=True)

    with open(salida / 'conversiones.json', 'w', encoding='utf-8') as f:
        json.dump(dict(sorted(conversiones.items())), f, ensure_ascii=False, indent=0)
    errores_json = salida / 'conversiones-errores.json'
    if errores:
        with open(errores_json, 'w', encoding='utf-8') as f:
            json.dump(errores, f, ensure_ascii=False, indent=1)
    elif errores_json.exists():
        errores_json.unlink()
    resumen = {'tiff': len(tifs), **cuenta, 'paginas_convertidas_ahora': paginas, 'mb_tif': round(bytes_tif / 1048576, 1),
               'mb_pdf': round(bytes_pdf / 1048576, 1), 'segundos': round(time.time() - t0, 1)}
    with open(salida / 'conversiones-resumen.json', 'w', encoding='utf-8') as f:
        json.dump(resumen, f, ensure_ascii=False, indent=1)
    print(f"Listo en {resumen['segundos']} s: {cuenta['convertido']} convertidos, {cuenta['ya_estaba']} ya estaban, "
          f"{cuenta['error']} con error. TIFF {resumen['mb_tif']} MB → PDF {resumen['mb_pdf']} MB.")
    if errores:
        print(f'Los {len(errores)} que no se pudieron convertir están en {errores_json}: el importador usa el TIFF original.')
    print(f"Mapa para el importador: {salida / 'conversiones.json'}")


if __name__ == '__main__':
    main()
