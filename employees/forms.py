"""Formularios de la app «employees».

Reúne los formularios que usan las vistas:

- EmployeeForm: alta y edición del legajo. Normaliza DNI/CUIL/correo, impide duplicados y oculta los campos
  sensibles (sueldo, banco, salud) a quien no tiene el permiso employees.view_sensitive.
- RehireForm: reingreso de una persona dada de baja.
- Formsets de documentos del legajo y de grupo familiar, que se guardan junto con el legajo.
- AbsenceCertificateForm: certificados de ausencia (con varios archivos adjuntos); al guardar, el certificado
  genera las novedades de cada día hábil (ver certificados.py).
- CargaRecibosForm: pantalla de carga masiva de recibos de sueldo (la lógica de fondo está en recibos_carga.py).
"""
import datetime

from django import forms
from django.conf import settings
from django.db.models import Q
from django.forms import BaseInlineFormSet, inlineformset_factory, TextInput, ClearableFileInput

from puestos import asignacion

from . import certificados, fotos
from .models import (AbsenceCertificate, AbsenceCertificateDocument, Employee, EmployeeDocument, FamilyMember, LeaveType,
                     NoveltyReason)
from .validators import validar_adjunto


# Campos que solo ve y edita quien tiene el permiso «Puede ver sueldo, banco y salud» (employees.view_sensitive).
# Sin el permiso no se muestran en la pantalla, no viajan en el HTML y se conservan tal cual al guardar.
CAMPOS_SENSIBLES = [
    'gross_salary', 'bank_name', 'bank_account_type', 'bank_account_number', 'cbu',
    'blood_type', 'medical_notes', 'medical_fit_date', 'health_plan', 'health_plan_tier',
    'beneficiary_name', 'beneficiary_birth_date', 'beneficiary_document',
]
PERMISO_SENSIBLES = 'employees.view_sensitive'


def _fecha():
    """Widget de fecha: el selector nativo del navegador (type=date); el formato ISO es el que ese input espera."""
    return forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d')


def _texto(**extra):
    """Widget de texto con el estilo de Bootstrap; `extra` suma atributos HTML (inputmode, list, maxlength...)."""
    return forms.TextInput(attrs={'class': 'form-control', **extra})


# --- FORMULARIO DEL LEGAJO ---

