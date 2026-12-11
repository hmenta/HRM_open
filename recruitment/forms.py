"""Formularios de Reclutamiento: búsquedas, postulantes, reemplazo de CV y el formulario del portal público.

Todos los que reciben un CV usan `validate_cv` (PDF o DOCX, hasta 5 MB y con el contenido que corresponde a la extensión).
"""
from django import forms
from django.core.files.uploadedfile import UploadedFile

from .models import Application, Candidate, Position

ALLOWED_CV_EXT = (".pdf", ".docx")
MAX_CV_MB = 5


def validate_cv(uploaded):
    """Valida un CV subido (extensión, tamaño y primeros bytes). Lanza ValidationError con un mensaje para el usuario."""
    if not uploaded.name.lower().endswith(ALLOWED_CV_EXT):
        raise forms.ValidationError("El CV debe ser PDF o DOCX.")
    if uploaded.size > MAX_CV_MB * 1024 * 1024:
        raise forms.ValidationError(f"El archivo supera {MAX_CV_MB} MB.")
    # Que el contenido corresponda a la extensión (PDF empieza con %PDF; DOCX es un zip que empieza con PK)
    cabecera = uploaded.read(4)
    uploaded.seek(0)
    esperado = b"%PDF" if uploaded.name.lower().endswith(".pdf") else b"PK"
    if cabecera != esperado:
        raise forms.ValidationError("El archivo no parece un PDF o DOCX válido.")


class BootstrapMixin:
    """Agrega las clases de Bootstrap a todos los campos."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, forms.CheckboxInput):
                widget.attrs["class"] = "form-check-input"
            elif isinstance(widget, forms.Select):
                widget.attrs["class"] = "form-select"
            else:
                widget.attrs["class"] = "form-control"


class PositionForm(BootstrapMixin, forms.ModelForm):
    """Alta y edición de una búsqueda. Las vacantes son opcionales en el formulario: vacío significa 1."""
    vacancies = forms.IntegerField(label="Vacantes", min_value=1, max_value=999, initial=1, required=False,
                                   error_messages={"min_value": "Tiene que haber al menos una vacante."})

    def clean_vacancies(self):
        return self.cleaned_data.get("vacancies") or 1      # vacío = 1 (el valor por defecto)

    class Meta:
        model = Position
        fields = ["title", "client", "description", "requirements", "status",
                  "start_date", "closing_date", "vacancies"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "requirements": forms.Textarea(attrs={"rows": 4}),
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "closing_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }
        # El cierre >= inicio lo valida Position.clean (que el ModelForm ejecuta solo).


class CandidateForm(BootstrapMixin, forms.ModelForm):
    """Alta y edición manual de un postulante (incluye subir el CV, que se valida con `validate_cv`)."""
    class Meta:
        model = Candidate
        fields = [
            "first_name", "last_name", "email", "phone", "location", "linkedin",
            "current_title", "years_experience", "skills", "education", "summary", "cv_file",
        ]
        widgets = {
            "skills": forms.Textarea(attrs={"rows": 2}),
            "education": forms.Textarea(attrs={"rows": 3}),
            "summary": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_email(self):
        # Se normaliza a minúsculas y se controla el duplicado a mano para dar un mensaje claro (el email es único).
        email = self.cleaned_data["email"].strip().lower()
        if Candidate.objects.filter(email=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ya existe un postulante con ese email.")
        return email

    def clean_cv_file(self):
        f = self.cleaned_data.get("cv_file")
        if isinstance(f, UploadedFile):
            validate_cv(f)
        return f


class CvUploadForm(forms.Form):
    """Reemplazo del CV desde la ficha: mismas reglas que la subida normal."""
    cv_file = forms.FileField(label="Nuevo CV (PDF o DOCX, máx. 5 MB)")

    def clean_cv_file(self):
        f = self.cleaned_data["cv_file"]
        validate_cv(f)
        return f


HONEYPOT = "sitio_web_extra"     # campo trampa del portal: lo ven los bots, no las personas


class PortalApplyForm(BootstrapMixin, forms.Form):
    """Formulario público del portal de postulación (sin sesión). Exige CV y consentimiento; la búsqueda es opcional."""
    first_name = forms.CharField(label="Nombre", max_length=100)
    last_name = forms.CharField(label="Apellido", max_length=100)
    email = forms.EmailField(label="Email")
    phone = forms.CharField(label="Teléfono", max_length=40, required=False)
    position = forms.ModelChoiceField(
        label="Búsqueda (opcional)",
        queryset=Position.objects.none(),     # se arma en __init__ (la vigencia depende de la fecha de hoy)
        required=False,
        empty_label="Banco general de talentos",
    )
    cv_file = forms.FileField(label="Tu CV (PDF o DOCX, máx. 5 MB)")
    consent = forms.BooleanField(
        label="Acepto que mis datos sean tratados con fines de selección de personal.",
        required=True,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["position"].queryset = Position.vigentes()

    def clean_cv_file(self):
        f = self.cleaned_data["cv_file"]
        validate_cv(f)
        return f
