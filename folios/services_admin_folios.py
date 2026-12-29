"""Servicios transaccionales de intervención administrativa sobre folios.

Operaciones autorizadas exclusivamente para cuentas ADMINISTRADOR activas:
- `reasignar_folio_admin`: sobre folios en `LLAMADO` o `EN_ATENCION`, permite devolver
  el folio a `EN_ESPERA` (`destino="cola"`) o transferir la responsabilidad a otro
  operador activo con asignación activa en la oficina y sin folio actual (`destino="operador"`).
- `restaurar_folio_admin`: sobre folios cerrados (`FINALIZADO`, `DENEGADO`, `AUSENTE`),
  devuelve el folio a `EN_ESPERA` siempre que su oficina y trámite sigan activos,
  conservando `llegada_original` y respaldando el contexto previo en `EventoFolio`.
"""

from dataclasses import dataclass
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, router, transaction
from django.utils import timezone

from oficinas.models import AsignacionOperadorOficina, Oficina
from tramites.models import Tramite

from .models import EventoFolio, Folio, validar_motivo
from .presentacion import ESTADOS_CERRADOS
from .solicitudes import clave_solicitud

ESTADOS_REASIGNABLES = frozenset({
    Folio.Estado.LLAMADO,
    Folio.Estado.EN_ATENCION,
})
DESTINOS_REASIGNACION = frozenset({"cola", "operador"})


@dataclass(frozen=True)
class ResultadoReasignacionAdmin:
    folio_id: UUID
    evento_id: int
    destino: str
    estado_nuevo: str
    operador_destino_id: int | None


@dataclass(frozen=True)
class ResultadoRestauracionAdmin:
    folio_id: UUID
    evento_id: int
    estado_anterior: str
    estado_nuevo: str


def _validar_identidad_admin(actor, using):
    Usuario = get_user_model()
    if (
        not isinstance(actor, Usuario)
        or not actor.is_authenticated
        or actor.pk is None
        or actor._state.adding
        or actor._state.db != using
    ):
        raise PermissionDenied("Se requiere una cuenta de Administrador autenticada y activa.")


def _validar_folio_id(folio_id) -> UUID:
    try:
        return clave_solicitud(folio_id)
    except ValidationError as error:
        raise ValidationError({"folio_id": "Se requiere un UUID válido."}) from error


def _validar_motivo_obligatorio(motivo, mensaje) -> str:
    try:
        validar_motivo(motivo)
    except ValidationError as error:
        raise ValidationError({"motivo": mensaje}) from error
    return motivo.strip()


def _validar_fecha_coherente(folio, instante, using):
    if (
        (folio.inicio_atencion is not None and instante < folio.inicio_atencion)
        or instante < folio.llegada_original
        or EventoFolio.objects.using(using).filter(folio=folio, fecha__gt=instante).exists()
    ):
        raise ValidationError("La fecha de la operación es anterior a la evidencia del folio.")