class EmployeeForm(forms.ModelForm):
    """Alta y edición de un legajo.

    Se le pasa `usuario=` para decidir si se muestran los campos sensibles. Los chequeos de unicidad dicen de quién
    es el dato repetido, para que RR.HH. no cree un legajo nuevo cuando lo que corresponde es un reingreso.
    """

    class Meta:
        model = Employee
        fields = [
            # identificación y contacto
            'employee_leg', 'dni', 'cuil', 'first_name', 'last_name',
            'email', 'phone', 'mobile_phone',
            # datos personales
            'sex', 'birth_date', 'birth_country', 'marital_status', 'driver_license', 'driver_license_class',
            'emergency_contact',
            # domicilio
            'street', 'street_number', 'floor', 'apartment', 'postal_code', 'city', 'state',
            # laborales y egreso
            'is_active', 'hire_date', 'area_rel', 'sector_rel', 'hiring_type', 'social_work_rel',
            'agreement_rel', 'termination_date', 'termination_reason_rel', 'termination_notes',
            # estudios
            'education_level', 'education_completed', 'studying',
            # reservados (se quitan en __init__ si la persona no tiene el permiso)
            *CAMPOS_SENSIBLES,
            'photo',
        ]
        widgets = {
            'hire_date': _fecha(), 'termination_date': _fecha(), 'birth_date': _fecha(),
            'medical_fit_date': _fecha(), 'beneficiary_birth_date': _fecha(),
            'first_name': _texto(), 'last_name': _texto(),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'phone': _texto(), 'mobile_phone': _texto(),
            'street': _texto(), 'street_number': _texto(), 'floor': _texto(), 'apartment': _texto(),
            'postal_code': _texto(), 'city': _texto(), 'state': _texto(),
            'hiring_type': _texto(),
            'area_rel': forms.Select(attrs={'class': 'form-select'}),
            'sector_rel': forms.Select(attrs={'class': 'form-select'}),
            'social_work_rel': forms.Select(attrs={'class': 'form-select'}),
            'agreement_rel': forms.Select(attrs={'class': 'form-select'}),
            'employee_leg': _texto(), 'dni': _texto(inputmode='numeric'), 'cuil': _texto(),
            'termination_reason_rel': forms.Select(attrs={'class': 'form-select'}),
            'termination_notes': _texto(),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'photo': forms.ClearableFileInput(attrs={'class': 'form-control', 'accept': '.jpg,.jpeg,.png,.webp'}),
            'sex': forms.Select(attrs={'class': 'form-select'}),
            'birth_country': _texto(), 'marital_status': _texto(list='estados-civiles'),
            'driver_license_class': _texto(),
            'emergency_contact': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
            'education_level': _texto(list='niveles-estudio'),
            # reservados
            'gross_salary': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
            'bank_name': _texto(), 'bank_account_type': _texto(), 'bank_account_number': _texto(),
            'cbu': _texto(inputmode='numeric', maxlength='30'), 'blood_type': _texto(),
            'medical_notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'health_plan': _texto(), 'health_plan_tier': _texto(),
            'beneficiary_name': _texto(), 'beneficiary_document': _texto(),
        }

    # Puesto: se elige de los del módulo Puestos y se guarda con asignacion.asignar (que lo registra), no como texto del legajo.
    # show_hidden_initial manda también lo que se veía al abrir la pantalla: si nadie lo tocó no se guarda, y si otra persona lo
    # cambió mientras tanto se avisa en vez de pisarlo.
    puesto = asignacion.PuestoField(required=False, empty_label='Sin puesto', show_hidden_initial=True)
    puesto_desde = forms.DateField(label='Ocupa el puesto desde', required=False, widget=_fecha(), show_hidden_initial=True,
                                   help_text='Si no la sabés, podés completarla después.')

    # Encuadre de la foto: no son campos del modelo. Los completa el editor de «Editar legajo» (ver static/rrhh/js/encuadre.js).
    # Son texto a propósito: el parseo lo hace fotos.normalizar, así que un valor basura (texto, nan, inf) se ignora sin dar
    # error de formulario y uno fuera de rango se recorta.
    encuadre_x = forms.CharField(required=False, widget=forms.HiddenInput)
    encuadre_y = forms.CharField(required=False, widget=forms.HiddenInput)
    encuadre_lado = forms.CharField(required=False, widget=forms.HiddenInput)
    encuadre_auto = forms.BooleanField(required=False, widget=forms.HiddenInput)

    def __init__(self, *args, usuario=None, **kwargs):
        super().__init__(*args, **kwargs)
        marco = self.instance.photo_frame if isinstance(self.instance.photo_frame, dict) else {}
        for campo, clave in (('encuadre_x', 'x'), ('encuadre_y', 'y'), ('encuadre_lado', 'lado')):
            self.fields[campo].initial = marco.get(clave)
        self.usuario = usuario
        self._editando = bool(self.instance.pk)
        self.cambio_puesto = None          # lo completa save(): el CambioPuesto registrado, si hubo
        self.puesto_actual = asignacion.puesto_asignado(self.instance)
        self.fields['puesto'].widget.attrs['data-puesto-desde'] = 'id_puesto_desde'      # puesto-legajo.js
        if self.puesto_actual:
            self.fields['puesto'].initial = self.puesto_actual.puesto_id
            self.fields['puesto_desde'].initial = self.puesto_actual.desde
            self.fields['puesto_desde'].help_text = ''
        elif self.instance.position:
            self.fields['puesto'].help_text = f'Figura escrito «{self.instance.position}»: elegí el que corresponda de la lista.'
        # En la base es opcional (un legajo migrado no la tiene), pero al cargar o editar se pide.
        self.fields['hire_date'].required = True
        self.fields['sex'].choices = [('', 'Sin especificar')] + list(Employee.SEX_CHOICES)
        # La plantilla consulta mostrar_sensibles para dibujar (o no) la sección de datos reservados.
        self.mostrar_sensibles = bool(usuario and usuario.has_perm(PERMISO_SENSIBLES))
        if not self.mostrar_sensibles:
            # Los campos que no están en el formulario no se tocan al guardar: sueldo, CBU, etc. se conservan.
            for nombre in CAMPOS_SENSIBLES:
                self.fields.pop(nombre, None)

    def save(self, commit=True):
        """Guarda el legajo y le avisa qué encuadre de foto se pidió. Si la foto es nueva se encuadra sola; si no,
        «volver al automático» recalcula y un encuadre distinto del guardado se toma como ajuste manual.
        Valores fuera de rango se recortan y la basura se ignora (fotos.normalizar): nunca es un error del formulario."""
        pedido = None
        if 'photo' not in self.changed_data:
            if self.cleaned_data.get('encuadre_auto'):
                pedido = 'auto'
            else:
                nuevo = fotos.normalizar({'x': self.cleaned_data.get('encuadre_x'), 'y': self.cleaned_data.get('encuadre_y'),
                                          'lado': self.cleaned_data.get('encuadre_lado')}, origen='manual')
                actual = self.instance.photo_frame if isinstance(self.instance.photo_frame, dict) else {}
                if nuevo and any(abs(nuevo[k] - float(actual.get(k) or 0)) > 0.0005 or k not in actual
                                 for k in ('x', 'y', 'lado')):
                    pedido = {k: nuevo[k] for k in ('x', 'y', 'lado')}
        self.instance._encuadre_pedido = pedido
        legajo = super().save(commit=commit)
        if commit and self._toca_puesto():
            self.cambio_puesto = asignacion.asignar(legajo, self.cleaned_data.get('puesto'), self.cleaned_data.get('puesto_desde'),
                                                    self.usuario, 'Editar legajo' if self._editando else 'Alta del legajo')
        return legajo

    def _toca_puesto(self):
        return bool({'puesto', 'puesto_desde'} & set(self.changed_data))

    def _clean_puesto(self, datos):
        """Puesto y fecha, juntos. Solo se revisan si cambiaron ellos o la fecha de ingreso."""
        if self.errors.get('puesto') or self.errors.get('puesto_desde'):
            return
        puesto, desde, actual = datos.get('puesto'), datos.get('puesto_desde'), self.puesto_actual
        if self._toca_puesto():
            visto = (self.data.get(self.add_initial_prefix('puesto')) or '', self.data.get(self.add_initial_prefix('puesto_desde')) or '')
            guardado = (str(actual.puesto_id), actual.desde.isoformat() if actual.desde else '') if actual else ('', '')
            if visto != guardado:
                self.add_error('puesto', 'Otra persona cambió el puesto de este legajo mientras lo editabas. Recargá la página para '
                                         'ver el actual.')
                return
            if not puesto:
                if desde and 'puesto_desde' in self.changed_data:
                    self.add_error('puesto', 'Elegí el puesto.')
                return
            if asignacion.falta_la_fecha(actual, puesto, desde):
                self.add_error('puesto_desde', 'Indicá desde cuándo ocupa el puesto.')
                return
        if puesto and (self._toca_puesto() or 'hire_date' in self.changed_data):
            error = asignacion.error_de_fecha(desde, datos.get('hire_date'))
            if error:
                self.add_error('puesto_desde', error)

    def _ya_existe(self, campo, valor, que):
        """Una persona = un legajo: el DNI, el CUIL, el número de legajo y el correo no se repiten. El mensaje dice de quién es.

        `campo` es el filtro del ORM (puede llevar lookups, como email__iexact) y `que` completa el texto del error.
        Se excluye el propio legajo para que editarlo sin tocar el dato no falle.
        """
        otro = Employee.objects.filter(**{campo: valor}).exclude(pk=self.instance.pk).first()
        if otro:
            donde = f' (legajo {otro.employee_leg})' if otro.employee_leg else ''
            raise forms.ValidationError(
                f'Ya existe un legajo con {que}: {otro.last_name}, {otro.first_name}{donde}. '
                'Si la persona volvió a ingresar, registrá el reingreso desde su ficha en vez de crear otro legajo.')

    def clean_employee_leg(self):
        """Número de legajo sin espacios; vacío se guarda como NULL (así el unique no choca entre legajos sin número)."""
        leg = (self.cleaned_data.get('employee_leg') or '').strip()
        if not leg:
            return None
        self._ya_existe('employee_leg', leg, f'el número {leg}')
        return leg

    def clean_dni(self):
        """Deja el DNI solo con dígitos y verifica que no esté en otro legajo."""
        # Se guardan solo los números: 30.111.222 y 30111222 son el mismo DNI
        dni = self.cleaned_data.get('dni')
        if not dni:
            return None
        solo_numeros = ''.join(ch for ch in dni if ch.isdigit())
        if not solo_numeros:
            raise forms.ValidationError('El DNI tiene que tener números.')
        self._ya_existe('dni', solo_numeros, 'ese DNI')
        return solo_numeros

    def clean_cuil(self):
        """Da formato XX-XXXXXXXX-X al CUIL (si tiene 11 dígitos) y verifica que no esté repetido."""
        # 20301112224 se guarda como 20-30111222-4 (igual que al importar); si no tiene 11 números queda como se escribió
        cuil = (self.cleaned_data.get('cuil') or '').strip()
        if not cuil:
            return None
        d = ''.join(ch for ch in cuil if ch.isdigit())
        cuil = f'{d[:2]}-{d[2:10]}-{d[10]}' if len(d) == 11 else cuil
        self._ya_existe('cuil', cuil, 'ese CUIL')
        return cuil

    def clean_email(self):
        """Correo en minúsculas; se compara sin distinguir mayúsculas contra los demás legajos."""
        # Vacío se guarda como NULL: el correo es único y opcional (muchos legajos del sistema anterior no lo tienen)
        email = (self.cleaned_data.get('email') or '').strip().lower() or None
        if email:
            self._ya_existe('email__iexact', email, 'ese correo')
        return email

    def clean(self):
        """Validación cruzada: el egreso no puede ser anterior al ingreso."""
        datos = super().clean()
        ingreso, egreso = datos.get('hire_date'), datos.get('termination_date')
        if ingreso and egreso and egreso < ingreso:
            self.add_error('termination_date', 'La fecha de egreso no puede ser anterior a la de ingreso.')
        self._clean_puesto(datos)
        return datos


