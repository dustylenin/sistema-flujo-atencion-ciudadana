from django import forms
from django.core.exceptions import ValidationError
from django.db.models.functions import Lower, Trim

from usuarios.models import Usuario

from .models import Oficina


class FormularioOficina(forms.Form):
    nombre = forms.CharField(
        max_length=150,
        required=True,
        error_messages={"required": "El nombre debe tener contenido."},
        widget=forms.TextInput(
            attrs={
                "class": "campo",
                "placeholder": "Ej. Licencias y Tránsito",
                "id": "id_nombre",
            }
        ),
        label="Nombre",
    )
    descripcion = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "campo",
                "rows": 3,
                "placeholder": "Descripción opcional de la oficina",
                "id": "id_descripcion",
            }
        ),
        label="Descripción",
    )
    activo = forms.CharField(
        required=False,
        initial="true",
        widget=forms.Select(
            choices=[("true", "Activa"), ("false", "Inactiva")],
            attrs={"class": "campo", "id": "id_activo"},
        ),
        label="Estado",
    )

    def __init__(self, *args, oficina_id=None, **kwargs):
        self.oficina_id = oficina_id
        super().__init__(*args, **kwargs)

    def clean_nombre(self):
        nombre = self.cleaned_data.get("nombre", "").strip()
        if not nombre:
            raise ValidationError("El nombre debe tener contenido.")
        qs = Oficina.objects.annotate(n_lower=Lower(Trim("nombre"))).filter(
            n_lower=nombre.lower()
        )
        if self.oficina_id is not None:
            qs = qs.exclude(pk=self.oficina_id)
        if qs.exists():
            raise ValidationError("Ya existe una oficina con este nombre.")
        return nombre

    def clean_activo(self):
        val = self.cleaned_data.get("activo")
        if val is None or val == "":
            return True
        if isinstance(val, bool):
            return val
        s = str(val).strip().lower()
        if s in ("false", "0", "off", "no", "inactiva"):
            return False
        return True


class FormularioEditarOficina(FormularioOficina):
    activo = forms.CharField(
        required=False,
        widget=forms.Select(
            choices=[("true", "Activa"), ("false", "Inactiva")],
            attrs={"class": "campo", "id": "id_editar_activo"},
        ),
        label="Estado",
    )

    def clean_activo(self):
        val = self.cleaned_data.get("activo")
        if val is None or val == "":
            return None
        if isinstance(val, bool):
            return val
        s = str(val).strip().lower()
        if s in ("false", "0", "off", "no", "inactiva"):
            return False
        return True


class FormularioAsignacionOperador(forms.Form):
    operador_id = forms.IntegerField(
        required=True,
        error_messages={
            "required": "Selecciona un operador activo.",
            "invalid": "El operador seleccionado no es válido.",
        },
        label="Operador",
    )
    oficinas = forms.ModelMultipleChoiceField(
        queryset=Oficina.objects.filter(activo=True),
        required=False,
        error_messages={
            "invalid_choice": "Una o más oficinas seleccionadas no están activas o no existen.",
            "invalid_pk_value": "La selección de oficinas contiene identificadores inválidos.",
        },
        label="Oficinas disponibles",
    )

    def __init__(self, *args, **kwargs):
        if args and hasattr(args[0], "copy"):
            data = args[0].copy()
            if "oficina_ids" in data and "oficinas" not in data:
                if hasattr(data, "getlist") and hasattr(data, "setlist"):
                    data.setlist("oficinas", data.getlist("oficina_ids"))
                else:
                    data["oficinas"] = data["oficina_ids"]
            args = (data,) + args[1:]
        super().__init__(*args, **kwargs)
        self.fields["oficinas"].queryset = Oficina.objects.filter(activo=True).order_by("nombre")

    def clean_operador_id(self):
        operador_id = self.cleaned_data["operador_id"]
        operador = Usuario.objects.filter(pk=operador_id).first()
        if operador is None:
            raise ValidationError("El operador seleccionado no existe.")
        if operador.rol != Usuario.Rol.OPERADOR:
            raise ValidationError("La cuenta seleccionada no corresponde a un operador.")
        if not operador.is_active:
            raise ValidationError("El operador seleccionado está desactivado.")
        return operador
