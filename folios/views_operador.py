"""Pantallas propias del Operador, historial y acciones POST verificadas."""

from datetime import date, datetime, time, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, TextField
from django.db.models.functions import Cast, Coalesce, Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from oficinas.models import AsignacionOperadorOficina, Oficina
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
from .models import EventoFolio, Folio
from .presentacion import (
    ESTADOS_CERRADOS,
    clase_estado,
    codigo_folio,
    construir_historial_y_notas,
    formatear_duracion,
)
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


ESTADOS_HISTORIAL_OPERADOR = frozenset({
    Folio.Estado.FINALIZADO,
    Folio.Estado.DENEGADO,
    Folio.Estado.AUSENTE,
})
ALCANCES_HISTORIAL = frozenset({"oficinas", "mios"})
DIAS_RANGO_HISTORIAL_DEFAULT = 7
FOLIOS_POR_PAGINA_HISTORIAL = 25


def _parsear_fecha_iso(valor: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor)
    except ValueError:
        return None


@requiere_rol(Usuario.Rol.OPERADOR)
@require_GET
def historial_operador(request):
    hoy = timezone.localdate()
    tz_local = timezone.get_current_timezone()
    fecha_desde_default = hoy - timedelta(days=DIAS_RANGO_HISTORIAL_DEFAULT - 1)
    fecha_hasta_default = hoy

    raw_desde = request.GET.get("desde", "").strip()
    raw_hasta = request.GET.get("hasta", "").strip()
    fecha_desde = _parsear_fecha_iso(raw_desde)
    fecha_hasta = _parsear_fecha_iso(raw_hasta)
    fecha_invalida = bool((raw_desde and fecha_desde is None) or (raw_hasta and fecha_hasta is None))

    if fecha_desde is None:
        fecha_desde = fecha_desde_default
    if fecha_hasta is None:
        fecha_hasta = fecha_hasta_default
    if fecha_desde > fecha_hasta:
        fecha_desde, fecha_hasta = fecha_hasta, fecha_desde

    inicio_rango = timezone.make_aware(datetime.combine(fecha_desde, time.min), tz_local)
    fin_rango = timezone.make_aware(
        datetime.combine(fecha_hasta + timedelta(days=1), time.min), tz_local
    )

    filtro_q = request.GET.get("q", "").strip()
    filtro_alcance = request.GET.get("alcance", "oficinas").strip().lower()
    if filtro_alcance not in ALCANCES_HISTORIAL:
        filtro_alcance = "oficinas"

    filtro_estado = request.GET.get("estado", "todos").strip().upper()
    if filtro_estado not in ESTADOS_HISTORIAL_OPERADOR:
        filtro_estado = "todos"

    filtro_oficina = request.GET.get("oficina", "").strip()
    oficina_id = None
    if filtro_oficina:
        try:
            oficina_id = int(filtro_oficina)
            filtro_oficina = str(oficina_id)
        except ValueError:
            filtro_oficina = ""

    oficinas_asignadas_ids = list(
        AsignacionOperadorOficina.objects.filter(
            operador=request.user,
            activo=True,
        ).values_list("oficina_id", flat=True)
    )
    oficinas_filtro = list(
        Oficina.objects.filter(
            Q(pk__in=oficinas_asignadas_ids)
            | Exists(
                EventoFolio.objects.filter(
                    actor_id=request.user.pk,
                    folio__oficina_id=OuterRef("pk"),
                )
            )
        ).order_by(Lower("nombre"), "pk")
    )

    participacion_subquery = EventoFolio.objects.filter(
        folio_id=OuterRef("pk"),
        actor_id=request.user.pk,
    )
    ultimo_evento_qs = EventoFolio.objects.filter(folio_id=OuterRef("pk")).order_by("-fecha", "-pk")
    ultimo_cierre_qs = EventoFolio.objects.filter(
        folio_id=OuterRef("pk"),
        operacion__in=[
            EventoFolio.Operacion.RESOLUCION,
            EventoFolio.Operacion.CIERRE_AUSENCIA,
        ],
    ).order_by("-fecha", "-pk")

    qs_seguro = Folio.objects.filter(estado__in=ESTADOS_CERRADOS).annotate(
        participo_operador=Exists(participacion_subquery),
        fecha_cierre=Coalesce(
            Subquery(ultimo_cierre_qs.values("fecha")[:1]),
            Subquery(ultimo_evento_qs.values("fecha")[:1]),
            F("llegada_original"),
        ),
        actor_cierre_username=Subquery(ultimo_cierre_qs.values("actor__username")[:1]),
        actor_cierre_nombre=Subquery(ultimo_cierre_qs.values("actor__first_name")[:1]),
    )
    if filtro_alcance == "mios":
        qs_seguro = qs_seguro.filter(participo_operador=True)
    else:
        qs_seguro = qs_seguro.filter(
            Q(oficina_id__in=oficinas_asignadas_ids) | Q(participo_operador=True)
        )

    qs_rango = qs_seguro.filter(fecha_cierre__gte=inicio_rango, fecha_cierre__lt=fin_rango)

    resumen = qs_rango.aggregate(
        total=Count("id"),
        finalizados=Count("id", filter=Q(estado=Folio.Estado.FINALIZADO)),
        denegados=Count("id", filter=Q(estado=Folio.Estado.DENEGADO)),
        ausentes=Count("id", filter=Q(estado=Folio.Estado.AUSENTE)),
    )

    qs = qs_rango.select_related("oficina", "tramite", "operador_responsable")
    if filtro_q:
        q_codigo = filtro_q[4:].strip() if filtro_q.upper().startswith("FOL-") else filtro_q
        filtro_texto = Q(nombre_completo__icontains=filtro_q) | Q(id_texto__icontains=filtro_q)
        if q_codigo and q_codigo != filtro_q:
            filtro_texto |= Q(id_texto__icontains=q_codigo)
        qs = qs.annotate(id_texto=Cast("id", output_field=TextField())).filter(filtro_texto)
    if oficina_id is not None:
        qs = qs.filter(oficina_id=oficina_id)
    if filtro_estado != "todos":
        qs = qs.filter(estado=filtro_estado)

    qs = qs.order_by("-fecha_cierre", "-llegada_original", "-id")

    paginator = Paginator(qs, FOLIOS_POR_PAGINA_HISTORIAL)
    page_obj = paginator.get_page(request.GET.get("page"))
    for folio in page_obj.object_list:
        folio.codigo = codigo_folio(folio.pk)
        folio.estado_clase = clase_estado(folio.estado)

    params_paginacion = request.GET.copy()
    params_paginacion.pop("page", None)
    querystring_paginacion = params_paginacion.urlencode()

    hay_filtros = bool(
        filtro_q
        or filtro_oficina
        or filtro_estado != "todos"
        or filtro_alcance != "oficinas"
        or fecha_desde != fecha_desde_default
        or fecha_hasta != fecha_hasta_default
    )

    return render(
        request,
        "operador/historial.html",
        {
            "pagina": "historial",
            "page_obj": page_obj,
            "folios": page_obj.object_list,
            "resumen": resumen,
            "oficinas_filtro": oficinas_filtro,
            "filtro_q": filtro_q,
            "filtro_oficina": filtro_oficina,
            "filtro_estado": filtro_estado,
            "filtro_alcance": filtro_alcance,
            "filtro_desde": fecha_desde.isoformat(),
            "filtro_hasta": fecha_hasta.isoformat(),
            "fecha_desde": fecha_desde,
            "fecha_hasta": fecha_hasta,
            "fecha_invalida": fecha_invalida,
            "hay_filtros": hay_filtros,
            "querystring_paginacion": querystring_paginacion,
            "url_actualizar": request.get_full_path(),
        },
    )