class RehireForm(forms.Form):
    """Reingreso de una persona dada de baja: el ingreso que terminó pasa al historial y el legajo se reactiva."""
    # Solo la fecha es obligatoria; lo demás se completa únicamente si cambia (ver Employee.registrar_reingreso).
    hire_date = forms.DateField(label='Fecha del nuevo ingreso', widget=_fecha())
    employee_leg = forms.CharField(label='Nuevo número de legajo', required=False, max_length=50, widget=_texto(),
                                   help_text='Dejalo vacío si conserva el mismo número.')
    puesto = asignacion.PuestoField(required=False, empty_label='El mismo que tenía',
                                    help_text='Lo ocupa desde la fecha del nuevo ingreso.')
    notes = forms.CharField(label='Observaciones del ingreso anterior', required=False,
                            widget=forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
                            help_text='Se guardan junto al ingreso que se archiva (por ejemplo, por qué se fue).')


# =========================================================================
# FORMSET PARA GESTIONAR MÚLTIPLES DOCUMENTOS ADJUNTOS EN LA MISMA VISTA
# =========================================================================
EmployeeDocumentFormSet = inlineformset_factory(
    Employee,
    EmployeeDocument,
    fields=['doc_type', 'title', 'document', 'document_date'],
    extra=1,          # Muestra por defecto una línea vacía para adjuntar un nuevo documento
    can_delete=True,   # Habilita la opción de tildar para eliminar documentos existentes
    widgets={
        'doc_type': TextInput(attrs={'class': 'form-control', 'list': 'tipos-documento', 'placeholder': 'Ej: DNI, Alta Temprana, Otros'}),
        'title': TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: DNI frente y dorso, Título secundario'}),
        'document': ClearableFileInput(attrs={'class': 'form-control'}),
        'document_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
    },
    # El ejemplo va como ayuda, debajo del campo: en el rótulo ocupaba dos renglones y corría el campo respecto de los de al lado.
    labels={'title': 'Título'},
    help_texts={'title': 'Ej: DNI, Examen Médico, Certificado, etc.'},
)