def reasignar_folio_admin(
    *, actor, folio_id, destino, operador_destino_id=None, motivo
) -> ResultadoReasignacionAdmin:
    """Reasigna un folio en LLAMADO o EN_ATENCION a cola o a otro operador elegible."""
    Usuario = get_user_model()
    using = router.db_for_write(Folio)
    _validar_identidad_admin(actor, using)
    objetivo = _validar_folio_id(folio_id)
    motivo_limpio = _validar_motivo_obligatorio(
        motivo, "El motivo de la reasignación es obligatorio."
    )

    if destino not in DESTINOS_REASIGNACION:
        raise ValidationError({"destino": "Selecciona un destino válido (cola u operador)."})

    destino_op_id = None
    if destino == "operador":
        try:
            destino_op_id = int(operador_destino_id)
        except (TypeError, ValueError) as error:
            raise ValidationError(
                {"operador_destino": "Selecciona un operador destino válido."}
            ) from error

    with transaction.atomic(using=using):
        # Orden de bloqueo determinista: Usuario (PK asc) -> Oficina -> Asignacion -> Folio.
        usuarios_a_bloquear = (
            sorted({actor.pk, destino_op_id}) if destino_op_id is not None else [actor.pk]
        )
        usuarios_map = {
            u.pk: u
            for u in Usuario.objects.using(using)
            .select_for_update()
            .filter(pk__in=usuarios_a_bloquear)
            .order_by("pk")
        }
        admin = usuarios_map.get(actor.pk)
        if admin is None or not admin.is_active or admin.rol != Usuario.Rol.ADMINISTRADOR:
            raise PermissionDenied(
                "Se requiere una cuenta de Administrador autenticada y activa."
            )

        operador_destino = None
        if destino == "operador":
            operador_destino = usuarios_map.get(destino_op_id)
            if (
                operador_destino is None
                or operador_destino.rol != Usuario.Rol.OPERADOR
                or not operador_destino.is_active
            ):
                raise ValidationError(
                    {
                        "operador_destino": (
                            "El operador destino debe ser una cuenta de Operador activa."
                        )
                    }
                )

        contexto = (
            Folio.objects.using(using)
            .filter(pk=objetivo)
            .values("id", "oficina_id", "operador_responsable_id", "estado")
            .first()
        )
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})

        Oficina.objects.using(using).select_for_update().get(pk=contexto["oficina_id"])

        asignacion_destino = None
        if destino == "operador":
            asignacion_destino = (
                AsignacionOperadorOficina.objects.using(using)
                .select_for_update()
                .filter(
                    operador_id=operador_destino.pk,
                    oficina_id=contexto["oficina_id"],
                )
                .first()
            )
            if asignacion_destino is None or not asignacion_destino.activo:
                raise ValidationError(
                    {
                        "operador_destino": (
                            "El operador destino no tiene asignación activa en la oficina del folio."
                        )
                    }
                )
            if Folio.objects.using(using).filter(
                operador_responsable_id=operador_destino.pk,
                estado__in=[Folio.Estado.LLAMADO, Folio.Estado.EN_ATENCION],
            ).exists():
                raise ValidationError(
                    {
                        "operador_destino": (
                            "El operador destino ya tiene un folio activo a su cargo."
                        )
                    }
                )

        folio = (
            Folio.objects.using(using)
            .select_for_update(of=("self",))
            .filter(pk=objetivo)
            .first()
        )
        if folio is None or folio.oficina_id != contexto["oficina_id"]:
            raise ValidationError("El folio cambió durante la intervención; vuelve a intentarlo.")

        if folio.estado not in ESTADOS_REASIGNABLES:
            raise ValidationError(
                "Solo se pueden reasignar folios en estado Llamado o En atención."
            )

        operador_anterior = (
            Usuario.objects.using(using)
            .filter(pk=folio.operador_responsable_id)
            .values("id", "username", "first_name")
            .first()
            if folio.operador_responsable_id is not None
            else None
        )

        instante = timezone.now()
        _validar_fecha_coherente(folio, instante, using)

        estado_anterior = folio.estado
        inicio_previo_iso = (
            folio.inicio_atencion.isoformat() if folio.inicio_atencion is not None else None
        )

        if destino == "cola":
            folio.estado = Folio.Estado.EN_ESPERA
            folio.operador_responsable = None
            folio.inicio_atencion = None
            models.Model.save(
                folio,
                using=using,
                force_update=True,
                update_fields=["estado", "operador_responsable", "inicio_atencion"],
            )
            evento = EventoFolio(
                folio=folio,
                actor=admin,
                fecha=instante,
                operacion=EventoFolio.Operacion.REASIGNACION_ADMIN,
                estado_anterior=estado_anterior,
                estado_nuevo=Folio.Estado.EN_ESPERA,
                operador_responsable=None,
                asignacion_autorizante=None,
                oficina_contexto_id=folio.oficina_id,
                datos_iniciales={
                    "modo": "cola",
                    "motivo": motivo_limpio,
                    "operador_anterior_id": operador_anterior["id"] if operador_anterior else None,
                    "operador_anterior_username": (
                        operador_anterior["username"] if operador_anterior else None
                    ),
                    "operador_anterior_nombre": (
                        operador_anterior["first_name"] if operador_anterior else None
                    ),
                    "operador_nuevo_id": None,
                    "operador_nuevo_username": None,
                    "operador_nuevo_nombre": None,
                    "inicio_atencion_previo": inicio_previo_iso,
                },
            )
            models.Model.save(evento, using=using, force_insert=True)
            return ResultadoReasignacionAdmin(
                folio_id=folio.pk,
                evento_id=evento.pk,
                destino="cola",
                estado_nuevo=Folio.Estado.EN_ESPERA,
                operador_destino_id=None,
            )

        if operador_destino.pk == folio.operador_responsable_id:
            raise ValidationError(
                {"operador_destino": "Selecciona un operador distinto al responsable actual."}
            )

        folio.operador_responsable = operador_destino
        models.Model.save(
            folio,
            using=using,
            force_update=True,
            update_fields=["operador_responsable"],
        )
        evento = EventoFolio(
            folio=folio,
            actor=admin,
            fecha=instante,
            operacion=EventoFolio.Operacion.REASIGNACION_ADMIN,
            estado_anterior=estado_anterior,
            estado_nuevo=estado_anterior,
            operador_responsable=operador_destino,
            asignacion_autorizante=asignacion_destino,
            oficina_contexto_id=folio.oficina_id,
            datos_iniciales={
                "modo": "operador",
                "motivo": motivo_limpio,
                "operador_anterior_id": operador_anterior["id"] if operador_anterior else None,
                "operador_anterior_username": (
                    operador_anterior["username"] if operador_anterior else None
                ),
                "operador_anterior_nombre": (
                    operador_anterior["first_name"] if operador_anterior else None
                ),
                "operador_nuevo_id": operador_destino.pk,
                "operador_nuevo_username": operador_destino.username,
                "operador_nuevo_nombre": operador_destino.first_name,
                "inicio_atencion_previo": inicio_previo_iso,
            },
        )
        models.Model.save(evento, using=using, force_insert=True)
        return ResultadoReasignacionAdmin(
            folio_id=folio.pk,
            evento_id=evento.pk,
            destino="operador",
            estado_nuevo=estado_anterior,
            operador_destino_id=operador_destino.pk,
        )


