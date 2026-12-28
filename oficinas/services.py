"""Creación/reactivación/desactivación con autorización actual, bloqueos y evento atómico.

Las primitivas privadas usan la persistencia interna de Django; ninguna vía
pública de los modelos permite invocarlas mediante una opción de omisión.
Folios y auditoría global siguen fuera del alcance.
"""

from dataclasses import dataclass
from enum import StrEnum

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, router, transaction

from .models import AsignacionOperadorOficina, EventoAsignacion, Oficina


class EstadoAsignacion(StrEnum):
    CREADA = "CREADA"
    REACTIVADA = "REACTIVADA"
    DESACTIVADA = "DESACTIVADA"
    YA_ACTIVA = "YA_ACTIVA"
    YA_INACTIVA = "YA_INACTIVA"
    REQUIERE_REACTIVACION = "REQUIERE_REACTIVACION"
    ASIGNACION_INEXISTENTE = "ASIGNACION_INEXISTENTE"


@dataclass(frozen=True)
class ResultadoAsignacion:
    estado: EstadoAsignacion
    asignacion_id: int | None
    evento_id: int | None = None


@dataclass(frozen=True)
class ResultadoSincronizacion:
    creadas: tuple[int, ...]
    reactivadas: tuple[int, ...]
    desactivadas: tuple[int, ...]
    sin_cambios: tuple[int, ...]

    @property
    def hubo_cambios(self) -> bool:
        return bool(self.creadas or self.reactivadas or self.desactivadas)


def _validar_actor_inicial(actor, using):
    Usuario = get_user_model()
    if (
        not isinstance(actor, Usuario) or not actor.is_authenticated
        or actor.pk is None or actor._state.adding or actor._state.db != using
    ):
        raise PermissionDenied("Se requiere un administrador funcional autenticado y activo.")


def _registrar_evento(*, asignacion, actor, operacion, anterior, nuevo=True, using):
    evento = EventoAsignacion(
        asignacion=asignacion, actor=actor, operacion=operacion,
        activo_anterior=anterior, activo_nuevo=nuevo,
    )
    models.Model.save(evento, using=using, force_insert=True)
    return evento


def _crear_con_evento(*, operador, oficina, actor, using):
    asignacion = AsignacionOperadorOficina(operador=operador, oficina=oficina, activo=True)
    models.Model.save(asignacion, using=using, force_insert=True)
    evento = _registrar_evento(
        asignacion=asignacion, actor=actor, operacion=EventoAsignacion.Operacion.CREACION,
        anterior=None, using=using,
    )
    return ResultadoAsignacion(EstadoAsignacion.CREADA, asignacion.pk, evento.pk)


def _reactivar_con_evento(*, asignacion, actor, using):
    asignacion.activo = True
    models.Model.save(asignacion, using=using, force_update=True, update_fields=["activo"])
    evento = _registrar_evento(
        asignacion=asignacion, actor=actor, operacion=EventoAsignacion.Operacion.REACTIVACION,
        anterior=False, using=using,
    )
    return ResultadoAsignacion(EstadoAsignacion.REACTIVADA, asignacion.pk, evento.pk)


def _desactivar_con_evento(*, asignacion, actor, using):
    asignacion.activo = False
    models.Model.save(asignacion, using=using, force_update=True, update_fields=["activo"])
    evento = _registrar_evento(
        asignacion=asignacion, actor=actor, operacion=EventoAsignacion.Operacion.DESACTIVACION,
        anterior=True, nuevo=False, using=using,
    )
    return ResultadoAsignacion(EstadoAsignacion.DESACTIVADA, asignacion.pk, evento.pk)