# =========================================================================
# GRUPO FAMILIAR (se edita dentro del legajo, validado y guardado junto con él)
# =========================================================================
PARENTESCOS = ['Cónyuge', 'Hijo/a', 'Padre', 'Madre', 'Conviviente', 'Familiar a cargo']
_CAMPOS_FAMILIA = ['relationship', 'full_name', 'birth_date', 'document_type', 'document_number', 'alive', 'anses']


class BaseFamiliaFormSet(BaseInlineFormSet):
    """Los familiares nuevos se agregan al final del orden."""

    def save_new(self, form, commit=True):
        # Se arma el objeto sin guardar para poder asignarle el `order` antes del save.
        # El contador se calcula una sola vez (con el mayor orden existente) y se va incrementando por cada nuevo.
        obj = super().save_new(form, commit=False)
        self._ultimo_orden = getattr(self, '_ultimo_orden', None)
        if self._ultimo_orden is None:
            existentes = [f.instance.order for f in self.forms if f.instance.pk]
            self._ultimo_orden = max(existentes, default=0)
        self._ultimo_orden += 1
        obj.order = self._ultimo_orden
        if commit:
            obj.save()
        return obj


class FamiliarForm(forms.ModelForm):
    """Un integrante del grupo familiar dentro del formset del legajo."""

    class Meta:
        model = FamilyMember
        fields = _CAMPOS_FAMILIA

    def clean_full_name(self):
        """Colapsa los espacios repetidos o de los bordes."""
        return ' '.join((self.cleaned_data.get('full_name') or '').split())

    def clean_birth_date(self):
        """No se acepta una fecha de nacimiento futura."""
        fecha = self.cleaned_data.get('birth_date')
        if fecha and fecha > datetime.date.today():
            raise forms.ValidationError('La fecha de nacimiento no puede ser futura.')
        return fecha


