"""Formularios para las acciones operativas de Recepción en Detalle de atención."""

from django import forms

from oficinas.models import Oficina
from tramites.models import Tramite

from .forms import OpcionCatalogo, oficinas_disponibles, tramites_disponibles
from .models import validar_motivo, validar_nombre_completo


class FormularioEditarCiudadano(forms.Form):
    nombre_completo = forms.CharField(
        label="Nombre completo",
        strip=False,
        validators=[validar_nombre_completo],
        error_messages={"required": "Escribe el nombre completo del ciudadano."},
        widget=forms.TextInput(
            attrs={
                "class": "campo",
                "id": "id_editar_nombre_completo",
                "autocomplete": "off",
            }
        ),
    )
    correo = forms.EmailField(
        label="Correo electrónico",
        required=False,
        max_length=254,
        widget=forms.EmailInput(
            attrs={
                "class": "campo",
                "id": "id_editar_correo",
                "autocomplete": "off",
            }
        ),
    )
    telefono = forms.CharField(
        label="Teléfono",
        required=False,
        strip=False,
        widget=forms.TextInput(
            attrs={
                "class": "campo",
                "type": "tel",
                "id": "id_editar_telefono",
                "autocomplete": "off",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["correo"].strip = False


class FormularioTrasladarFolio(forms.Form):
    oficina = OpcionCatalogo(
        label="Nueva oficina",
        queryset=Oficina.objects.none(),
        empty_label="Selecciona una oficina",
        error_messages={
            "required": "Selecciona una oficina destino.",
            "invalid_choice": "Selecciona una oficina activa con trámites disponibles.",
        },
        widget=forms.Select(attrs={"class": "campo", "id": "id_trasladar_oficina"}),
    )
    tramite = OpcionCatalogo(
        label="Nuevo trámite",
        queryset=Tramite.objects.none(),
        empty_label="Selecciona un trámite",
        error_messages={
            "required": "Selecciona un trámite destino.",
            "invalid_choice": "Selecciona un trámite activo perteneciente a la oficina elegida.",
        },
        widget=forms.Select(attrs={"class": "campo", "id": "id_trasladar_tramite"}),
    )
    motivo = forms.CharField(
        label="Motivo del traslado",
        strip=False,
        validators=[validar_motivo],
        error_messages={"required": "El motivo del traslado es obligatorio."},
        widget=forms.Textarea(
            attrs={
                "class": "campo",
                "rows": 3,
                "id": "id_trasladar_motivo",
                "placeholder": "Explica brevemente el motivo del traslado",
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        if args and hasattr(args[0], "copy"):
            data = args[0].copy()
            if "nueva_oficina_id" in data and "oficina" not in data:
                data["oficina"] = data["nueva_oficina_id"]
            if "nuevo_tramite_id" in data and "tramite" not in data:
                data["tramite"] = data["nuevo_tramite_id"]
            args = (data,) + args[1:]
        super().__init__(*args, **kwargs)
        self.fields["oficina"].queryset = oficinas_disponibles()
        valor_oficina = self.data.get("oficina") if self.is_bound else self.initial.get("oficina")
        try:
            oficina = self.fields["oficina"].clean(valor_oficina)
        except forms.ValidationError:
            oficina = None
        if oficina is not None:
            self.fields["tramite"].queryset = tramites_disponibles(oficina.pk)


class FormularioCerrarAusencia(forms.Form):
    motivo = forms.CharField(
        label="Motivo de cierre por ausencia",
        strip=False,
        validators=[validar_motivo],
        error_messages={"required": "El motivo de cierre por ausencia es obligatorio."},
        widget=forms.Textarea(
            attrs={
                "class": "campo",
                "rows": 3,
                "id": "id_ausencia_motivo",
                "placeholder": "Indica por qué se cierra el folio por ausencia",
            }
        ),
    )
