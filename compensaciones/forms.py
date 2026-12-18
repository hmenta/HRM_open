"""Formularios de Compensaciones (CONFIDENCIAL): edición de un grado, de los parámetros de la matriz y de la matriz de factores.

Los montos se aceptan en formato argentino («1.234.567,89») y también como «1234567.89»; los porcentajes se escriben como porcentaje
(«30» o «30,5» = 30 % o 30,5 %) y se guardan como fracción (0,30). Ningún formulario guarda por sí mismo: las vistas deciden si
guardan tal cual o recalculan (siempre con vista previa y confirmación).
"""
import re
from decimal import Decimal, InvalidOperation

from django import forms

from puestos.valuacion import redondear

CENTAVOS = Decimal('0.01')
_RE_MILES = re.compile(r'^\d{1,3}(\.\d{3})+$')


def parsear_numero(texto):
    """Texto -> Decimal. Acepta «1.234.567,89» (formato argentino), «1234567.89» y «1234567,89». Un punto solo seguido de
    exactamente tres dígitos («1.234») se toma como separador de miles, como se escribe acá. Lanza ValueError si no es un número."""
    t = (texto or '').strip().replace('$', '').replace('%', '').replace(' ', '').replace('\u00a0', '')
    if not t:
        raise ValueError('vacío')
    if ',' in t:
        t = t.replace('.', '').replace(',', '.')
    elif _RE_MILES.match(t):
        t = t.replace('.', '')
    try:
        valor = Decimal(t)
    except InvalidOperation:
        raise ValueError('no es un número') from None
    if not valor.is_finite():
        raise ValueError('no es un número')
    return valor


def formato_ar(valor, decimales=2):
    """Decimal -> «1.234.567,89» para mostrar en un campo de edición (vacío si no hay valor)."""
    if valor is None or valor == '':
        return ''
    cuantos = Decimal(1).scaleb(-decimales)
    texto = f'{redondear(valor, str(cuantos)):,.{decimales}f}'
    return texto.replace(',', '#').replace('.', ',').replace('#', '.')


class NumeroArgentinoField(forms.CharField):
    """Campo numérico que acepta formato argentino. `decimales`: cuántos guarda (redondea); `maximo`: tope exclusivo."""

    def __init__(self, *, decimales=2, minimo=Decimal('0'), maximo=Decimal('1E+12'), **kwargs):
        self.decimales, self.minimo, self.maximo = decimales, minimo, maximo
        kwargs.setdefault('widget', forms.TextInput(attrs={'inputmode': 'decimal', 'autocomplete': 'off'}))
        super().__init__(**kwargs)

    def prepare_value(self, value):
        if isinstance(value, Decimal):
            return formato_ar(value, self.decimales)
        return value

    def to_python(self, value):
        texto = super().to_python(value)
        if texto in (None, ''):
            return None
        try:
            numero = parsear_numero(texto)
        except ValueError:
            raise forms.ValidationError('Escribí un número, por ejemplo 1.234.567,89.') from None
        if self.minimo is not None and numero < self.minimo:
            raise forms.ValidationError('No puede ser negativo.' if self.minimo == 0 else f'Tiene que ser como mínimo {self.minimo}.')
        if self.maximo is not None and numero >= self.maximo:
            raise forms.ValidationError('El número es demasiado grande.')
        return redondear(numero, str(Decimal(1).scaleb(-self.decimales)))


class PorcentajeField(NumeroArgentinoField):
    """Se escribe y se muestra como porcentaje («30» = 30 %) y el valor limpio es la fracción (0,30)."""

    def __init__(self, **kwargs):
        kwargs.setdefault('decimales', 2)
        kwargs.setdefault('maximo', Decimal('1000'))
        super().__init__(**kwargs)

    def prepare_value(self, value):
        if isinstance(value, Decimal):                 # viene de la base: fracción -> porcentaje
            return formato_ar(value * 100, 2)
        return value

    def to_python(self, value):
        numero = super().to_python(value)
        return None if numero is None else redondear(numero / 100, '0.0001')