def familia_formset(puede_reservados=False):
    """Clase del formset de familiares. «A cargo en la prepaga» es un dato reservado: solo está con el permiso
    employees.view_sensitive; sin él ni se muestra, ni viaja, ni se modifica al guardar."""
    campos = _CAMPOS_FAMILIA + (['in_health_plan'] if puede_reservados else [])
    return inlineformset_factory(
        Employee, FamilyMember, form=FamiliarForm, formset=BaseFamiliaFormSet, fields=campos, extra=2, can_delete=True,
        widgets={
            'relationship': TextInput(attrs={'class': 'form-control', 'list': 'parentescos', 'placeholder': 'Ej: Hijo/a, Cónyuge'}),
            'full_name': TextInput(attrs={'class': 'form-control', 'placeholder': 'Apellido y nombre'}),
            'birth_date': forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
            'document_type': TextInput(attrs={'class': 'form-control', 'placeholder': 'DNI'}),
            'document_number': TextInput(attrs={'class': 'form-control', 'inputmode': 'numeric'}),
            'alive': forms.NullBooleanSelect(attrs={'class': 'form-select'}),
            'anses': forms.NullBooleanSelect(attrs={'class': 'form-select'}),
            'in_health_plan': forms.NullBooleanSelect(attrs={'class': 'form-select'}),
        })


# --- CERTIFICADOS DE AUSENCIA ---

class EmpleadoChoiceField(forms.ModelChoiceField):
    """Selector de persona: muestra «Apellido, Nombre · legajo N» y marca las bajas, para distinguir homónimos."""

    def label_from_instance(self, obj):
        leg = f' · legajo {obj.employee_leg}' if obj.employee_leg else ''
        baja = '' if obj.is_active else ' (baja)'
        return f'{obj.last_name}, {obj.first_name}{leg}{baja}'