def restaurar_folio_admin(*, actor, folio_id, motivo) -> ResultadoRestauracionAdmin:
    """Restaura un folio cerrado (FINALIZADO, DENEGADO o AUSENTE) a EN_ESPERA."""
    Usuario = get_user_model()
    using = router.db_for_write(Folio)
    _validar_identidad_admin(actor, using)
    objetivo = _validar_folio_id(folio_id)
    motivo_limpio = _validar_motivo_obligatorio(
        motivo, "El motivo de la restauración es obligatorio."
    )

    with transaction.atomic(using=using):
        admin = Usuario.objects.using(using).select_for_update().filter(pk=actor.pk).first()
        if admin is None or not admin.is_active or admin.rol != Usuario.Rol.ADMINISTRADOR:
            raise PermissionDenied(
                "Se requiere una cuenta de Administrador autenticada y activa."
            )

        contexto = (
            Folio.objects.using(using)
            .filter(pk=objetivo)
            .values("id", "oficina_id", "tramite_id")
            .first()
        )
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})

        # Orden compartido: Usuario -> Oficina -> Tramite -> Folio.
        oficina = (
            Oficina.objects.using(using)
            .select_for_update()
            .filter(pk=contexto["oficina_id"])
            .first()
        )
        if oficina is None or not oficina.activo:
            raise ValidationError(
                "No se puede restaurar el folio porque su oficina actual está inactiva."
            )

        tramite = (
            Tramite.objects.using(using)
            .select_for_update()
            .filter(pk=contexto["tramite_id"])
            .first()
        )
        if tramite is None or not tramite.activo or tramite.oficina_id != oficina.pk:
            raise ValidationError(
                "No se puede restaurar el folio porque su trámite actual está inactivo."
            )

        folio = (
            Folio.objects.using(using)
            .select_for_update(of=("self",))
            .filter(pk=objetivo)
            .first()
        )
        if (
            folio is None
            or folio.oficina_id != oficina.pk
            or folio.tramite_id != tramite.pk
        ):
            raise ValidationError("El folio cambió durante la intervención; vuelve a intentarlo.")

        if folio.estado not in ESTADOS_CERRADOS:
            raise ValidationError(
                "Solo se pueden restaurar folios cerrados (Finalizado, Denegado o Ausente)."
            )

        instante = timezone.now()
        _validar_fecha_coherente(folio, instante, using)

        estado_anterior = folio.estado
        inicio_previo_iso = (
            folio.inicio_atencion.isoformat() if folio.inicio_atencion is not None else None
        )

        # Conserva llegada_original intacta y cumple folios_folio_estado_responsable en EN_ESPERA.
        folio.estado = Folio.Estado.EN_ESPERA
        folio.operador_responsable = None
        folio.inicio_atencion = None
        models.Model.save(
            folio,
            using=using,
            force_update=True,
            update_fields=["estado", "operador_responsable", "inicio_atencion"],
        )

        evento = EventoFolio(
            folio=folio,
            actor=admin,
            fecha=instante,
            operacion=EventoFolio.Operacion.RESTAURACION_ADMIN,
            estado_anterior=estado_anterior,
            estado_nuevo=Folio.Estado.EN_ESPERA,
            operador_responsable=None,
            asignacion_autorizante=None,
            oficina_contexto=oficina,
            datos_iniciales={
                "estado_anterior": estado_anterior,
                "inicio_atencion_previo": inicio_previo_iso,
                "motivo": motivo_limpio,
            },
        )
        models.Model.save(evento, using=using, force_insert=True)
        return ResultadoRestauracionAdmin(
            folio_id=folio.pk,
            evento_id=evento.pk,
            estado_anterior=estado_anterior,
            estado_nuevo=Folio.Estado.EN_ESPERA,
        )