def _asignar(*, actor, operador_id, oficina_id, reactivar):
    Usuario = get_user_model()
    using = router.db_for_write(AsignacionOperadorOficina)
    _validar_actor_inicial(actor, using)
    with transaction.atomic(using=using):
        # Orden compartido: cuentas por PK, oficina, asignación. Incluso cuando
        # no existe la pareja, la fila del operador serializa su creación.
        cuentas = {}
        for pk in sorted({actor.pk, operador_id}):
            cuentas[pk] = Usuario.objects.using(using).select_for_update().filter(pk=pk).first()
        administrador = cuentas[actor.pk]
        if (
            administrador is None or not administrador.is_active
            or administrador.rol != Usuario.Rol.ADMINISTRADOR
        ):
            raise PermissionDenied("Se requiere un administrador funcional autenticado y activo.")
        operador = cuentas[operador_id]
        if operador is None:
            raise ValidationError({"operador": "La cuenta destino no existe."})
        oficina = Oficina.objects.using(using).select_for_update().filter(pk=oficina_id).first()
        if oficina is None:
            raise ValidationError({"oficina": "La oficina no existe."})
        asignacion = (
            AsignacionOperadorOficina.objects.using(using).select_for_update()
            .filter(operador_id=operador_id, oficina_id=oficina_id).first()
        )
        if asignacion is not None and asignacion.activo:
            return ResultadoAsignacion(EstadoAsignacion.YA_ACTIVA, asignacion.pk)
        if asignacion is not None and not reactivar:
            return ResultadoAsignacion(EstadoAsignacion.REQUIERE_REACTIVACION, asignacion.pk)
        if asignacion is None and reactivar:
            return ResultadoAsignacion(EstadoAsignacion.ASIGNACION_INEXISTENTE, None)
        if operador.rol != Usuario.Rol.OPERADOR or not operador.is_active:
            raise ValidationError({"operador": "Se requiere una cuenta OPERADOR activa."})
        if not oficina.activo:
            raise ValidationError({"oficina": "Se requiere una oficina activa."})
        if reactivar:
            return _reactivar_con_evento(asignacion=asignacion, actor=administrador, using=using)
        return _crear_con_evento(operador=operador, oficina=oficina, actor=administrador, using=using)


def crear_asignacion(*, actor, operador_id, oficina_id) -> ResultadoAsignacion:
    return _asignar(actor=actor, operador_id=operador_id, oficina_id=oficina_id, reactivar=False)


def reactivar_asignacion(*, actor, operador_id, oficina_id) -> ResultadoAsignacion:
    return _asignar(actor=actor, operador_id=operador_id, oficina_id=oficina_id, reactivar=True)


def desactivar_asignacion(*, actor, operador_id, oficina_id) -> ResultadoAsignacion:
    Usuario = get_user_model()
    using = router.db_for_write(AsignacionOperadorOficina)
    _validar_actor_inicial(actor, using)
    with transaction.atomic(using=using):
        # Mismo orden compartido: cuentas por PK, oficina, asignación.
        cuentas = {}
        for pk in sorted({actor.pk, operador_id}):
            cuentas[pk] = Usuario.objects.using(using).select_for_update().filter(pk=pk).first()
        administrador = cuentas[actor.pk]
        if (
            administrador is None or not administrador.is_active
            or administrador.rol != Usuario.Rol.ADMINISTRADOR
        ):
            raise PermissionDenied("Se requiere un administrador funcional autenticado y activo.")
        operador = cuentas[operador_id]
        if operador is None:
            raise ValidationError({"operador": "La cuenta destino no existe."})
        oficina = Oficina.objects.using(using).select_for_update().filter(pk=oficina_id).first()
        if oficina is None:
            raise ValidationError({"oficina": "La oficina no existe."})
        asignacion = (
            AsignacionOperadorOficina.objects.using(using).select_for_update()
            .filter(operador_id=operador_id, oficina_id=oficina_id).first()
        )
        if asignacion is None:
            return ResultadoAsignacion(EstadoAsignacion.ASIGNACION_INEXISTENTE, None)
        if not asignacion.activo:
            return ResultadoAsignacion(EstadoAsignacion.YA_INACTIVA, asignacion.pk)
        if operador.rol != Usuario.Rol.OPERADOR or not operador.is_active:
            raise ValidationError({"operador": "Se requiere una cuenta OPERADOR activa."})
        return _desactivar_con_evento(asignacion=asignacion, actor=administrador, using=using)


