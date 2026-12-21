"""Genera las miniaturas cuadradas (centradas en la cara) de las fotos de legajo que ya existen.

    python manage.py encuadrar_fotos                 solo los legajos con foto y sin miniatura
    python manage.py encuadrar_fotos --todas         recalcula las automáticas (las ajustadas a mano no se tocan)
    python manage.py encuadrar_fotos --forzar        recalcula TODAS, también las ajustadas a mano (implica --todas)
    python manage.py encuadrar_fotos --simular       calcula y cuenta, sin escribir nada
    python manage.py encuadrar_fotos --sin-detector  sigue aunque falte OpenCV: todas salen «sin cara» (centradas)

Sin OpenCV (o sin sus clasificadores de caras) el comando avisa y no corre, salvo con --sin-detector: sin detector las
miniaturas quedan sin centrar en la cara y habría que volver a correrlo después.

Se corre una vez al desplegar esta función. No muestra nombres: los errores se identifican por el id del legajo.
"""
from django.core.management.base import BaseCommand, CommandError

from employees import fotos
from employees.models import Employee


class Command(BaseCommand):
    help = 'Genera las miniaturas de las fotos de legajo (encuadre automático centrado en la cara).'

    def add_arguments(self, parser):
        parser.add_argument('--todas', action='store_true', help='Recalcula también las que ya tienen miniatura (las automáticas).')
        parser.add_argument('--forzar', action='store_true', help='Recalcula todas, también las ajustadas a mano (implica --todas).')
        parser.add_argument('--sin-detector', action='store_true', dest='sin_detector',
                            help='Corre aunque no haya OpenCV: no se buscan caras y todas salen centradas (sin cara).')
        parser.add_argument('--simular', action='store_true', help='No escribe nada: calcula y cuenta.')

    def handle(self, *args, **opts):
        forzar, simular = opts['forzar'], opts['simular']
        todas = opts['todas'] or forzar
        if opts['sin_detector']:
            self.stderr.write('Sin detector de caras: las fotos se encuadran centradas (sin cara).')
            with fotos.sin_detector():
                return self._procesar(todas, forzar, simular)
        disponible, motivo = fotos.detector_disponible()
        if not disponible:
            raise CommandError(f'{motivo} No se genera nada: las miniaturas no quedarían centradas en la cara. '
                               'Instalá OpenCV (pip install -r requirements.txt) o usá --sin-detector.')
        return self._procesar(todas, forzar, simular)

    def _procesar(self, todas, forzar, simular):
        consulta = Employee.objects.exclude(photo='').exclude(photo__isnull=True).order_by('pk')
        pks = []
        for pk, miniatura, marco in consulta.values_list('pk', 'photo_thumb', 'photo_frame'):
            manual = isinstance(marco, dict) and marco.get('origen') == 'manual'
            if not miniatura:
                pks.append(pk)
            elif todas and (forzar or not manual):
                pks.append(pk)
        total = {'procesadas': 0, 'con cara': 0, 'sin cara': 0, 'errores': 0}
        for i, pk in enumerate(pks, 1):
            emp = Employee.objects.get(pk=pk)
            try:
                if simular:
                    datos = fotos.encuadre_automatico(fotos.abrir(emp))
                    ok = True
                else:
                    ok = fotos.actualizar_miniatura(emp)
                    datos = emp.photo_frame
            except Exception as e:
                ok, datos = False, None
                self.stderr.write(f'Legajo id {pk}: {type(e).__name__}')
            if not ok or not datos:
                total['errores'] += 1
                if not simular:
                    self.stderr.write(f'Legajo id {pk}: no se pudo generar la miniatura')
            else:
                total['procesadas'] += 1
                total['con cara' if datos['origen'] == 'cara' else 'sin cara'] += 1
            if i % 50 == 0:
                self.stdout.write(f'  {i} de {len(pks)}...')
        prefijo = 'Simulación: ' if simular else ''
        self.stdout.write(f"{prefijo}procesadas {total['procesadas']} (con cara {total['con cara']}, "
                          f"sin cara {total['sin cara']}), errores {total['errores']}.")
