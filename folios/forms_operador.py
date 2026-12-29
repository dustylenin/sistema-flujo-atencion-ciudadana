"""Intenciones firmadas de interfaz; los servicios conservan la autorización."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from django import forms
from django.core import signing

from oficinas.models import Oficina
from tramites.models import Tramite

from .forms import OpcionCatalogo, oficinas_disponibles, tramites_disponibles
from .models import (
    Folio,
    SolicitudOperador,
    validar_motivo,
    validar_nota_atencion,
    validar_notas_resolucion,
)


DESTINOS_OPERADOR = frozenset({"usuarios:operacion", "usuarios:operador_actual"})
_SALT = "folios.operador.formulario.v1"
_CAMPOS = {"actor_id", "operacion", "solicitud_id", "destino", "pausa_id"}
_OPERACIONES_CON_FOLIO = frozenset({
    SolicitudOperador.Operacion.INICIAR,
    SolicitudOperador.Operacion.FINALIZAR,
    SolicitudOperador.Operacion.CERRAR_AUSENCIA,
    SolicitudOperador.Operacion.NOTA_ATENCION,
    SolicitudOperador.Operacion.TRASLADAR,
})


@dataclass(frozen=True)
class IntencionOperador:
    solicitud_id: UUID
    destino: str
    pausa_id: int | None
    folio_id: UUID | None = None


class FormularioOperacion(forms.Form):
    token = forms.CharField(
        widget=forms.HiddenInput, strip=False, max_length=2048,
        error_messages={"required": "El formulario no tiene una intención válida. Vuelve a la pantalla de Operador."},
    )
    operacion = None

    def __init__(self, *args, actor, destino="usuarios:operacion", pausa_id=None, folio_id=None, **kwargs):
        kwargs.setdefault("auto_id", f"id_{self.operacion.lower()}_%s")
        super().__init__(*args, **kwargs)
        self.actor = actor
        self.intencion = None
        if not self.is_bound:
            if destino not in DESTINOS_OPERADOR:
                raise ValueError("Destino de Operador no permitido.")
            if self.operacion == SolicitudOperador.Operacion.REANUDAR:
                if type(pausa_id) is not int or pausa_id <= 0:
                    raise ValueError("Reanudar requiere una pausa concreta.")
            elif pausa_id is not None:
                raise ValueError("Solo reanudar recibe una pausa objetivo.")
            datos = {
                "actor_id": actor.pk, "operacion": self.operacion,
                "solicitud_id": str(uuid4()), "destino": destino, "pausa_id": pausa_id,
            }
            con_folio = self.operacion in _OPERACIONES_CON_FOLIO
            if con_folio:
                if not isinstance(folio_id, (UUID, str)):
                    raise ValueError(f"{self.operacion.capitalize()} requiere un folio concreto.")
                datos["folio_id"] = str(UUID(folio_id) if isinstance(folio_id, str) else folio_id)
            elif folio_id is not None:
                raise ValueError("Solo las operaciones sobre folio reciben un folio objetivo.")
            self.initial["token"] = signing.dumps(datos, salt=_SALT)

    def clean_token(self):
        token = self.cleaned_data["token"]
        try:
            datos = signing.loads(token, salt=_SALT)
            con_folio = self.operacion in _OPERACIONES_CON_FOLIO
            campos = _CAMPOS | {"folio_id"} if con_folio else _CAMPOS
            if not isinstance(datos, dict) or set(datos) != campos:
                raise ValueError
            if (
                type(datos["actor_id"]) is not int or datos["actor_id"] != self.actor.pk
                or datos["operacion"] != self.operacion
                or not isinstance(datos["destino"], str) or datos["destino"] not in DESTINOS_OPERADOR
                or not isinstance(datos["solicitud_id"], str)
            ):
                raise ValueError
            if self.operacion == SolicitudOperador.Operacion.REANUDAR:
                if type(datos["pausa_id"]) is not int or datos["pausa_id"] <= 0:
                    raise ValueError
            elif datos["pausa_id"] is not None:
                raise ValueError
            folio_id = None
            if con_folio:
                if not isinstance(datos["folio_id"], str):
                    raise ValueError
                folio_id = UUID(datos["folio_id"])
            self.intencion = IntencionOperador(
                UUID(datos["solicitud_id"]), datos["destino"], datos["pausa_id"], folio_id,
            )
        except (signing.BadSignature, TypeError, ValueError) as error:
            raise forms.ValidationError(
                "El formulario no es válido para esta cuenta o acción. Vuelve a la pantalla de Operador.",
            ) from error
        return token

    def marcar_errores(self):
        for nombre in self.errors:
            if nombre in self.fields and not self.fields[nombre].widget.is_hidden:
                self.fields[nombre].widget.attrs.update({
                    "aria-invalid": "true", "aria-describedby": f"ayuda-{nombre} error-{nombre}",
                })


class FormularioLlamar(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.LLAMAR


class FormularioIniciar(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.INICIAR


class FormularioPausa(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.PAUSAR
    ayuda_motivo = "Obligatorio. Se conservará el motivo que escribas. La pausa mantiene el folio a tu cargo, si lo tienes."
    motivo = forms.CharField(
        label="Motivo de la pausa", strip=False, validators=[validar_motivo],
        widget=forms.Textarea(attrs={
            "class": "campo", "rows": 3, "aria-describedby": "ayuda-motivo",
        }),
        error_messages={"required": "Escribe el motivo de la pausa."},
    )


class FormularioReanudar(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.REANUDAR


class FormularioFinalizar(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.FINALIZAR
    resultado = forms.ChoiceField(
        label="Resultado de la atención",
        choices=[
            (Folio.Estado.FINALIZADO, "Finalizado"),
            (Folio.Estado.DENEGADO, "Denegado"),
        ],
        widget=forms.Select(attrs={
            "class": "campo", "aria-describedby": "ayuda-resultado",
        }),
        error_messages={"required": "Selecciona el resultado de la atención."},
    )
    notas_resolucion = forms.CharField(
        label="Notas de resolución", strip=False, validators=[validar_notas_resolucion],
        widget=forms.Textarea(attrs={
            "class": "campo", "rows": 3, "aria-describedby": "ayuda-notas-resolucion",
        }),
        error_messages={"required": "Escribe las notas de resolución."},
    )


class FormularioCerrarAusenciaOperador(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.CERRAR_AUSENCIA
    ayuda_motivo = "Obligatorio. Esta acción cerrará el folio como Ausente y te dejará libre para atender otro turno."
    motivo = forms.CharField(
        label="Motivo de cierre por ausencia", strip=False, validators=[validar_motivo],
        widget=forms.Textarea(attrs={
            "class": "campo", "rows": 3, "aria-describedby": "ayuda-motivo",
            "placeholder": "Indica por qué se cierra el folio por ausencia",
        }),
        error_messages={"required": "Escribe el motivo de cierre por ausencia."},
    )


class FormularioNotaAtencion(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.NOTA_ATENCION
    nota = forms.CharField(
        label="Nota de atención", strip=False, validators=[validar_nota_atencion],
        widget=forms.Textarea(attrs={
            "class": "campo", "rows": 3, "aria-describedby": "ayuda-nota",
            "placeholder": "Registra observaciones relevantes durante la atención",
        }),
        error_messages={"required": "Escribe la nota de atención."},
    )


class FormularioTrasladarOperador(FormularioOperacion):
    operacion = SolicitudOperador.Operacion.TRASLADAR
    ayuda_motivo = "Obligatorio. Explica la incidencia por la cual se traslada el folio a otra oficina o trámite."
    oficina = OpcionCatalogo(
        label="Nueva oficina",
        queryset=Oficina.objects.none(),
        empty_label="Selecciona una oficina",
        widget=forms.Select(attrs={
            "class": "campo", "aria-describedby": "ayuda-oficina",
        }),
        error_messages={
            "required": "Selecciona una oficina destino.",
            "invalid_choice": "Selecciona una oficina activa con trámites disponibles.",
        },
    )
    tramite = OpcionCatalogo(
        label="Nuevo trámite",
        queryset=Tramite.objects.none(),
        empty_label="Selecciona un trámite",
        widget=forms.Select(attrs={
            "class": "campo", "aria-describedby": "ayuda-tramite",
        }),
        error_messages={
            "required": "Selecciona un trámite destino.",
            "invalid_choice": "Selecciona un trámite activo perteneciente a la oficina elegida.",
        },
    )
    motivo = forms.CharField(
        label="Motivo del traslado", strip=False, validators=[validar_motivo],
        widget=forms.Textarea(attrs={
            "class": "campo", "rows": 3, "aria-describedby": "ayuda-motivo",
            "placeholder": "Explica brevemente el motivo del traslado",
        }),
        error_messages={"required": "Escribe el motivo del traslado."},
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
