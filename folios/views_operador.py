"""Dos pantallas propias y acciones POST que delegan en servicios verificados."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from tramites.models import Tramite
from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .forms import oficinas_disponibles
from .forms_operador import (
    FormularioCerrarAusenciaOperador,
    FormularioFinalizar,
    FormularioIniciar,
    FormularioLlamar,
    FormularioNotaAtencion,
    FormularioPausa,
    FormularioReanudar,
    FormularioTrasladarOperador,
)
from .lecturas_inicio_operador import consultar_inicio_actual_operador
from .models import EventoFolio
from .services_disponibilidad import (
    Disponibilidad, consultar_disponibilidad, pausar_operador, reanudar_operador,
)
from .services_llamado import EstadoLlamado, llamar_siguiente
from .services_inicio import iniciar_atencion
from .services_operador import consultar_folio_actual_operador, consultar_pendientes_operador
from .services_operador_acciones import (
    agregar_nota_atencion,
    cerrar_por_ausencia_operador,
    trasladar_folio_operador,
)
from .services_resolucion import finalizar_atencion


_ACCIONES = {
    "LLAMAR": ("Llamar siguiente", "usuarios:operador_llamar"),
    "PAUSAR": ("Confirmar pausa", "usuarios:operador_pausar"),
    "REANUDAR": ("Reanudar atención", "usuarios:operador_reanudar"),
    "INICIAR": ("Iniciar atención", "usuarios:operador_iniciar"),
    "FINALIZAR": ("Finalizar atención", "usuarios:operador_finalizar"),
    "CERRAR_AUSENCIA": ("Confirmar cierre por ausencia", "usuarios:operador_ausente"),
    "NOTA_ATENCION": ("Guardar nota", "usuarios:operador_nota"),
    "TRASLADAR": ("Confirmar traslado", "usuarios:operador_trasladar"),
}
_RESULTADOS = {
    "LLAMADO": ("Se realizó el llamado. El folio quedó a tu cargo.", "llamado realizado"),
    "EN_PAUSA": ("Estás en pausa. No se realizó un llamado.", "en pausa; sin llamado"),
    "OCUPADO": ("Ya tienes un folio a tu cargo. No se realizó otro llamado.", "ocupado; sin llamado"),
    "SIN_ASIGNACIONES": ("No tienes oficinas asignadas activamente. No se realizó un llamado.", "sin asignaciones; sin llamado"),
    "SIN_PENDIENTES": ("No hay pendientes en tu cola. No se realizó un llamado.", "sin pendientes; sin llamado"),
    "PAUSADA": ("Se registró la pausa. Conservas tu folio, si lo tienes.", "pausa registrada"),
    "YA_EN_PAUSA": ("La pausa ya estaba abierta. No se creó otra pausa.", "pausa ya abierta"),
    "REANUDADA": ("Se cerró esa pausa. Reanudar no inicia automáticamente la atención.", "pausa cerrada"),
    "YA_REANUDADA": ("Esa pausa ya estaba cerrada. No se cerró otra pausa.", "pausa ya cerrada"),
}
_RESULTADOS_INICIO = {
    "INICIADA": ("Se inició la atención. El folio continúa a tu cargo.", "atención iniciada"),
    "YA_EN_ATENCION": ("La atención ya estaba iniciada. No se registró otro inicio.", "atención ya iniciada; sin otro inicio"),
    "EN_PAUSA": ("Primero debes reanudar. No se inició la atención. Después, pulsa Iniciar atención.", "en pausa; sin inicio de atención"),
}
_RESULTADOS_RESOLUCION = {
    "FINALIZADO": ("Se finalizó la atención con éxito.", "atención finalizada"),
    "DENEGADO": ("Se registró la atención como denegada.", "atención denegada"),
}
_RESULTADOS_ACCIONES = {
    "AUSENTE": ("Se cerró el folio por ausencia. Ya quedaste libre para llamar otro folio.", "cierre por ausencia"),
    "NOTA_REGISTRADA": ("Se registró la nota de atención.", "nota registrada"),
    "TRASLADADO": ("Se trasladó el folio a la oficina destino conservando su llegada original.", "folio trasladado"),
}


def _catalogos_traslado_operador():
    oficinas = list(oficinas_disponibles())
    tramites_por_oficina = {str(of.pk): [] for of in oficinas}
    if oficinas:
        for tramite in (
            Tramite.objects.filter(
                oficina_id__in=[of.pk for of in oficinas], activo=True
            )
            .order_by("nombre", "pk")
            .values("id", "nombre", "oficina_id")
        ):
            tramites_por_oficina[str(tramite["oficina_id"])].append(
                {"id": tramite["id"], "nombre": tramite["nombre"]}
            )
    return oficinas, tramites_por_oficina


def _notas_folio_actual(folio_id):
    eventos = list(
        EventoFolio.objects.filter(
            folio_id=folio_id,
            operacion=EventoFolio.Operacion.NOTA_ATENCION,
        )
        .select_related("actor")
        .order_by("-fecha", "-pk")
    )
    notas = []
    for evento in eventos:
        datos = evento.datos_iniciales if isinstance(evento.datos_iniciales, dict) else {}
        texto = datos.get("nota")
        if isinstance(texto, str) and texto.strip():
            notas.append(
                {
                    "texto": texto.strip(),
                    "fecha": evento.fecha,
                    "actor": evento.actor,
                }
            )
    return notas


def _pantalla(request, pagina):
    disponibilidad = consultar_disponibilidad(actor=request.user, operador_id=request.user.pk)
    actual = consultar_folio_actual_operador(actor=request.user)
    destino = "usuarios:operacion" if pagina == "cola" else "usuarios:operador_actual"
    referencia = disponibilidad.folio_actual
    # Son lecturas distintas: una discrepancia invita a actualizar, sin atribuir
    # a la pantalla la autorización de la siguiente operación.
    cambio = (
        (referencia.folio_id, referencia.estado, referencia.oficina_id) if referencia else None
    ) != ((actual.folio_id, actual.estado, actual.oficina_id) if actual else None)
    inicio_atencion = None
    if pagina == "actual" and actual is not None and actual.estado == "EN_ATENCION":
        inicio = consultar_inicio_actual_operador(actor=request.user)
        if inicio is not None and (inicio.folio_id, inicio.estado) == (actual.folio_id, actual.estado):
            inicio_atencion = inicio.inicio_atencion
        if inicio_atencion is None:
            cambio = True
    contexto = {
        "pagina": pagina, "disponibilidad": disponibilidad, "actual": actual,
        "cambio_durante_lectura": cambio, "destino": destino,
        "inicio_atencion": inicio_atencion,
        "disponibilidad_texto": {
            Disponibilidad.LIBRE: "Libre", Disponibilidad.OCUPADO: "Ocupado",
            Disponibilidad.EN_PAUSA: "En pausa",
        }[disponibilidad.disponibilidad],
    }
    if disponibilidad.disponibilidad == Disponibilidad.LIBRE and actual is None and not cambio:
        contexto["form_llamar"] = FormularioLlamar(actor=request.user, destino=destino)
    if (
        pagina == "actual" and actual is not None and actual.estado == "LLAMADO"
        and not cambio
    ):
        if (
            disponibilidad.pausa_abierta_id is None
            and disponibilidad.disponibilidad == Disponibilidad.OCUPADO
        ):
            contexto["form_iniciar"] = FormularioIniciar(
                actor=request.user, destino=destino, folio_id=actual.folio_id,
            )
        contexto["form_ausencia"] = FormularioCerrarAusenciaOperador(
            actor=request.user, destino=destino, folio_id=actual.folio_id,
        )
    if (
        pagina == "actual" and actual is not None and actual.estado == "EN_ATENCION"
        and not cambio
    ):
        contexto["form_finalizar"] = FormularioFinalizar(
            actor=request.user, destino=destino, folio_id=actual.folio_id,
        )
        contexto["form_nota"] = FormularioNotaAtencion(
            actor=request.user, destino=destino, folio_id=actual.folio_id,
        )
        oficinas_traslado, tramites_por_oficina = _catalogos_traslado_operador()
        contexto["oficinas_traslado"] = oficinas_traslado
        contexto["tramites_por_oficina"] = tramites_por_oficina
        contexto["form_trasladar"] = FormularioTrasladarOperador(
            actor=request.user,
            destino=destino,
            folio_id=actual.folio_id,
            initial={"oficina": actual.oficina_id},
        )
        contexto["notas_atencion"] = _notas_folio_actual(actual.folio_id)
    if disponibilidad.pausa_abierta_id is not None:
        contexto["form_reanudar"] = FormularioReanudar(
            actor=request.user, destino=destino, pausa_id=disponibilidad.pausa_abierta_id,
        )
    else:
        contexto["form_pausar"] = FormularioPausa(actor=request.user, destino=destino)
    status = 200
    if pagina == "cola":
        contexto["continuacion"] = "cursor" in request.GET
        try:
            contexto["pendientes"] = consultar_pendientes_operador(
                actor=request.user, cursor=request.GET.get("cursor"),
            )
        except ValidationError:
            contexto["error_cursor"] = "No se pudo abrir esa página de la cola. Vuelve al inicio para actualizarla."
            status = 400
    return render(request, f"operador/{pagina}.html", contexto, status=status)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_GET
def cola(request):
    return _pantalla(request, "cola")


@requiere_rol(Usuario.Rol.OPERADOR)
@require_GET
def actual(request):
    return _pantalla(request, "actual")


def _error_accion(request, form, *, status=400):
    # Un POST fallido conserva token, clave y captura; no crea otra intención,
    # no sustituye pausa ni folio y no necesita nuevas lecturas de negocio.
    form.marcar_errores()
    destino = form.intencion.destino if form.intencion else "usuarios:operacion"
    texto, ruta = _ACCIONES[form.operacion]
    contexto = {
        "form": form, "destino": destino, "accion_texto": texto, "accion_ruta": ruta,
        "pagina": "cola" if destino == "usuarios:operacion" else "actual",
        "messages": [],
    }
    if form.operacion == "TRASLADAR":
        _, tramites_por_oficina = _catalogos_traslado_operador()
        contexto["tramites_por_oficina"] = tramites_por_oficina
    return render(request, "operador/accion.html", contexto, status=status)


def _procesar(request, formulario):
    # Un doble POST puede llegar antes de consumir el mensaje del primero.
    # Conservar solo el resultado de esta petición evita presentarlo dos veces;
    # los mensajes de otras funciones se mantienen.
    anteriores = list(messages.get_messages(request))
    for mensaje in anteriores:
        if "operador" not in (mensaje.extra_tags or "").split():
            messages.add_message(request, mensaje.level, mensaje.message, extra_tags=mensaje.extra_tags)
    form = formulario(request.POST, actor=request.user)
    if not form.is_valid():
        return _error_accion(request, form)
    intencion = form.intencion
    try:
        if form.operacion == "LLAMAR":
            resultado = llamar_siguiente(actor=request.user, solicitud_id=intencion.solicitud_id)
        elif form.operacion == "PAUSAR":
            resultado = pausar_operador(
                actor=request.user, solicitud_id=intencion.solicitud_id,
                motivo=form.cleaned_data["motivo"],
            )
        elif form.operacion == "INICIAR":
            resultado = iniciar_atencion(
                actor=request.user, solicitud_id=intencion.solicitud_id, folio_id=intencion.folio_id,
            )
        elif form.operacion == "FINALIZAR":
            resultado = finalizar_atencion(
                actor=request.user, solicitud_id=intencion.solicitud_id, folio_id=intencion.folio_id,
                resultado=form.cleaned_data["resultado"],
                notas_resolucion=form.cleaned_data["notas_resolucion"],
            )
        elif form.operacion == "CERRAR_AUSENCIA":
            resultado = cerrar_por_ausencia_operador(
                actor=request.user,
                folio_id=intencion.folio_id,
                solicitud_id=intencion.solicitud_id,
                motivo=form.cleaned_data["motivo"],
            )
        elif form.operacion == "NOTA_ATENCION":
            resultado = agregar_nota_atencion(
                actor=request.user,
                folio_id=intencion.folio_id,
                solicitud_id=intencion.solicitud_id,
                nota=form.cleaned_data["nota"],
            )
        elif form.operacion == "TRASLADAR":
            resultado = trasladar_folio_operador(
                actor=request.user,
                folio_id=intencion.folio_id,
                solicitud_id=intencion.solicitud_id,
                nueva_oficina_id=form.cleaned_data["oficina"].pk,
                nuevo_tramite_id=form.cleaned_data["tramite"].pk,
                motivo=form.cleaned_data["motivo"],
            )
        else:
            resultado = reanudar_operador(
                actor=request.user, solicitud_id=intencion.solicitud_id, pausa_id=intencion.pausa_id,
            )
    except ValidationError as error:
        for mensaje in error.messages:
            form.add_error(None, mensaje)
        return _error_accion(request, form)
    except DatabaseError:
        form.add_error(None, "No se pudo confirmar la respuesta. Reintenta este mismo formulario sin cambiar los datos.")
        return _error_accion(request, form, status=503)
    resultados = (
        _RESULTADOS_INICIO if form.operacion == "INICIAR"
        else _RESULTADOS_RESOLUCION if form.operacion == "FINALIZAR"
        else _RESULTADOS_ACCIONES if form.operacion in {"CERRAR_AUSENCIA", "NOTA_ATENCION", "TRASLADAR"}
        else _RESULTADOS
    )
    mensaje, historico = resultados[resultado.resultado]
    if resultado.repetida:
        messages.info(request, (
            f"Solicitud ya procesada. Resultado original: {historico}. "
            "No se ejecutó otra transición. Consulta el estado actual."
        ), extra_tags="operador")
    elif form.operacion in {"CERRAR_AUSENCIA", "NOTA_ATENCION", "TRASLADAR"}:
        messages.success(request, mensaje, extra_tags="operador")
    else:
        messages.info(request, mensaje, extra_tags="operador")
    destino = (
        "usuarios:operador_actual"
        if form.operacion == "INICIAR" or (form.operacion == "LLAMAR" and resultado.resultado == EstadoLlamado.LLAMADO)
        else intencion.destino
    )
    return redirect(destino)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def llamar(request):
    return _procesar(request, FormularioLlamar)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def pausar(request):
    return _procesar(request, FormularioPausa)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def reanudar(request):
    return _procesar(request, FormularioReanudar)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def iniciar(request):
    return _procesar(request, FormularioIniciar)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def finalizar(request):
    return _procesar(request, FormularioFinalizar)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def cerrar_ausencia(request):
    return _procesar(request, FormularioCerrarAusenciaOperador)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def registrar_nota(request):
    return _procesar(request, FormularioNotaAtencion)


@requiere_rol(Usuario.Rol.OPERADOR)
@require_POST
def trasladar(request):
    return _procesar(request, FormularioTrasladarOperador)
