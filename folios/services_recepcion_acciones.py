"""Acciones operativas atómicas de Recepción sobre folios existentes.

Regla de negocio explícita para edición de datos del ciudadano:
- `editar_datos_ciudadano` está permitida únicamente mientras el folio permanezca
  en un estado no terminal (`EN_ESPERA`, `LLAMADO` o `EN_ATENCION`) para corregir
  errores de captura sin alterar estado, prioridad ni responsabilidad.
- `trasladar_folio_en_espera` y `cerrar_por_ausencia` están restringidas
  estrictamente al estado `EN_ESPERA` (sin operador responsable ni inicio).
"""

from dataclasses import dataclass
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, router, transaction
from django.utils import timezone

from oficinas.models import Oficina
from tramites.models import Tramite

from .models import EventoFolio, Folio, validar_motivo
from .solicitudes import clave_solicitud

ESTADOS_NO_TERMINALES = frozenset({
    Folio.Estado.EN_ESPERA,
    Folio.Estado.LLAMADO,
    Folio.Estado.EN_ATENCION,
})


@dataclass(frozen=True)
class ResultadoEdicionCiudadano:
    folio_id: UUID
    evento_id: int


@dataclass(frozen=True)
class ResultadoTrasladoFolio:
    folio_id: UUID
    evento_id: int
    oficina_destino_id: int
    tramite_destino_id: int


@dataclass(frozen=True)
class ResultadoCierreAusencia:
    folio_id: UUID
    evento_id: int
    estado: str


def _validar_identidad_recepcion(actor, using):
    Usuario = get_user_model()
    if (
        not isinstance(actor, Usuario) or not actor.is_authenticated
        or actor.pk is None or actor._state.adding or actor._state.db != using
    ):
        raise PermissionDenied("Se requiere una cuenta de Recepción autenticada y activa.")


def _recepcion_bloqueada(actor, using):
    Usuario = get_user_model()
    recepcion = Usuario.objects.using(using).select_for_update().filter(pk=actor.pk).first()
    if recepcion is None or not recepcion.is_active or recepcion.rol != Usuario.Rol.RECEPCION:
        raise PermissionDenied("Se requiere una cuenta de Recepción autenticada y activa.")
    return recepcion


def _validar_folio_id(folio_id) -> UUID:
    try:
        return clave_solicitud(folio_id)
    except ValidationError as error:
        raise ValidationError({"folio_id": "Se requiere un UUID válido."}) from error


def _validar_motivo_obligatorio(motivo, mensaje):
    if not isinstance(motivo, str):
        raise ValidationError({"motivo": mensaje})
    try:
        validar_motivo(motivo)
    except ValidationError as error:
        raise ValidationError({"motivo": mensaje}) from error
    return motivo.strip()


def _validar_fecha_coherente(folio, instante, using):
    if (
        instante < folio.llegada_original
        or EventoFolio.objects.using(using).filter(folio=folio, fecha__gt=instante).exists()
    ):
        raise ValidationError("La fecha de la operación es anterior a la evidencia del folio.")


def editar_datos_ciudadano(
    *, actor, folio_id, nombre_completo, correo="", telefono="",
) -> ResultadoEdicionCiudadano:
    """Edita datos de contacto del ciudadano en folios no terminales con auditoría."""
    using = router.db_for_write(Folio)
    _validar_identidad_recepcion(actor, using)
    objetivo = _validar_folio_id(folio_id)

    datos = {}
    for nombre, valor in (
        ("nombre_completo", nombre_completo),
        ("correo", correo),
        ("telefono", telefono),
    ):
        if not isinstance(valor, str):
            raise ValidationError({nombre: "Se requiere texto; los opcionales pueden ser vacíos."})
        try:
            datos[nombre] = Folio._meta.get_field(nombre).clean(valor, None)
        except ValidationError as error:
            raise ValidationError({nombre: error.messages}) from error

    with transaction.atomic(using=using):
        recepcion = _recepcion_bloqueada(actor, using)
        contexto = Folio.objects.using(using).filter(pk=objetivo).values("id", "oficina_id").first()
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})

        # Orden compartido con el resto de servicios: Usuario -> Oficina -> Folio.
        Oficina.objects.using(using).select_for_update().get(pk=contexto["oficina_id"])
        folio = Folio.objects.using(using).select_for_update(of=("self",)).filter(pk=objetivo).first()
        if folio is None:
            raise ValidationError({"folio_id": "El folio no existe."})
        if folio.oficina_id != contexto["oficina_id"]:
            Oficina.objects.using(using).select_for_update().get(pk=folio.oficina_id)

        if folio.estado not in ESTADOS_NO_TERMINALES:
            raise ValidationError("No se pueden editar los datos del ciudadano en un folio cerrado.")

        anteriores = {
            "nombre_completo": folio.nombre_completo,
            "correo": folio.correo,
            "telefono": folio.telefono,
        }
        nuevos = {
            "nombre_completo": datos["nombre_completo"],
            "correo": datos["correo"],
            "telefono": datos["telefono"],
        }
        if anteriores == nuevos:
            raise ValidationError("No se detectaron cambios en los datos del ciudadano.")

        instante = timezone.now()
        _validar_fecha_coherente(folio, instante, using)

        folio.nombre_completo = nuevos["nombre_completo"]
        folio.correo = nuevos["correo"]
        folio.telefono = nuevos["telefono"]
        models.Model.save(
            folio,
            using=using,
            force_update=True,
            update_fields=["nombre_completo", "correo", "telefono"],
        )
        evento = EventoFolio(
            folio=folio,
            actor=recepcion,
            fecha=instante,
            operacion=EventoFolio.Operacion.EDICION_CIUDADANO,
            estado_anterior=folio.estado,
            estado_nuevo=folio.estado,
            operador_responsable=None,
            asignacion_autorizante=None,
            oficina_contexto_id=folio.oficina_id,
            datos_iniciales={"anteriores": anteriores, "nuevos": nuevos},
        )
        models.Model.save(evento, using=using, force_insert=True)
        return ResultadoEdicionCiudadano(folio_id=folio.pk, evento_id=evento.pk)


