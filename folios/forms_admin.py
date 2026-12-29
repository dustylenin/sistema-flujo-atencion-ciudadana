"""Formularios administrativos para reasignar y restaurar folios."""

from django import forms

from usuarios.models import Usuario

from .models import validar_motivo


class FormularioReasignarAdmin(forms.Form):
    destino = forms.ChoiceField(
        label="Destino de la reasignación",
        choices=[
            ("cola", "Devolver a cola en espera"),
            ("operador", "Reasignar a otro operador"),
        ],
        initial="cola",
        widget=forms.Select(attrs={"class": "campo", "id": "id_reasignar_destino"}),
        error_messages={"required": "Selecciona el destino de la reasignación."},
    )
    operador_destino = forms.ModelChoiceField(
        label="Operador destino",
        queryset=Usuario.objects.none(),
        required=False,
        empty_label="Selecciona un operador disponible",
        widget=forms.Select(attrs={"class": "campo", "id": "id_reasignar_operador"}),
        error_messages={"invalid_choice": "El operador seleccionado no es elegible para este folio."},
    )
    motivo = forms.CharField(
        label="Motivo de la reasignación",
        strip=False,
        validators=[validar_motivo],
        widget=forms.Textarea(
            attrs={
                "class": "campo",
                "rows": 3,
                "id": "id_reasignar_motivo",
                "placeholder": "Explica el motivo administrativo de la reasignación",
            }
        ),
        error_messages={"required": "El motivo de la reasignación es obligatorio."},
    )

    def __init__(self, *args, operadores_queryset=None, **kwargs):
        if args and hasattr(args[0], "copy"):
            data = args[0].copy()
            if "operador_destino_id" in data and "operador_destino" not in data:
                data["operador_destino"] = data["operador_destino_id"]
            args = (data,) + args[1:]
        super().__init__(*args, **kwargs)
        if operadores_queryset is not None:
            self.fields["operador_destino"].queryset = operadores_queryset
        self.fields["operador_destino"].label_from_instance = (
            lambda u: f"{u.first_name} ({u.username})" if u.first_name else u.username
        )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("destino") == "operador" and cleaned.get("operador_destino") is None:
            self.add_error(
                "operador_destino",
                "Selecciona un operador activo y disponible para la reasignación.",
            )
        return cleaned


class FormularioRestaurarAdmin(forms.Form):
    motivo = forms.CharField(
        label="Motivo de la restauración",
        strip=False,
        validators=[validar_motivo],
        widget=forms.Textarea(
            attrs={
                "class": "campo",
                "rows": 3,
                "id": "id_restaurar_motivo",
                "placeholder": "Explica por qué se restaura este folio a la cola en espera",
            }
        ),
        error_messages={"required": "El motivo de la restauración es obligatorio."},
    )
