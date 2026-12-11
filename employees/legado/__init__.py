"""Migración del sistema de RRHH anterior (SQL Server: bd_RRHH + bd_SyeGral) al RRHH nuevo.

Se usa con el comando:

    python manage.py importar_sistema_anterior <carpeta_legado> [--convertidos <carpeta>] [--simular] [--sin-archivos]

<carpeta_legado> es la exportación neutra del sistema viejo (legado.sqlite3 + archivos/ + manifiesto.json). Nunca se modifica.
<carpeta convertidos> es la salida de deploy/preparar_legado.py (los TIFF pasados a PDF sin pérdida + conversiones.json).

Módulos:
  normalizar   funciones puras: textos, fechas, horas, CUIL, motivo de baja, período de los recibos, colores...
  fuente       lectura de legado.sqlite3 (solo lectura) y del manifiesto
  archivos     ubicación de los archivos en MEDIA_ROOT (legajos/<nro>/...), hard-link o copia, TIFF convertidos
  informe      el informe por tabla de origen (consola + JSON)
  importador   el proceso completo, idempotente

Flujo de punta a punta: deploy/exportar_legado.py (SQL Server → carpeta neutra) → deploy/preparar_legado.py (TIFF → PDF)
→ este paquete, vía el comando de arriba. El importador es idempotente: se puede correr de nuevo y actualiza lo que cambió.
"""
