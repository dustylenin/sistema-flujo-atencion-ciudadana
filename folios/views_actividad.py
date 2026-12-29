"""Bitácora centralizada de Registro de actividad para el rol Administrador."""

from datetime import date, datetime, time, timedelta

from django.core.paginator import Paginator
from django.db.models import Q, TextField
from django.db.models.functions import Cast, Lower
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from oficinas.models import EventoAsignacion, Oficina
from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .models import EventoDisponibilidad, EventoFolio
from .presentacion import (
    codigo_folio,
    etiqueta_estado,
    formatear_duracion,
    resumen_evento,
)
from .services_disponibilidad import consultar_pausas

CATEGORIAS_ACTIVIDAD = frozenset({"todas", "folios", "asignaciones", "pausas"})
DIAS_RANGO_ACTIVIDAD_DEFAULT = 7
REGISTROS_POR_PAGINA_ACTIVIDAD = 25


def _parsear_fecha_iso(valor: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor)
    except ValueError:
        return None


def _fecha_local_texto(valor: datetime) -> str:
    local = timezone.localtime(valor)
    return local.strftime("%d/%m/%Y %H:%M:%S %Z")


def _nombre_usuario(usuario) -> str:
    if usuario is None:
        return "-"
    return usuario.first_name or usuario.username


def _normalizar_evento_folio(ev: EventoFolio) -> dict:
    if ev.oficina_contexto is not None:
        oficina = ev.oficina_contexto
    elif ev.asignacion_autorizante is not None and ev.asignacion_autorizante.oficina is not None:
        oficina = ev.asignacion_autorizante.oficina
    else:
        oficina = ev.folio.oficina

    folio_cod = codigo_folio(ev.folio_id)
    folio_url = reverse("usuarios:admin_detalle_historial", args=[ev.folio_id])
    lineas_resumen = resumen_evento(ev)
    datos_json = ev.datos_iniciales if isinstance(ev.datos_iniciales, dict) else {}
    motivo = (
        datos_json.get("motivo")
        or datos_json.get("notas_resolucion")
        or datos_json.get("nota")
        or ""
    )
    if not isinstance(motivo, str):
        motivo = ""
    motivo = motivo.strip()

    datos_detalle = [
        {"etiqueta": "Ciudadano", "valor": ev.folio.nombre_completo},
        {"etiqueta": "Trámite", "valor": ev.folio.tramite.nombre},
        {
            "etiqueta": "Transición de estado",
            "valor": f"{etiqueta_estado(ev.estado_anterior)} → {etiqueta_estado(ev.estado_nuevo)}",
        },
    ]
    if ev.operador_responsable is not None:
        datos_detalle.append(
            {
                "etiqueta": "Operador responsable",
                "valor": f"{_nombre_usuario(ev.operador_responsable)} ({ev.operador_responsable.username})",
            }
        )
    for idx, linea in enumerate(lineas_resumen, start=1):
        datos_detalle.append({"etiqueta": f"Detalle {idx}", "valor": linea})

    clave = f"folio-{ev.pk}"
    return {
        "clave": clave,
        "orden_id": (3, ev.pk),
        "fecha": ev.fecha,
        "categoria": "folios",
        "categoria_label": "Folios",
        "categoria_clase": "estado estado-llamado",
        "accion": ev.get_operacion_display(),
        "actor_nombre": _nombre_usuario(ev.actor),
        "actor_username": ev.actor.username,
        "actor_rol": ev.actor.get_rol_display(),
        "contexto_principal": f"{folio_cod} · {ev.folio.nombre_completo}",
        "contexto_secundario": f"{oficina.nombre} · {ev.folio.tramite.nombre}",
        "resumen_corto": lineas_resumen[0] if lineas_resumen else f"Estado: {etiqueta_estado(ev.estado_nuevo)}",
        "folio_codigo": folio_cod,
        "folio_url": folio_url,
        "oficina_nombre": oficina.nombre,
        "detalle_modal": {
            "fecha_texto": _fecha_local_texto(ev.fecha),
            "categoria_label": "Folios",
            "accion": ev.get_operacion_display(),
            "actor_nombre": _nombre_usuario(ev.actor),
            "actor_username": ev.actor.username,
            "actor_rol": ev.actor.get_rol_display(),
            "oficina": oficina.nombre,
            "folio_codigo": folio_cod,
            "folio_url": folio_url,
            "motivo": motivo,
            "datos": datos_detalle,
        },
    }