def trasladar_folio_en_espera(
    *, actor, folio_id, nueva_oficina_id, nuevo_tramite_id, motivo,
) -> ResultadoTrasladoFolio:
    """Traslada un folio EN_ESPERA a otra oficina/trámite conservando llegada_original."""
    using = router.db_for_write(Folio)
    _validar_identidad_recepcion(actor, using)
    objetivo = _validar_folio_id(folio_id)
    motivo_limpio = _validar_motivo_obligatorio(motivo, "El motivo del traslado es obligatorio.")

    try:
        destino_oficina_id = int(nueva_oficina_id)
    except (TypeError, ValueError) as error:
        raise ValidationError({"oficina": "Selecciona una oficina destino válida."}) from error
    try:
        destino_tramite_id = int(nuevo_tramite_id)
    except (TypeError, ValueError) as error:
        raise ValidationError({"tramite": "Selecciona un trámite destino válido."}) from error

    with transaction.atomic(using=using):
        recepcion = _recepcion_bloqueada(actor, using)
        contexto = (
            Folio.objects.using(using)
            .filter(pk=objetivo)
            .values("id", "oficina_id", "tramite_id")
            .first()
        )
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})

        # Bloqueo determinista de oficinas por PK ascendente (Usuario -> Oficina -> Tramite -> Folio).
        oficinas_a_bloquear = sorted({contexto["oficina_id"], destino_oficina_id})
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

        tramites_a_bloquear = sorted({contexto["tramite_id"], destino_tramite_id})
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
        if folio is None:
            raise ValidationError({"folio_id": "El folio no existe."})

        if folio.estado != Folio.Estado.EN_ESPERA or folio.operador_responsable_id is not None:
            raise ValidationError("Solo se pueden trasladar folios que estén En espera.")

        if folio.oficina_id == nueva_oficina.pk and folio.tramite_id == nuevo_tramite.pk:
            raise ValidationError("Selecciona una oficina o trámite distinto al actual.")

        oficina_origen = oficinas_map.get(folio.oficina_id) or Oficina.objects.using(using).get(
            pk=folio.oficina_id
        )
        tramite_origen = tramites_map.get(folio.tramite_id) or Tramite.objects.using(using).get(
            pk=folio.tramite_id
        )

        instante = timezone.now()
        _validar_fecha_coherente(folio, instante, using)

        # Conserva intacta llegada_original para respetar prioridad en cola.
        folio.oficina = nueva_oficina
        folio.tramite = nuevo_tramite
        models.Model.save(
            folio,
            using=using,
            force_update=True,
            update_fields=["oficina", "tramite"],
        )
        evento = EventoFolio(
            folio=folio,
            actor=recepcion,
            fecha=instante,
            operacion=EventoFolio.Operacion.TRASLADO,
            estado_anterior=Folio.Estado.EN_ESPERA,
            estado_nuevo=Folio.Estado.EN_ESPERA,
            operador_responsable=None,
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
                "motivo": motivo_limpio,
            },
        )
        models.Model.save(evento, using=using, force_insert=True)
        return ResultadoTrasladoFolio(
            folio_id=folio.pk,
            evento_id=evento.pk,
            oficina_destino_id=nueva_oficina.pk,
            tramite_destino_id=nuevo_tramite.pk,
        )


def cerrar_por_ausencia(*, actor, folio_id, motivo) -> ResultadoCierreAusencia:
    """Cierra un folio estrictamente EN_ESPERA con estado terminal AUSENTE."""
    using = router.db_for_write(Folio)
    _validar_identidad_recepcion(actor, using)
    objetivo = _validar_folio_id(folio_id)
    motivo_limpio = _validar_motivo_obligatorio(
        motivo, "El motivo de cierre por ausencia es obligatorio."
    )

    with transaction.atomic(using=using):
        recepcion = _recepcion_bloqueada(actor, using)
        contexto = Folio.objects.using(using).filter(pk=objetivo).values("id", "oficina_id").first()
        if contexto is None:
            raise ValidationError({"folio_id": "El folio no existe."})

        Oficina.objects.using(using).select_for_update().get(pk=contexto["oficina_id"])
        folio = Folio.objects.using(using).select_for_update(of=("self",)).filter(pk=objetivo).first()
        if folio is None:
            raise ValidationError({"folio_id": "El folio no existe."})
        if folio.oficina_id != contexto["oficina_id"]:
            Oficina.objects.using(using).select_for_update().get(pk=folio.oficina_id)

        if (
            folio.estado != Folio.Estado.EN_ESPERA
            or folio.operador_responsable_id is not None
            or folio.inicio_atencion is not None
        ):
            raise ValidationError("Solo se pueden cerrar por ausencia los folios que estén En espera.")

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
            actor=recepcion,
            fecha=instante,
            operacion=EventoFolio.Operacion.CIERRE_AUSENCIA,
            estado_anterior=Folio.Estado.EN_ESPERA,
            estado_nuevo=Folio.Estado.AUSENTE,
            operador_responsable=None,
            asignacion_autorizante=None,
            oficina_contexto_id=folio.oficina_id,
            datos_iniciales={"motivo": motivo_limpio},
        )
        models.Model.save(evento, using=using, force_insert=True)
        return ResultadoCierreAusencia(
            folio_id=folio.pk,
            evento_id=evento.pk,
            estado=Folio.Estado.AUSENTE,
        )
