"""Acciones operativas atómicas e idempotentes del Operador sobre su folio actual.

Reglas de negocio:
- `cerrar_por_ausencia_operador`: solo en estado `LLAMADO` (con `inicio_atencion` nulo),
  transiciona el folio a `AUSENTE` y libera al operador.
- `agregar_nota_atencion`: solo en estado `EN_ATENCION`, registra un evento
  `NOTA_ATENCION` sin modificar el estado ni la responsabilidad del folio.
- `trasladar_folio_operador`: solo en estado `EN_ATENCION`, devuelve el folio a
  `EN_ESPERA` en la nueva oficina/trámite activos, conserva `llegada_original`,
  limpia `operador_responsable` e `inicio_atencion` (respaldando el inicio previo en
  el JSON del evento `TRASLADO`) para cumplir estrictamente `folios_folio_estado_responsable`.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, router, transaction
from django.utils import timezone

from oficinas.models import Oficina
from tramites.models import Tramite

from .models import (
    EventoFolio,
    Folio,
    SolicitudOperador,
    validar_motivo,
    validar_nota_atencion,
)
from .services_disponibilidad import _identidad_actor, _operador_bloqueado
from .solicitudes import buscar_solicitud, clave_solicitud


class EstadoAccionOperador(StrEnum):
    AUSENTE = "AUSENTE"
    NOTA_REGISTRADA = "NOTA_REGISTRADA"
    TRASLADADO = "TRASLADADO"


@dataclass(frozen=True)
class ResultadoAusenciaOperador:
    solicitud_id: UUID
    operacion: str
    resultado: EstadoAccionOperador
    folio_id: UUID
    evento_id: int
    confirmada_en: datetime
    repetida: bool


@dataclass(frozen=True)
class ResultadoNotaAtencion:
    solicitud_id: UUID
    operacion: str
    resultado: EstadoAccionOperador
    folio_id: UUID
    evento_id: int
    confirmada_en: datetime
    repetida: bool


@dataclass(frozen=True)
class ResultadoTrasladoOperador:
    solicitud_id: UUID
    operacion: str
    resultado: EstadoAccionOperador
    folio_id: UUID
    evento_id: int
    oficina_destino_id: int
    tramite_destino_id: int
    confirmada_en: datetime
    repetida: bool


def _validar_folio_id(folio_id) -> UUID:
    try:
        return clave_solicitud(folio_id)
    except ValidationError as error:
        raise ValidationError({"folio_id": "Se requiere un UUID válido."}) from error


def _validar_fecha_coherente(folio, instante, using):
    if (
        (folio.inicio_atencion is not None and instante < folio.inicio_atencion)
        or instante < folio.llegada_original
        or EventoFolio.objects.using(using).filter(folio=folio, fecha__gt=instante).exists()
    ):
        raise ValidationError("La fecha de la operación es anterior a la evidencia del folio.")


def _validar_motivo_campo(motivo, mensaje):
    try:
        validar_motivo(motivo)
    except ValidationError as error:
        raise ValidationError({"motivo": mensaje}) from error


def _validar_nota_campo(nota):
    try:
        validar_nota_atencion(nota)
    except ValidationError as error:
        raise ValidationError({"nota": "La nota de atención es obligatoria."}) from error


def _resultado_ausencia(solicitud, *, repetida) -> ResultadoAusenciaOperador:
    return ResultadoAusenciaOperador(
        solicitud_id=solicitud.solicitud_id,
        operacion=solicitud.operacion,
        resultado=EstadoAccionOperador(solicitud.resultado),
        folio_id=solicitud.folio_resultado_id,
        evento_id=solicitud.evento_folio_resultado_id,
        confirmada_en=solicitud.confirmada_en,
        repetida=repetida,
    )


def _resultado_nota(solicitud, *, repetida) -> ResultadoNotaAtencion:
    return ResultadoNotaAtencion(
        solicitud_id=solicitud.solicitud_id,
        operacion=solicitud.operacion,
        resultado=EstadoAccionOperador(solicitud.resultado),
        folio_id=solicitud.folio_resultado_id,
        evento_id=solicitud.evento_folio_resultado_id,
        confirmada_en=solicitud.confirmada_en,
        repetida=repetida,
    )


def _resultado_traslado(
    solicitud, *, oficina_destino_id, tramite_destino_id, repetida
) -> ResultadoTrasladoOperador:
    return ResultadoTrasladoOperador(
        solicitud_id=solicitud.solicitud_id,
        operacion=solicitud.operacion,
        resultado=EstadoAccionOperador(solicitud.resultado),
        folio_id=solicitud.folio_resultado_id,
        evento_id=solicitud.evento_folio_resultado_id,
        oficina_destino_id=oficina_destino_id,
        tramite_destino_id=tramite_destino_id,
        confirmada_en=solicitud.confirmada_en,
        repetida=repetida,
    )


def _validar_propiedad_llamado(folio, operador):
    if folio.operador_responsable_id != operador.pk:
        raise PermissionDenied("Solo puede cerrar por ausencia su folio actual propio.")
    if folio.estado != Folio.Estado.LLAMADO or folio.inicio_atencion is not None:
        raise ValidationError("Solo se puede cerrar por ausencia un folio en estado Llamado.")


def _validar_propiedad_en_atencion(folio, operador, *, accion):
    if folio.operador_responsable_id != operador.pk:
        raise PermissionDenied(f"Solo puede {accion} su folio actual propio.")
    if folio.estado != Folio.Estado.EN_ATENCION or folio.inicio_atencion is None:
        raise ValidationError(f"Solo se puede {accion} un folio que esté En atención.")


def cerrar_por_ausencia_operador(
    *, actor, folio_id, solicitud_id, motivo
) -> ResultadoAusenciaOperador:
    """Cierra por ausencia un folio en estado LLAMADO liberando al operador."""
    using = router.db_for_write(Folio)
    with transaction.atomic(using=using):
        _identidad_actor(actor, using)
        operador = _operador_bloqueado(actor, using)
        clave = clave_solicitud(solicitud_id)
        objetivo = _validar_folio_id(folio_id)
        _validar_motivo_campo(motivo, "El motivo de cierre por ausencia es obligatorio.")

        repetida = buscar_solicitud(
            operador=operador,
            clave=clave,
            operacion=SolicitudOperador.Operacion.CERRAR_AUSENCIA,
            motivo=motivo,
            pausa_id=None,
            folio_id=objetivo,
            using=using,
        )
        if repetida is not None:
            return _resultado_ausencia(repetida, repetida=True)

        contexto = Folio.objects.using(using).filter(pk=objetivo).first()
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})
        _validar_propiedad_llamado(contexto, operador)

        Oficina.objects.using(using).select_for_update().get(pk=contexto.oficina_id)
        folio = (
            Folio.objects.using(using)
            .select_for_update(of=("self",))
            .filter(pk=objetivo)
            .first()
        )
        if folio is None or folio.oficina_id != contexto.oficina_id:
            raise ValidationError("El folio cambió fuera del protocolo del operador.")
        _validar_propiedad_llamado(folio, operador)

        instante = timezone.now()
        _validar_fecha_coherente(folio, instante, using)

        folio.estado = Folio.Estado.AUSENTE
        folio.operador_responsable = None
        models.Model.save(
            folio,
            using=using,
            force_update=True,
            update_fields=["estado", "operador_responsable"],
        )
        evento = EventoFolio(
            folio=folio,
            actor=operador,
            fecha=instante,
            operacion=EventoFolio.Operacion.CIERRE_AUSENCIA,
            estado_anterior=Folio.Estado.LLAMADO,
            estado_nuevo=Folio.Estado.AUSENTE,
            operador_responsable=operador,
            asignacion_autorizante=None,
            oficina_contexto_id=folio.oficina_id,
            datos_iniciales={"motivo": motivo, "origen": "OPERADOR"},
        )
        models.Model.save(evento, using=using, force_insert=True)

        solicitud = SolicitudOperador(
            operador=operador,
            solicitud_id=clave,
            operacion=SolicitudOperador.Operacion.CERRAR_AUSENCIA,
            folio_objetivo=folio,
            folio_resultado=folio,
            evento_folio_resultado=evento,
            motivo_solicitado=motivo,
            pausa_objetivo=None,
            pausa_resultado=None,
            evento_resultado=None,
            resultado=SolicitudOperador.Resultado.AUSENTE,
            confirmada_en=instante,
        )
        models.Model.save(solicitud, using=using, force_insert=True)
        return _resultado_ausencia(solicitud, repetida=False)


def agregar_nota_atencion(
    *, actor, folio_id, solicitud_id, nota
) -> ResultadoNotaAtencion:
    """Registra una nota intermedia durante EN_ATENCION sin liberar al operador."""
    using = router.db_for_write(Folio)
    with transaction.atomic(using=using):
        _identidad_actor(actor, using)
        operador = _operador_bloqueado(actor, using)
        clave = clave_solicitud(solicitud_id)
        objetivo = _validar_folio_id(folio_id)
        _validar_nota_campo(nota)

        repetida = buscar_solicitud(
            operador=operador,
            clave=clave,
            operacion=SolicitudOperador.Operacion.NOTA_ATENCION,
            motivo=nota,
            pausa_id=None,
            folio_id=objetivo,
            using=using,
        )
        if repetida is not None:
            return _resultado_nota(repetida, repetida=True)

        contexto = Folio.objects.using(using).filter(pk=objetivo).first()
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})
        _validar_propiedad_en_atencion(contexto, operador, accion="registrar notas en")

        Oficina.objects.using(using).select_for_update().get(pk=contexto.oficina_id)
        folio = (
            Folio.objects.using(using)
            .select_for_update(of=("self",))
            .filter(pk=objetivo)
            .first()
        )
        if folio is None or folio.oficina_id != contexto.oficina_id:
            raise ValidationError("El folio cambió fuera del protocolo del operador.")
        _validar_propiedad_en_atencion(folio, operador, accion="registrar notas en")

        instante = timezone.now()
        _validar_fecha_coherente(folio, instante, using)

        evento = EventoFolio(
            folio=folio,
            actor=operador,
            fecha=instante,
            operacion=EventoFolio.Operacion.NOTA_ATENCION,
            estado_anterior=Folio.Estado.EN_ATENCION,
            estado_nuevo=Folio.Estado.EN_ATENCION,
            operador_responsable=operador,
            asignacion_autorizante=None,
            oficina_contexto_id=folio.oficina_id,
            datos_iniciales={"nota": nota},
        )
        models.Model.save(evento, using=using, force_insert=True)

        solicitud = SolicitudOperador(
            operador=operador,
            solicitud_id=clave,
            operacion=SolicitudOperador.Operacion.NOTA_ATENCION,
            folio_objetivo=folio,
            folio_resultado=folio,
            evento_folio_resultado=evento,
            motivo_solicitado=nota,
            pausa_objetivo=None,
            pausa_resultado=None,
            evento_resultado=None,
            resultado=SolicitudOperador.Resultado.NOTA_REGISTRADA,
            confirmada_en=instante,
        )
        models.Model.save(solicitud, using=using, force_insert=True)
        return _resultado_nota(solicitud, repetida=False)


def trasladar_folio_operador(
    *, actor, folio_id, solicitud_id, nueva_oficina_id, nuevo_tramite_id, motivo
) -> ResultadoTrasladoOperador:
    """Traslada un folio desde EN_ATENCION hacia EN_ESPERA en otra oficina/trámite."""
    using = router.db_for_write(Folio)
    with transaction.atomic(using=using):
        _identidad_actor(actor, using)
        operador = _operador_bloqueado(actor, using)
        clave = clave_solicitud(solicitud_id)
        objetivo = _validar_folio_id(folio_id)
        _validar_motivo_campo(motivo, "El motivo del traslado es obligatorio.")

        try:
            destino_oficina_id = int(nueva_oficina_id)
        except (TypeError, ValueError) as error:
            raise ValidationError({"oficina": "Selecciona una oficina destino válida."}) from error
        try:
            destino_tramite_id = int(nuevo_tramite_id)
        except (TypeError, ValueError) as error:
            raise ValidationError({"tramite": "Selecciona un trámite destino válido."}) from error

        repetida = buscar_solicitud(
            operador=operador,
            clave=clave,
            operacion=SolicitudOperador.Operacion.TRASLADAR,
            motivo=motivo,
            pausa_id=None,
            folio_id=objetivo,
            using=using,
        )
        if repetida is not None:
            evento_previo = EventoFolio.objects.using(using).get(
                pk=repetida.evento_folio_resultado_id
            )
            datos_previos = evento_previo.datos_iniciales or {}
            if (
                datos_previos.get("oficina_destino_id") != destino_oficina_id
                or datos_previos.get("tramite_destino_id") != destino_tramite_id
            ):
                raise ValidationError(
                    {"solicitud_id": "Esta clave ya confirmó un destino de traslado diferente."}
                )
            return _resultado_traslado(
                repetida,
                oficina_destino_id=destino_oficina_id,
                tramite_destino_id=destino_tramite_id,
                repetida=True,
            )

        contexto = Folio.objects.using(using).filter(pk=objetivo).first()
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})
        _validar_propiedad_en_atencion(contexto, operador, accion="trasladar")

        # Bloqueo determinista compartido: Usuario -> Oficina (PK asc) -> Tramite (PK asc) -> Folio.
        oficinas_a_bloquear = sorted({contexto.oficina_id, destino_oficina_id})
        oficinas_map = {
            of.pk: of
            for of in Oficina.objects.using(using)
            .select_for_update()
            .filter(pk__in=oficinas_a_bloquear)
            .order_by("pk")
        }
        nueva_oficina = oficinas_map.get(destino_oficina_id)
        if nueva_oficina is None or not nueva_oficina.activo:
            raise ValidationError({"oficina": "Se requiere una oficina destino existente y activa."})

        tramites_a_bloquear = sorted({contexto.tramite_id, destino_tramite_id})
        tramites_map = {
            tr.pk: tr
            for tr in Tramite.objects.using(using)
            .select_for_update()
            .filter(pk__in=tramites_a_bloquear)
            .order_by("pk")
        }
        nuevo_tramite = tramites_map.get(destino_tramite_id)
        if (
            nuevo_tramite is None
            or not nuevo_tramite.activo
            or nuevo_tramite.oficina_id != nueva_oficina.pk
        ):
            raise ValidationError(
                {"tramite": "Se requiere un trámite activo perteneciente a la oficina destino."}
            )

        folio = (
            Folio.objects.using(using)
            .select_for_update(of=("self",))
            .filter(pk=objetivo)
            .first()
        )
        if (
            folio is None
            or folio.oficina_id != contexto.oficina_id
            or folio.tramite_id != contexto.tramite_id
        ):
            raise ValidationError("El folio cambió fuera del protocolo del operador.")
        _validar_propiedad_en_atencion(folio, operador, accion="trasladar")

        if folio.oficina_id == nueva_oficina.pk and folio.tramite_id == nuevo_tramite.pk:
            raise ValidationError("Selecciona una oficina o trámite distinto al actual.")

        oficina_origen = oficinas_map[folio.oficina_id]
        tramite_origen = tramites_map[folio.tramite_id]

        instante = timezone.now()
        _validar_fecha_coherente(folio, instante, using)

        inicio_previo_iso = folio.inicio_atencion.isoformat()

        # Conserva intacta llegada_original para mantener prioridad en la cola destino.
        # Limpia inicio_atencion para cumplir folios_folio_estado_responsable en EN_ESPERA.
        folio.estado = Folio.Estado.EN_ESPERA
        folio.operador_responsable = None
        folio.inicio_atencion = None
        folio.oficina = nueva_oficina
        folio.tramite = nuevo_tramite
        models.Model.save(
            folio,
            using=using,
            force_update=True,
            update_fields=["estado", "operador_responsable", "inicio_atencion", "oficina", "tramite"],
        )

        evento = EventoFolio(
            folio=folio,
            actor=operador,
            fecha=instante,
            operacion=EventoFolio.Operacion.TRASLADO,
            estado_anterior=Folio.Estado.EN_ATENCION,
            estado_nuevo=Folio.Estado.EN_ESPERA,
            operador_responsable=operador,
            asignacion_autorizante=None,
            oficina_contexto=nueva_oficina,
            datos_iniciales={
                "oficina_origen_id": oficina_origen.pk,
                "oficina_origen_nombre": oficina_origen.nombre,
                "tramite_origen_id": tramite_origen.pk,
                "tramite_origen_nombre": tramite_origen.nombre,
                "oficina_destino_id": nueva_oficina.pk,
                "oficina_destino_nombre": nueva_oficina.nombre,
                "tramite_destino_id": nuevo_tramite.pk,
                "tramite_destino_nombre": nuevo_tramite.nombre,
                "motivo": motivo,
                "inicio_atencion_previo": inicio_previo_iso,
                "origen": "OPERADOR",
            },
        )
        models.Model.save(evento, using=using, force_insert=True)

        solicitud = SolicitudOperador(
            operador=operador,
            solicitud_id=clave,
            operacion=SolicitudOperador.Operacion.TRASLADAR,
            folio_objetivo=folio,
            folio_resultado=folio,
            evento_folio_resultado=evento,
            motivo_solicitado=motivo,
            pausa_objetivo=None,
            pausa_resultado=None,
            evento_resultado=None,
            resultado=SolicitudOperador.Resultado.TRASLADADO,
            confirmada_en=instante,
        )
        models.Model.save(solicitud, using=using, force_insert=True)
        return _resultado_traslado(
            solicitud,
            oficina_destino_id=nueva_oficina.pk,
            tramite_destino_id=nuevo_tramite.pk,
            repetida=False,
        )