class MultipleFileInput(forms.ClearableFileInput):
    """Input de archivo que acepta elegir varios a la vez (Django lo exige de forma explícita desde la 4.2)."""
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """Varios archivos en un solo campo (para elegir todas las hojas de un certificado de una vez)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault('widget', MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        # Django entrega una lista con todos los archivos: cada uno se limpia como un FileField común y además
        # se valida con validar_adjunto (extensión, tamaño y contenido).
        archivos = data if isinstance(data, (list, tuple)) else [data]
        limpios = []
        for archivo in archivos:
            if not archivo:
                continue
            limpio = super().clean(archivo, initial)
            validar_adjunto(limpio)
            limpios.append(limpio)
        return limpios


class AbsenceCertificateForm(forms.ModelForm):
    """Alta y edición de un certificado. Al guardarlo, el certificado genera (o corrige) una novedad por cada día hábil del
    período en el legajo de la persona; ver certificados.sincronizar()."""
    # Campos que no son del modelo: los archivos nuevos, los viejos a quitar y la opción de pisar novedades existentes.
    employee = EmpleadoChoiceField(queryset=Employee.objects.order_by('last_name', 'first_name'), label='Empleado',
                                   widget=forms.Select(attrs={'class': 'form-select select2-enable'}))
    leave_type = forms.ModelChoiceField(queryset=LeaveType.objects.none(), label='Tipo de ausencia',
                                        widget=forms.Select(attrs={'class': 'form-select'}),
                                        help_text='Es lo que va a figurar en el legajo, día por día, dentro del período.')
    motivo = forms.ModelChoiceField(queryset=NoveltyReason.objects.none(), label='Motivo', required=False,
                                    widget=forms.Select(attrs={'class': 'form-select'}),
                                    help_text='Enfermedad, Cita Médica, Sin justificar... Queda en cada novedad del período.')
    archivos = MultipleFileField(required=False, label='Archivos del certificado',
                                 widget=MultipleFileInput(attrs={'accept': '.pdf,.jpg,.jpeg,.png'}),
                                 help_text='PDF, JPG o PNG de hasta %d MB cada uno. Podés elegir varios a la vez.' % settings.SUBIDA_MAX_MB)
    quitar = forms.ModelMultipleChoiceField(queryset=AbsenceCertificateDocument.objects.none(), required=False,
                                            widget=forms.CheckboxSelectMultiple, label='Quitar archivos')
    reemplazar = forms.BooleanField(required=False, label='Reemplazar las novedades que ya hay en esos días',
                                    help_text='Solo si el período pisa otras novedades (por ejemplo una llegada tarde ese día).')

    class Meta:
        model = AbsenceCertificate
        fields = ['employee', 'leave_type', 'motivo', 'start_date', 'end_date', 'observations']
        widgets = {
            'employee': forms.Select(attrs={'class': 'form-select select2-enable'}),
            'start_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'end_date': forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}, format='%Y-%m-%d'),
            'observations': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Detalles adicionales...'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Tipos ofrecidos: los activos que son ausentismo (total o parcial) o licencia con certificado.
        tipos = (Q(absence_kind__in=['TOTAL', 'PARCIAL']) | Q(certificate_reason__gt='')) & Q(active=True)
        if self.instance.pk and self.instance.leave_type_id:
            tipos |= Q(pk=self.instance.leave_type_id)          # el tipo que ya tiene, aunque hoy no figure como licencia
        self.fields['leave_type'].queryset = LeaveType.objects.filter(tipos).order_by('name')
        motivos = Q(active=True)
        if self.instance.pk and self.instance.motivo_id:
            motivos |= Q(pk=self.instance.motivo_id)
        self.fields['motivo'].queryset = NoveltyReason.objects.filter(motivos).order_by('name')
        if self.instance.pk:
            self.fields['employee'].disabled = True         # si se cargó a la persona equivocada: borrar y cargar de nuevo
            self.fields['employee'].help_text = 'Para cambiar de persona, borrá el certificado y cargalo de nuevo.'
            self.fields['quitar'].queryset = self.instance.documents.all()
            self.fields['quitar'].label_from_instance = lambda doc: doc.filename()
        else:
            del self.fields['quitar']

    def clean(self):
        """Valida el período y avisa si pisaría novedades que la persona ya tiene en esos días."""
        datos = super().clean()
        persona, tipo, desde, hasta = (datos.get(k) for k in ('employee', 'leave_type', 'start_date', 'end_date'))
        motivo = datos.get('motivo')
        if motivo is not None and motivo.requires_detail:
            self.add_error('motivo', f'«{motivo.name}» pide un detalle: cargalo desde la carga rápida, que tiene el campo del detalle.')
        if tipo is not None and tipo.clase_ausentismo == 'PARCIAL' and desde and hasta and hasta != desde:
            self.add_error('end_date', 'Una ausencia parcial es de un solo día: poné la misma fecha en «hasta» '
                                       '(o usá la carga rápida, que carga un certificado por día).')
        elif desde and hasta and hasta >= desde:
            if (hasta - desde).days > certificados.MAX_DIAS:
                self.add_error('end_date', 'El período es demasiado largo: revisá el año.')
            elif persona and tipo and not datos.get('reemplazar'):
                # Si no se tildó «reemplazar», cualquier novedad incompatible ya cargada frena el alta.
                malos = certificados.conflictos(persona.pk, tipo, desde, hasta, self.instance.pk)
                if malos:
                    detalle = ', '.join(f'{c.fecha:%d/%m/%Y} ({c.tipo})' for c in malos[:8]) + (' y más' if len(malos) > 8 else '')
                    raise forms.ValidationError(
                        f'En ese período la persona ya tiene otras novedades: {detalle}. '
                        'Si el certificado las reemplaza, tildá «Reemplazar las novedades que ya hay en esos días».')
        return datos

    def save(self, commit=True):
        """El motivo del certificado se deduce del tipo de licencia elegido (el usuario no lo carga aparte)."""
        from .ausentismo import motivo_viejo
        cert = super().save(commit=False)
        cert.reason = motivo_viejo(cert.leave_type, cert.motivo)
        if commit:
            cert.save()
        return cert

    def guardar_archivos(self, cert):
        """Agrega los archivos elegidos y quita los tildados. Tiene que correr dentro de la misma transacción que el alta."""
        for doc in self.cleaned_data.get('quitar') or []:
            doc.delete()
        for archivo in self.cleaned_data.get('archivos') or []:
            AbsenceCertificateDocument.objects.create(certificate=cert, file=archivo)


# --- CARGA MASIVA DE RECIBOS ---

class ArchivosSinRevisar(forms.Field):
    """Varios archivos en un campo. No los revisa: cada PDF (y cada entrada de un ZIP) se valida en recibos_carga."""
    widget = MultipleFileInput

    def clean(self, data, initial=None):
        archivos = [f for f in (data if isinstance(data, (list, tuple)) else [data]) if f]
        if not archivos and self.required:
            raise forms.ValidationError('Elegí al menos un PDF o un ZIP.')
        return archivos


class CargaRecibosForm(forms.Form):
    """Primer paso de la carga masiva de recibos: mes, etiqueta de la liquidación y los PDF/ZIP a subir."""
    MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre',
             'noviembre', 'diciembre']
    year = forms.IntegerField(label='Año', min_value=1990, max_value=2100, widget=forms.NumberInput(attrs={'class': 'form-control'}))
    month = forms.TypedChoiceField(label='Mes', coerce=int, choices=[(i, m.capitalize()) for i, m in enumerate(MESES, 1)],
                                   widget=forms.Select(attrs={'class': 'form-select'}))
    label = forms.CharField(label='Etiqueta de la liquidación', required=False, max_length=150,
                            widget=forms.TextInput(attrs={'class': 'form-control'}),
                            help_text='Si la dejás vacía se usa «Sueldo <mes> <año>», o «Aguinaldo 1er/2do semestre <año>» si los '
                                      'archivos dicen «Aguinaldo». Una persona no puede tener dos recibos con la misma etiqueta.')
    replace = forms.BooleanField(required=False, label='Reemplazar los recibos que ya existen con esa etiqueta',
                                 help_text='Desmarcado: los que ya existen se saltean y no se toca nada. Marcado: el archivo viejo se borra.')
    archivos = ArchivosSinRevisar(label='PDF o ZIP', widget=MultipleFileInput(attrs={'accept': '.pdf,.zip,application/pdf,application/zip'}))

    def clean_label(self):
        """Etiqueta sin espacios en los bordes; vacía significa «usar la automática» (ver etiqueta())."""
        return (self.cleaned_data.get('label') or '').strip()

    def periodo(self):
        """Primer día del mes elegido: así se guarda el período de un recibo."""
        return datetime.date(self.cleaned_data['year'], self.cleaned_data['month'], 1)

    def etiqueta(self):
        """Etiqueta escrita por la persona, o «Sueldo <mes> <año>» si la dejó vacía."""
        return self.cleaned_data['label'] or f"Sueldo {self.MESES[self.cleaned_data['month'] - 1]} {self.cleaned_data['year']}"