def _normalizar_evento_asignacion(ev: EventoAsignacion) -> dict:
    operador = ev.asignacion.operador
    oficina = ev.asignacion.oficina
    est_anterior = (
        "Sin registro"
        if ev.activo_anterior is None
        else ("Activa" if ev.activo_anterior else "Inactiva")
    )
    est_nuevo = "Activa" if ev.activo_nuevo else "Inactiva"
    accion = f"{ev.get_operacion_display()} de asignación"

    datos_detalle = [
        {
            "etiqueta": "Operador",
            "valor": f"{_nombre_usuario(operador)} ({operador.username})",
        },
        {"etiqueta": "Oficina", "valor": oficina.nombre},
        {"etiqueta": "Estado anterior", "valor": est_anterior},
        {"etiqueta": "Estado nuevo", "valor": est_nuevo},
    ]

    clave = f"asignacion-{ev.pk}"
    return {
        "clave": clave,
        "orden_id": (2, ev.pk),
        "fecha": ev.fecha,
        "categoria": "asignaciones",
        "categoria_label": "Asignaciones",
        "categoria_clase": "estado estado-en-atencion",
        "accion": accion,
        "actor_nombre": _nombre_usuario(ev.actor),
        "actor_username": ev.actor.username,
        "actor_rol": ev.actor.get_rol_display(),
        "contexto_principal": f"{_nombre_usuario(operador)} ({operador.username})",
        "contexto_secundario": oficina.nombre,
        "resumen_corto": f"{est_anterior} → {est_nuevo}",
        "folio_codigo": None,
        "folio_url": None,
        "oficina_nombre": oficina.nombre,
        "detalle_modal": {
            "fecha_texto": _fecha_local_texto(ev.fecha),
            "categoria_label": "Asignaciones",
            "accion": accion,
            "actor_nombre": _nombre_usuario(ev.actor),
            "actor_username": ev.actor.username,
            "actor_rol": ev.actor.get_rol_display(),
            "oficina": oficina.nombre,
            "folio_codigo": None,
            "folio_url": None,
            "motivo": "",
            "datos": datos_detalle,
        },
    }