def sincronizar_asignaciones_operador(*, actor, operador_id, oficina_ids) -> ResultadoSincronizacion:
    """Sincroniza de forma atómica las oficinas asignadas a un operador.

    Crea asignaciones nuevas, reactiva las inactivas seleccionadas y desactiva
    las activas que fueron desmarcadas, delegando cada escritura en los
    servicios autorizados.
    """
    Usuario = get_user_model()
    using = router.db_for_write(AsignacionOperadorOficina)
    _validar_actor_inicial(actor, using)

    try:
        oficina_ids_set = {int(oid) for oid in oficina_ids}
    except (TypeError, ValueError) as exc:
        raise ValidationError({"oficinas": "La lista de oficinas contiene valores inválidos."}) from exc

    with transaction.atomic(using=using):
        # Orden compartido: cuentas por PK, oficinas por PK, asignaciones por PK.
        cuentas = {}
        for pk in sorted({actor.pk, operador_id}):
            cuentas[pk] = Usuario.objects.using(using).select_for_update().filter(pk=pk).first()
        administrador = cuentas[actor.pk]
        if (
            administrador is None or not administrador.is_active
            or administrador.rol != Usuario.Rol.ADMINISTRADOR
        ):
            raise PermissionDenied("Se requiere un administrador funcional autenticado y activo.")
        operador = cuentas[operador_id]
        if operador is None:
            raise ValidationError({"operador": "La cuenta destino no existe."})
        if operador.rol != Usuario.Rol.OPERADOR or not operador.is_active:
            raise ValidationError({"operador": "Se requiere una cuenta OPERADOR activa."})

        existentes_oficina_ids = set(
            AsignacionOperadorOficina.objects.using(using)
            .filter(operador_id=operador_id)
            .values_list("oficina_id", flat=True)
        )
        oficinas_a_bloquear = sorted(oficina_ids_set | existentes_oficina_ids)
        oficinas_map = {
            oficina.pk: oficina
            for oficina in Oficina.objects.using(using)
            .select_for_update()
            .filter(pk__in=oficinas_a_bloquear)
            .order_by("pk")
        }

        faltantes = oficina_ids_set - set(oficinas_map)
        if faltantes:
            raise ValidationError({"oficinas": "Una o más oficinas seleccionadas no existen."})
        inactivas = [oid for oid in sorted(oficina_ids_set) if not oficinas_map[oid].activo]
        if inactivas:
            raise ValidationError({"oficinas": "Solo se pueden asignar oficinas activas."})

        asignaciones_existentes = {
            asignacion.oficina_id: asignacion
            for asignacion in AsignacionOperadorOficina.objects.using(using)
            .select_for_update()
            .filter(operador_id=operador_id)
            .order_by("pk")
        }

        creadas = []
        reactivadas = []
        desactivadas = []
        sin_cambios = []

        for oid in sorted(oficina_ids_set):
            asignacion = asignaciones_existentes.get(oid)
            if asignacion is None:
                res = crear_asignacion(actor=administrador, operador_id=operador_id, oficina_id=oid)
                creadas.append(res.asignacion_id)
            elif not asignacion.activo:
                res = reactivar_asignacion(actor=administrador, operador_id=operador_id, oficina_id=oid)
                reactivadas.append(res.asignacion_id)
            else:
                sin_cambios.append(asignacion.pk)

        for oid, asignacion in sorted(asignaciones_existentes.items()):
            if asignacion.activo and oid not in oficina_ids_set:
                res = desactivar_asignacion(actor=administrador, operador_id=operador_id, oficina_id=oid)
                desactivadas.append(res.asignacion_id)

        return ResultadoSincronizacion(
            creadas=tuple(creadas),
            reactivadas=tuple(reactivadas),
            desactivadas=tuple(desactivadas),
            sin_cambios=tuple(sin_cambios),
        )
