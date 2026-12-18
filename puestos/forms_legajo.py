"""Formularios de la sección «Competencias» del legajo: asignar puesto y leer las evaluaciones que llegan por POST.

Los nombres de los campos de la tabla son `estado_f<id>` / `obs_f<id>` (factores) y `estado_c<id>` / `obs_c<id>` (competencias).
Solo se leen los de las filas del puesto asignado: si llega cualquier otro (un factor o competencia que no es de ese puesto, un
estado que no existe) se rechaza TODO el guardado, para no dejar a medias una evaluación armada a mano.
"""
import re

from django import forms

from .models import EvaluacionCompetencia, Puesto

LARGO_OBSERVACION = 200      # la observación es una nota corta por fila
_CAMPO = re.compile(r'^(estado|obs)_([fc])(\d+)$')
ESTADOS_VALIDOS = {valor for valor, _ in EvaluacionCompetencia.Estado.choices}


class AsignarPuestoForm(forms.Form):
    """Elegir el puesto de un colaborador (asignarlo la primera vez o cambiarlo, esto último con confirmación)."""
    puesto = forms.ModelChoiceField(queryset=Puesto.objects.all(), label='Puesto', error_messages={
        'required': 'Elegí un puesto.', 'invalid_choice': 'Ese puesto no existe.'})


def leer_evaluaciones(post, claves_validas):
    """Lee del POST las evaluaciones de las filas `claves_validas` (conjunto de «f12» / «c7»).

    Devuelve (datos, errores): datos = {clave: (estado, observación)} para TODAS las filas (estado '' = sin evaluar);
    errores = lista de textos. Con algún error no hay que guardar nada."""
    errores = []
    for campo in post:
        m = _CAMPO.match(campo)
        if m and f'{m.group(2)}{m.group(3)}' not in claves_validas:
            errores.append('Llegó una fila que no corresponde al puesto asignado. Recargá la pantalla e intentá de nuevo.')
            break
    datos = {}
    for clave in claves_validas:
        estado = (post.get(f'estado_{clave}') or '').strip()
        obs = (post.get(f'obs_{clave}') or '').replace('\x00', '').strip()     # PostgreSQL no admite el carácter NUL en un texto
        if estado and estado not in ESTADOS_VALIDOS:
            errores.append('Hay un estado que no es válido.')
            break
        if len(obs) > LARGO_OBSERVACION:
            errores.append(f'Las observaciones admiten hasta {LARGO_OBSERVACION} caracteres.')
            break
        datos[clave] = (estado, obs)
    return datos, errores