# ---------------------------------------------------------------------------------------------------------------------------
class GradoForm(forms.Form):
    """Todos los campos editables de un grado."""
    puntos_min = NumeroArgentinoField(label='Puntos desde', decimales=2, maximo=Decimal('1000000'))
    puntos_max = NumeroArgentinoField(label='Puntos hasta', decimales=2, maximo=Decimal('1000000'))
    categorias = forms.CharField(label='Categorías', required=False, max_length=200)
    flujo_carrera = forms.CharField(label='Flujo de carrera', required=False, max_length=250)
    minimo = NumeroArgentinoField(label='Mínimo ($)')
    p25 = NumeroArgentinoField(label='Percentil 25 ($)')
    p50 = NumeroArgentinoField(label='Percentil 50 ($)')
    p75 = NumeroArgentinoField(label='Percentil 75 ($)')
    maximo = NumeroArgentinoField(label='Máximo ($)')

    def __init__(self, *args, grado=None, **kwargs):
        if grado is not None and not (args and args[0] is not None) and 'initial' not in kwargs:
            kwargs['initial'] = {c: getattr(grado, c) for c in self.base_fields}
        super().__init__(*args, **kwargs)

    def clean(self):
        datos = super().clean()
        if datos.get('puntos_min') is not None and datos.get('puntos_max') is not None and datos['puntos_min'] > datos['puntos_max']:
            self.add_error('puntos_max', 'Tiene que ser mayor o igual que los puntos desde.')
        if datos.get('maximo') is not None and datos['maximo'] <= 0:
            self.add_error('maximo', 'El máximo tiene que ser mayor que cero.')
        # Al guardar tal cual, los montos tienen que ir en orden (mínimo ≤ P25 ≤ P50 ≤ P75 ≤ máximo). Al recalcular no hace falta:
        # el mínimo y los percentiles se reemplazan por los calculados desde el máximo.
        if self.data.get('accion') == 'guardar':
            orden = [('minimo', 'el mínimo'), ('p25', 'el percentil 25'), ('p50', 'el percentil 50'), ('p75', 'el percentil 75'),
                     ('maximo', 'el máximo')]
            for (a, nombre_a), (b, _) in zip(orden, orden[1:]):
                if datos.get(a) is not None and datos.get(b) is not None and datos[a] > datos[b]:
                    self.add_error(b, f'No puede ser menor que {nombre_a}.')
        return datos


class ParametrosForm(forms.Form):
    """Amplitud y progresión (en %) y vigencia de la matriz salarial."""
    amplitud = PorcentajeField(label='Amplitud (%)', help_text='Cuánto más grande es el máximo de un grado que su mínimo.')
    progresion = PorcentajeField(label='Progresión (%)', help_text='Cuánto más grande es el máximo de un grado que el del grado anterior.')
    vigencia = forms.DateField(label='Vigencia', required=False, widget=forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
                               input_formats=['%Y-%m-%d', '%d/%m/%Y'])

    def __init__(self, *args, parametros=None, **kwargs):
        if parametros is not None and not (args and args[0] is not None) and 'initial' not in kwargs:
            kwargs['initial'] = {'amplitud': parametros.amplitud, 'progresion': parametros.progresion, 'vigencia': parametros.vigencia}
        super().__init__(*args, **kwargs)


class FactoresForm(forms.Form):
    """Matriz de factores: puntos totales, ponderación de cada factor y puntos de cada nivel.
    Campos: puntos_totales, pond_<código>, pts_<código>_<nivel>."""
    puntos_totales = NumeroArgentinoField(label='Puntos totales de la matriz', decimales=2, maximo=Decimal('1000000'))

    def __init__(self, *args, factores=(), parametros=None, **kwargs):
        self.factores = list(factores)
        if not (args and args[0] is not None) and 'initial' not in kwargs:
            kwargs['initial'] = {'puntos_totales': parametros.puntos_totales if parametros else None}
            for f in self.factores:
                kwargs['initial'][f'pond_{f.codigo}'] = f.ponderacion
                for n in f.niveles.all():
                    kwargs['initial'][f'pts_{f.codigo}_{n.numero}'] = n.puntos
        super().__init__(*args, **kwargs)
        for f in self.factores:
            self.fields[f'pond_{f.codigo}'] = PorcentajeField(label=f'Ponderación de {f.nombre} (%)')
            for n in f.niveles.all():
                self.fields[f'pts_{f.codigo}_{n.numero}'] = NumeroArgentinoField(
                    label=f'Puntos de {f.nombre}, nivel {n.numero}', decimales=3, maximo=Decimal('100000'))

    def filas(self):
        """Una fila por factor para la plantilla: el factor, su campo de ponderación y los campos de sus niveles."""
        return [{'factor': f, 'pond': self[f'pond_{f.codigo}'],
                 'niveles': [{'numero': n.numero, 'campo': self[f'pts_{f.codigo}_{n.numero}']} for n in f.niveles.all()]}
                for f in self.factores]
