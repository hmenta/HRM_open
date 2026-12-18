"""Formularios de Puestos: alta/edición de un puesto con su valuación y competencias, y edición del diccionario.

Ninguno de estos formularios muestra ni pide puntos, ponderaciones ni grados (eso es de Compensaciones): los niveles se ofrecen
solo con su número y su texto. `Puesto.puntos_referencia` tampoco está en el formulario.
"""
from django import forms
from django.db import transaction

from .models import Competencia, Factor, FactorNivel, Puesto, PuestoCompetencia, PuestoFactor, PuestoFuncion

NIVELES_COMPETENCIA = [(n, str(n)) for n in range(1, 6)]
CANTIDAD_BLANDAS = 5            # hasta cinco habilidades blandas por puesto (como la planilla)


def _texto_corto(texto, largo=90):
    texto = ' '.join((texto or '').split())
    return texto if len(texto) <= largo else texto[:largo - 1].rstrip() + '…'


class PuestoForm(forms.ModelForm):
    """Datos generales + funciones (una por línea) + un nivel por factor + competencias blandas y de Calidad / Medio ambiente.

    Los campos de valuación se arman en __init__ según los factores y el diccionario que haya en la base:
      nivel_<código> / espec_<código>   un select de nivel y el texto de especificación por factor (sin el de blandas)
      blanda_<i> / blanda_nivel_<i>     hasta 5 habilidades blandas del diccionario con su nivel requerido (1 a 5)
      calidad_<pk>                      el nivel requerido (1 a 5, o vacío = no se pide) de cada competencia de Calidad
    """
    funciones = forms.CharField(label='Funciones', required=False, widget=forms.Textarea(attrs={'rows': 8}),
                                help_text='Una función por línea. Se numeran solas.')

    class Meta:
        model = Puesto
        fields = ('nombre', 'area', 'departamento', 'codigo', 'categoria_convenio', 'fecha_relevamiento', 'realizada_por',
                  'estado', 'resumen', 'objetivo', 'supervisor_inmediato', 'asistente', 'subordinados')
        widgets = {
            'fecha_relevamiento': forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d'),
            'resumen': forms.Textarea(attrs={'rows': 4}),
            'objetivo': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['fecha_relevamiento'].input_formats = ['%Y-%m-%d', '%d/%m/%Y']
        self.factores = list(Factor.objects.filter(es_competencias=False).prefetch_related('niveles'))
        self.blandas_dicc = list(Competencia.objects.exclude(grupo=Competencia.Grupo.CALIDAD).order_by('grupo', 'orden', 'nombre'))
        self.calidad_dicc = list(Competencia.objects.filter(grupo=Competencia.Grupo.CALIDAD).order_by('orden', 'nombre'))
        marcas = {pf.factor_id: pf for pf in self.instance.factores.all()} if self.instance.pk else {}
        pedidas = {pc.competencia_id: pc for pc in self.instance.competencias.all()} if self.instance.pk else {}

        # Factores: el select ofrece "n - texto del nivel" (nunca los puntos).
        for f in self.factores:
            opciones = [('', 'Sin marcar')] + [(str(n.pk), f'{n.numero} - {_texto_corto(n.descripcion) or "(sin texto)"}') for n in f.niveles.all()]
            marca = marcas.get(f.id)
            self.fields[f'nivel_{f.codigo}'] = forms.ChoiceField(
                label=f.nombre, required=False, choices=opciones, initial=str(marca.nivel_id) if marca and marca.nivel_id else '')
            self.fields[f'espec_{f.codigo}'] = forms.CharField(
                label=f'Especialidad / Especificación ({f.nombre})', required=False, initial=marca.especificacion if marca else '',
                widget=forms.Textarea(attrs={'rows': 2}))

        # Habilidades blandas: cinco renglones competencia + nivel.
        actuales = [pc for pc in pedidas.values() if pc.competencia.grupo != Competencia.Grupo.CALIDAD]
        actuales.sort(key=lambda pc: (pc.orden, pc.id))
        opciones_c = [('', '— Ninguna —')] + [(str(c.pk), c.nombre) for c in self.blandas_dicc]
        for i in range(1, CANTIDAD_BLANDAS + 1):
            actual = actuales[i - 1] if i <= len(actuales) else None
            self.fields[f'blanda_{i}'] = forms.ChoiceField(
                label=f'Competencia {i}', required=False, choices=opciones_c, initial=str(actual.competencia_id) if actual else '')
            self.fields[f'blanda_nivel_{i}'] = forms.TypedChoiceField(
                label=f'Nivel requerido de la competencia {i}', required=False, coerce=int, empty_value=None,
                choices=[('', '—')] + NIVELES_COMPETENCIA, initial=actual.nivel_requerido if actual else '')

        # Calidad / Medio ambiente: una por competencia del diccionario.
        for c in self.calidad_dicc:
            actual = pedidas.get(c.id)
            self.fields[f'calidad_{c.pk}'] = forms.TypedChoiceField(
                label=c.nombre, required=False, coerce=int, empty_value=None,
                choices=[('', 'No se pide')] + NIVELES_COMPETENCIA, initial=actual.nivel_requerido if actual else '')

        if self.instance.pk:
            self.fields['funciones'].initial = '\n'.join(self.instance.funciones.values_list('texto', flat=True))

    # --- vistas de los campos para la plantilla (agrupados) ---
    def datos_generales(self):
        return [self[n] for n in ('nombre', 'area', 'departamento', 'codigo', 'categoria_convenio', 'fecha_relevamiento',
                                  'realizada_por', 'estado')]

    def organigrama(self):
        return [self[n] for n in ('supervisor_inmediato', 'asistente', 'subordinados')]

    def filas_factores(self):
        return [{'factor': f, 'nivel': self[f'nivel_{f.codigo}'], 'espec': self[f'espec_{f.codigo}']} for f in self.factores]

    def filas_blandas(self):
        return [{'n': i, 'competencia': self[f'blanda_{i}'], 'nivel': self[f'blanda_nivel_{i}']}
                for i in range(1, CANTIDAD_BLANDAS + 1)]

    def filas_calidad(self):
        return [{'competencia': c, 'nivel': self[f'calidad_{c.pk}']} for c in self.calidad_dicc]

    # --- validación ---
    def clean(self):
        datos = super().clean()
        # Cada nivel elegido tiene que ser de SU factor (el select ya lo limita, pero no se confía en el POST).
        for f in self.factores:
            valor = datos.get(f'nivel_{f.codigo}')
            if valor and not any(str(n.pk) == valor for n in f.niveles.all()):
                self.add_error(f'nivel_{f.codigo}', 'Elegí un nivel de la lista.')
        # Habilidades blandas: sin repetir, y con nivel si hay competencia.
        vistas = set()
        for i in range(1, CANTIDAD_BLANDAS + 1):
            comp, nivel = datos.get(f'blanda_{i}'), datos.get(f'blanda_nivel_{i}')
            if comp:
                if not any(str(c.pk) == comp for c in self.blandas_dicc):
                    self.add_error(f'blanda_{i}', 'Elegí una competencia de la lista.')
                elif comp in vistas:
                    self.add_error(f'blanda_{i}', 'Esta competencia ya está elegida en otro renglón.')
                vistas.add(comp)
                if not nivel:
                    self.add_error(f'blanda_nivel_{i}', 'Indicá el nivel requerido.')
            elif nivel:
                self.add_error(f'blanda_{i}', 'Elegí la competencia o quitá el nivel.')
        # Un puesto con el mismo nombre (sin importar mayúsculas ni tildes) sería un duplicado: la importación lo pisaría.
        from .importar_excel import normalizar
        nombre = datos.get('nombre')
        if nombre:
            clave = normalizar(nombre)
            otros = Puesto.objects.exclude(pk=self.instance.pk) if self.instance.pk else Puesto.objects.all()
            if any(normalizar(n) == clave for n in otros.values_list('nombre', flat=True)):
                self.add_error('nombre', 'Ya existe un puesto con ese nombre.')
        return datos

    @transaction.atomic
    def save(self, commit=True):
        puesto = super().save(commit=True)
        d = self.cleaned_data
        # Funciones: se reemplazan por las líneas del texto.
        puesto.funciones.all().delete()
        lineas = [l.strip() for l in (d.get('funciones') or '').splitlines() if l.strip()]
        PuestoFuncion.objects.bulk_create([PuestoFuncion(puesto=puesto, orden=i, texto=t) for i, t in enumerate(lineas, 1)])
        # Factores: un renglón por factor (con nivel null si no se marcó).
        for f in self.factores:
            pk = d.get(f'nivel_{f.codigo}')
            nivel = next((n for n in f.niveles.all() if str(n.pk) == pk), None) if pk else None
            PuestoFactor.objects.update_or_create(puesto=puesto, factor=f, defaults={
                'nivel': nivel, 'especificacion': (d.get(f'espec_{f.codigo}') or '').strip()})
        # Competencias: se reemplazan (blandas en el orden de los renglones, después las de Calidad).
        puesto.competencias.all().delete()
        orden = 0
        nuevas = []
        por_pk = {str(c.pk): c for c in self.blandas_dicc}
        for i in range(1, CANTIDAD_BLANDAS + 1):
            comp = d.get(f'blanda_{i}')
            if comp:
                orden += 1
                nuevas.append(PuestoCompetencia(puesto=puesto, competencia=por_pk[comp], nivel_requerido=d[f'blanda_nivel_{i}'], orden=orden))
        for c in self.calidad_dicc:
            nivel = d.get(f'calidad_{c.pk}')
            if nivel:
                orden += 1
                nuevas.append(PuestoCompetencia(puesto=puesto, competencia=c, nivel_requerido=nivel, orden=orden))
        PuestoCompetencia.objects.bulk_create(nuevas)
        return puesto


class CompetenciaForm(forms.ModelForm):
    """Edición de una competencia del diccionario (nombre, definición, grupo y orden)."""
    class Meta:
        model = Competencia
        fields = ('nombre', 'grupo', 'orden', 'definicion')
        widgets = {'definicion': forms.Textarea(attrs={'rows': 6})}

    def clean_nombre(self):
        nombre = ' '.join(self.cleaned_data['nombre'].split())
        from .importar_excel import normalizar
        otros = Competencia.objects.exclude(pk=self.instance.pk)
        if any(normalizar(n) == normalizar(nombre) for n in otros.values_list('nombre', flat=True)):
            raise forms.ValidationError('Ya existe una competencia con ese nombre.')
        return nombre