def _normalizar_evento_disponibilidad(ev: EventoDisponibilidad, ahora: datetime) -> dict:
    pausa = ev.pausa
    operador = pausa.operador
    oficina = pausa.oficina_contexto
    oficina_nombre = oficina.nombre if oficina is not None else "Sin oficina en contexto"
    folio_cod = codigo_folio(pausa.folio_contexto_id) if pausa.folio_contexto_id else None
    folio_url = (
        reverse("usuarios:admin_detalle_historial", args=[pausa.folio_contexto_id])
        if pausa.folio_contexto_id
        else None
    )
    duracion_texto = formatear_duracion((pausa.fin or ahora) - pausa.inicio)
    estado_pausa = "En curso" if pausa.fin is None else "Finalizada"
    accion = (
        "Inicio de pausa"
        if ev.operacion == EventoDisponibilidad.Operacion.PAUSA
        else "Reanudación de atención"
    )

    datos_detalle = [
        {
            "etiqueta": "Operador",
            "valor": f"{_nombre_usuario(operador)} ({operador.username})",
        },
        {"etiqueta": "Estado de la pausa", "valor": estado_pausa},
        {"etiqueta": "Duración", "valor": duracion_texto},
        {"etiqueta": "Inicio de pausa", "valor": _fecha_local_texto(pausa.inicio)},
    ]
    if pausa.fin is not None:
        datos_detalle.append({"etiqueta": "Fin de pausa", "valor": _fecha_local_texto(pausa.fin)})

    clave = f"pausa-{ev.pk}"
    return {
        "clave": clave,
        "orden_id": (1, ev.pk),
        "fecha": ev.fecha,
        "categoria": "pausas",
        "categoria_label": "Pausas",
        "categoria_clase": "estado disponibilidad-en_pausa",
        "accion": accion,
        "actor_nombre": _nombre_usuario(ev.actor),
        "actor_username": ev.actor.username,
        "actor_rol": ev.actor.get_rol_display(),
        "contexto_principal": f"{_nombre_usuario(operador)} ({operador.username})",
        "contexto_secundario": f"{oficina_nombre} · Duración: {duracion_texto}",
        "resumen_corto": pausa.motivo.strip(),
        "folio_codigo": folio_cod,
        "folio_url": folio_url,
        "oficina_nombre": oficina_nombre,
        "detalle_modal": {
            "fecha_texto": _fecha_local_texto(ev.fecha),
            "categoria_label": "Pausas y disponibilidad",
            "accion": accion,
            "actor_nombre": _nombre_usuario(ev.actor),
            "actor_username": ev.actor.username,
            "actor_rol": ev.actor.get_rol_display(),
            "oficina": oficina_nombre,
            "folio_codigo": folio_cod,
            "folio_url": folio_url,
            "motivo": pausa.motivo.strip(),
            "datos": datos_detalle,
        },
    }


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_GET
def registro_actividad(request):
    hoy = timezone.localdate()
    tz_local = timezone.get_current_timezone()
    ahora = timezone.now()
    fecha_desde_default = hoy - timedelta(days=DIAS_RANGO_ACTIVIDAD_DEFAULT - 1)
    fecha_hasta_default = hoy

    raw_desde = request.GET.get("desde", "").strip()
    raw_hasta = request.GET.get("hasta", "").strip()
    fecha_desde = _parsear_fecha_iso(raw_desde)
    fecha_hasta = _parsear_fecha_iso(raw_hasta)
    fecha_invalida = bool(
        (raw_desde and fecha_desde is None) or (raw_hasta and fecha_hasta is None)
    )
    fechas_invertidas = False

    if fecha_desde is None:
        fecha_desde = fecha_desde_default
    if fecha_hasta is None:
        fecha_hasta = fecha_hasta_default
    if fecha_desde > fecha_hasta:
        fecha_desde, fecha_hasta = fecha_hasta, fecha_desde
        fechas_invertidas = True

    inicio_rango = timezone.make_aware(datetime.combine(fecha_desde, time.min), tz_local)
    fin_rango = timezone.make_aware(
        datetime.combine(fecha_hasta + timedelta(days=1), time.min), tz_local
    )

    filtro_categoria = request.GET.get("categoria", "todas").strip().lower()
    if filtro_categoria not in CATEGORIAS_ACTIVIDAD:
        filtro_categoria = "todas"

    filtro_q = request.GET.get("q", "").strip()
    q_codigo = filtro_q[4:].strip() if filtro_q.upper().startswith("FOL-") else filtro_q

    filtro_actor = request.GET.get("actor", "").strip()
    actor_id = None
    if filtro_actor:
        try:
            actor_id = int(filtro_actor)
            filtro_actor = str(actor_id)
        except ValueError:
            filtro_actor = ""

    filtro_oficina = request.GET.get("oficina", "").strip()
    oficina_id = None
    if filtro_oficina:
        try:
            oficina_id = int(filtro_oficina)
            filtro_oficina = str(oficina_id)
        except ValueError:
            filtro_oficina = ""

    # Catálogos para filtros (2 consultas fijas)
    oficinas_filtro = list(Oficina.objects.all().order_by(Lower("nombre"), "pk"))
    actores_filtro = list(Usuario.objects.all().order_by(Lower("first_name"), "username"))
    actor_seleccionado = (
        next((u for u in actores_filtro if u.pk == actor_id), None)
        if actor_id is not None
        else None
    )

    # Fuente 1: EventoFolio (1 consulta con select_related)
    qs_folios = EventoFolio.objects.filter(
        fecha__gte=inicio_rango,
        fecha__lt=fin_rango,
    ).select_related(
        "actor",
        "folio__oficina",
        "folio__tramite",
        "operador_responsable",
        "oficina_contexto",
        "asignacion_autorizante__oficina",
    )
    if actor_id is not None:
        qs_folios = qs_folios.filter(actor_id=actor_id)
    if oficina_id is not None:
        qs_folios = qs_folios.filter(
            Q(oficina_contexto_id=oficina_id)
            | Q(oficina_contexto_id__isnull=True, folio__oficina_id=oficina_id)
        )
    if filtro_q:
        qs_folios = qs_folios.annotate(
            folio_id_texto=Cast("folio_id", output_field=TextField()),
            datos_texto=Cast("datos_iniciales", output_field=TextField()),
        ).filter(
            Q(actor__username__icontains=filtro_q)
            | Q(actor__first_name__icontains=filtro_q)
            | Q(folio__nombre_completo__icontains=filtro_q)
            | Q(folio_id_texto__icontains=filtro_q)
            | Q(folio_id_texto__icontains=q_codigo)
            | Q(oficina_contexto__nombre__icontains=filtro_q)
            | Q(folio__oficina__nombre__icontains=filtro_q)
            | Q(folio__tramite__nombre__icontains=filtro_q)
            | Q(datos_texto__icontains=filtro_q)
        )
    eventos_folios = [_normalizar_evento_folio(ev) for ev in qs_folios.order_by("-fecha", "-pk")]

    # Fuente 2: EventoAsignacion (1 consulta con select_related)
    qs_asignaciones = EventoAsignacion.objects.filter(
        fecha__gte=inicio_rango,
        fecha__lt=fin_rango,
    ).select_related("actor", "asignacion__operador", "asignacion__oficina")
    if actor_id is not None:
        qs_asignaciones = qs_asignaciones.filter(actor_id=actor_id)
    if oficina_id is not None:
        qs_asignaciones = qs_asignaciones.filter(asignacion__oficina_id=oficina_id)
    if filtro_q:
        qs_asignaciones = qs_asignaciones.filter(
            Q(actor__username__icontains=filtro_q)
            | Q(actor__first_name__icontains=filtro_q)
            | Q(asignacion__operador__username__icontains=filtro_q)
            | Q(asignacion__operador__first_name__icontains=filtro_q)
            | Q(asignacion__oficina__nombre__icontains=filtro_q)
            | Q(operacion__icontains=filtro_q)
        )
    eventos_asignaciones = [
        _normalizar_evento_asignacion(ev) for ev in qs_asignaciones.order_by("-fecha", "-pk")
    ]

    # Fuente 3: EventoDisponibilidad / PausaOperador (1 consulta con select_related)
    qs_pausas = EventoDisponibilidad.objects.filter(
        fecha__gte=inicio_rango,
        fecha__lt=fin_rango,
    ).select_related(
        "actor",
        "pausa__operador",
        "pausa__oficina_contexto",
        "pausa__folio_contexto",
    )
    if actor_id is not None:
        qs_pausas = qs_pausas.filter(actor_id=actor_id)
    if oficina_id is not None:
        qs_pausas = qs_pausas.filter(pausa__oficina_contexto_id=oficina_id)
    if filtro_q:
        qs_pausas = qs_pausas.annotate(
            pausa_folio_texto=Cast("pausa__folio_contexto_id", output_field=TextField()),
        ).filter(
            Q(actor__username__icontains=filtro_q)
            | Q(actor__first_name__icontains=filtro_q)
            | Q(pausa__operador__username__icontains=filtro_q)
            | Q(pausa__operador__first_name__icontains=filtro_q)
            | Q(pausa__motivo__icontains=filtro_q)
            | Q(pausa__oficina_contexto__nombre__icontains=filtro_q)
            | Q(pausa_folio_texto__icontains=filtro_q)
            | Q(pausa_folio_texto__icontains=q_codigo)
        )
    eventos_pausas = [
        _normalizar_evento_disponibilidad(ev, ahora) for ev in qs_pausas.order_by("-fecha", "-pk")
    ]

    # Integración con consultar_pausas cuando se filtra un operador concreto
    pausas_consultadas = ()
    if (
        actor_seleccionado is not None
        and actor_seleccionado.rol == Usuario.Rol.OPERADOR
        and filtro_categoria in {"todas", "pausas"}
    ):
        pausas_consultadas = consultar_pausas(
            actor=request.user,
            operador_id=actor_seleccionado.pk,
            fecha_desde=inicio_rango,
            fecha_hasta=fin_rango - timedelta(microseconds=1),
            oficina_id=oficina_id,
        )

    resumen = {
        "total": len(eventos_folios) + len(eventos_asignaciones) + len(eventos_pausas),
        "folios": len(eventos_folios),
        "asignaciones": len(eventos_asignaciones),
        "pausas": len(eventos_pausas),
    }

    if filtro_categoria == "folios":
        consolidados = eventos_folios
    elif filtro_categoria == "asignaciones":
        consolidados = eventos_asignaciones
    elif filtro_categoria == "pausas":
        consolidados = eventos_pausas
    else:
        consolidados = eventos_folios + eventos_asignaciones + eventos_pausas

    consolidados.sort(key=lambda item: (item["fecha"], item["orden_id"]), reverse=True)

    paginator = Paginator(consolidados, REGISTROS_POR_PAGINA_ACTIVIDAD)
    page_obj = paginator.get_page(request.GET.get("page"))

    detalles_pagina = {item["clave"]: item["detalle_modal"] for item in page_obj.object_list}

    params_paginacion = request.GET.copy()
    params_paginacion.pop("page", None)
    querystring_paginacion = params_paginacion.urlencode()

    presets = {
        "hoy_desde": hoy.isoformat(),
        "hoy_hasta": hoy.isoformat(),
        "siete_desde": (hoy - timedelta(days=6)).isoformat(),
        "treinta_desde": (hoy - timedelta(days=29)).isoformat(),
    }
    hay_filtros = bool(
        filtro_categoria != "todas"
        or filtro_q
        or filtro_actor
        or filtro_oficina
        or fecha_desde != fecha_desde_default
        or fecha_hasta != fecha_hasta_default
    )

    return render(
        request,
        "administracion/registro_actividad.html",
        {
            "seccion": "actividad",
            "pagina": "actividad",
            "page_obj": page_obj,
            "eventos": page_obj.object_list,
            "detalles_pagina": detalles_pagina,
            "resumen": resumen,
            "pausas_consultadas": pausas_consultadas,
            "actor_seleccionado": actor_seleccionado,
            "oficinas_filtro": oficinas_filtro,
            "actores_filtro": actores_filtro,
            "filtro_categoria": filtro_categoria,
            "filtro_q": filtro_q,
            "filtro_actor": filtro_actor,
            "filtro_oficina": filtro_oficina,
            "filtro_desde": fecha_desde.isoformat(),
            "filtro_hasta": fecha_hasta.isoformat(),
            "fecha_desde": fecha_desde,
            "fecha_hasta": fecha_hasta,
            "fecha_invalida": fecha_invalida,
            "fechas_invertidas": fechas_invertidas,
            "hay_filtros": hay_filtros,
            "presets": presets,
            "querystring_paginacion": querystring_paginacion,
            "url_actualizar": request.get_full_path(),
        },
    )
