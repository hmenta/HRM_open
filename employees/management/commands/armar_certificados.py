"""Arma los certificados de ausencia del historial a partir de las novedades del sistema anterior que tenían comprobante.

Sin --de-verdad solo cuenta (no guarda nada). Se puede repetir sin duplicar: solo toma novedades que todavía no tienen certificado.
Antes completa en los tipos de novedad qué marcan (ausencia, llegada tarde, retiro antes) y cuáles son licencias con certificado.

Es un paso posterior a `importar_sistema_anterior`: ese comando trae las novedades y sus comprobantes; este las agrupa en
certificados (la lógica está en `employees.certificados.armar_desde_novedades`, el comando solo muestra el resultado).
"""
from django.core.management.base import BaseCommand

from employees import certificados


class Command(BaseCommand):
    help = 'Arma los certificados de ausencia del historial desde las novedades con comprobante (simulación salvo --de-verdad).'

    def add_arguments(self, parser):
        """Define --de-verdad (sin él, simulación)."""
        parser.add_argument('--de-verdad', action='store_true', help='Guarda los certificados (por defecto solo cuenta).')

    def handle(self, *args, **opciones):
        """Corre el armado y muestra el resumen: qué se configuró, cuántas novedades entran y cuántos certificados salen."""
        aplicar = opciones['de_verdad']
        r = certificados.armar_desde_novedades(aplicar=aplicar)
        self.stdout.write(('GUARDADO' if aplicar else 'SIMULACIÓN (no se guardó nada)') + ':')
        self.stdout.write(f"  tipos de novedad configurados ahora: {r['tipos_configurados']}")
        self.stdout.write(f"  novedades de licencia sin certificado: {r['novedades_de_licencia']} en {r['grupos']} períodos")
        self.stdout.write(f"  certificados {'creados' if aplicar else 'que se crearían'}: {r['certificados']} con {r['archivos']} archivos")
        self.stdout.write(f"  períodos sin comprobante (no se arman): {r['sin_comprobante']}")
        self.stdout.write(f"  por motivo: {r['por_motivo']}")
        self.stdout.write(f"  por cantidad de días (6 = seis o más): {r['por_dias']}")