@requiere_rol(Usuario.Rol.OPERADOR)
@require_GET
def detalle_historial_operador(request, folio_id):
    oficinas_asignadas_ids = list(
        AsignacionOperadorOficina.objects.filter(
            operador=request.user,
            activo=True,
        ).values_list("oficina_id", flat=True)
    )
    participacion_subquery = EventoFolio.objects.filter(
        folio_id=OuterRef("pk"),
        actor_id=request.user.pk,
    )
    folio = get_object_or_404(
        Folio.objects.select_related(
            "oficina", "tramite", "operador_responsable", "registrado_por"
        )
        .annotate(participo_operador=Exists(participacion_subquery))
        .filter(
            (Q(oficina_id__in=oficinas_asignadas_ids) & Q(estado__in=ESTADOS_CERRADOS))
            | Q(participo_operador=True)
        ),
        pk=folio_id,
    )

    (
        eventos,
        notas_atencion,
        evento_creacion,
        evento_resolucion,
        evento_cierre,
    ) = construir_historial_y_notas(folio)

    registrado_por = evento_creacion.actor if evento_creacion is not None else folio.registrado_por
    referencia_fin = evento_cierre.fecha if evento_cierre is not None else timezone.now()
    tiempo_transcurrido = formatear_duracion(referencia_fin - folio.llegada_original)
    duracion_atencion = (
        formatear_duracion(referencia_fin - folio.inicio_atencion)
        if folio.inicio_atencion is not None
        else None
    )

    return render(
        request,
        "operador/detalle_historial.html",
        {
            "pagina": "historial",
            "folio": folio,
            "folio_codigo": codigo_folio(folio.pk),
            "estado_clase": clase_estado(folio.estado),
            "registrado_por": registrado_por,
            "evento_resolucion": evento_resolucion,
            "evento_cierre": evento_cierre,
            "tiempo_transcurrido": tiempo_transcurrido,
            "duracion_atencion": duracion_atencion,
            "notas_atencion": notas_atencion,
            "eventos": eventos,
        },
    )
