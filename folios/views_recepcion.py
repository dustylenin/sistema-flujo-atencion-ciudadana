"""Pantallas de seguimiento y acciones operativas para el rol Recepción."""

from datetime import datetime, time, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q, TextField
from django.db.models.functions import Cast, Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from oficinas.models import AsignacionOperadorOficina, Oficina
from tramites.models import Tramite
from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .forms import oficinas_disponibles
from .forms_recepcion import (
    FormularioCerrarAusencia,
    FormularioEditarCiudadano,
    FormularioTrasladarFolio,
)
from .models import EventoFolio, Folio, PausaOperador
from .services_recepcion_acciones import (
    ESTADOS_NO_TERMINALES,
    cerrar_por_ausencia,
    editar_datos_ciudadano,
    trasladar_folio_en_espera,
)

ESTADOS_VALIDOS = frozenset(Folio.Estado.values)
CLASES_ESTADO = {
    Folio.Estado.EN_ESPERA: "estado",
    Folio.Estado.LLAMADO: "estado estado-llamado",
    Folio.Estado.EN_ATENCION: "estado estado-en-atencion",
    Folio.Estado.FINALIZADO: "estado disponibilidad-libre",
    Folio.Estado.DENEGADO: "estado disponibilidad-en_pausa",
    Folio.Estado.AUSENTE: "estado disponibilidad-en_pausa",
}


def codigo_folio(folio_id) -> str:
    """Identificador legible derivado de la clave UUID del folio."""
    return f"FOL-{str(folio_id).split('-')[0].upper()}"


def _clase_estado(estado: str) -> str:
    return CLASES_ESTADO.get(estado, "estado")


def _etiqueta_estado(estado: str | None) -> str:
    if not estado:
        return "-"
    try:
        return Folio.Estado(estado).label
    except ValueError:
        return estado


def _formatear_duracion(delta: timedelta) -> str:
    total_segundos = max(0, int(delta.total_seconds()))
    minutos = total_segundos // 60
    if minutos < 1:
        return "Menos de 1 min"
    horas, rem_min = divmod(minutos, 60)
    if horas == 0:
        return f"{rem_min} min"
    if rem_min == 0:
        return f"{horas} h"
    return f"{horas} h {rem_min} min"


def _rango_dia_local():
    hoy = timezone.localdate()
    tz_local = timezone.get_current_timezone()
    inicio_dia = timezone.make_aware(datetime.combine(hoy, time.min), tz_local)
    fin_dia = inicio_dia + timedelta(days=1)
    return hoy, inicio_dia, fin_dia


def _resumen_evento(evento) -> list[str]:
    datos = evento.datos_iniciales if isinstance(evento.datos_iniciales, dict) else {}
    lineas = []
    if evento.operacion == EventoFolio.Operacion.EDICION_CIUDADANO:
        anteriores = datos.get("anteriores") or {}
        nuevos = datos.get("nuevos") or {}
        etiquetas = (
            ("nombre_completo", "Nombre"),
            ("correo", "Correo"),
            ("telefono", "Teléfono"),
        )
        for campo, etiqueta in etiquetas:
            antes = anteriores.get(campo, "")
            despues = nuevos.get(campo, "")
            if antes != despues:
                lineas.append(
                    f"{etiqueta}: «{antes or 'Vacío'}» → «{despues or 'Vacío'}»"
                )
    elif evento.operacion == EventoFolio.Operacion.TRASLADO:
        origen_of = datos.get("oficina_origen_nombre", "")
        origen_tr = datos.get("tramite_origen_nombre", "")
        destino_of = datos.get("oficina_destino_nombre", "")
        destino_tr = datos.get("tramite_destino_nombre", "")
        if origen_of or destino_of:
            lineas.append(f"{origen_of} ({origen_tr}) → {destino_of} ({destino_tr})")
        motivo = datos.get("motivo")
        if motivo:
            lineas.append(f"Motivo: {motivo}")
    elif evento.operacion == EventoFolio.Operacion.CIERRE_AUSENCIA:
        motivo = datos.get("motivo")
        if motivo:
            lineas.append(f"Motivo: {motivo}")
    elif evento.operacion == EventoFolio.Operacion.RESOLUCION:
        notas = datos.get("notas_resolucion")
        if notas:
            lineas.append(f"Notas: {notas}")
    elif evento.operacion == EventoFolio.Operacion.NOTA_ATENCION:
        nota = datos.get("nota")
        if nota:
            lineas.append(f"Nota: {nota}")
    return lineas


def _catalogos_traslado():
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


def _contexto_detalle_atencion(
    folio,
    *,
    form_editar_ciudadano=None,
    form_trasladar=None,
    form_cerrar_ausencia=None,
    abrir_modal="",
):
    eventos = list(
        EventoFolio.objects.filter(folio=folio)
        .select_related(
            "actor",
            "operador_responsable",
            "oficina_contexto",
            "asignacion_autorizante__oficina",
        )
        .order_by("-fecha", "-pk")
    )

    evento_creacion = None
    evento_resolucion = None
    evento_cierre = None
    notas_atencion = []

    for evento in eventos:
        evento.estado_nuevo_display = _etiqueta_estado(evento.estado_nuevo)
        evento.estado_nuevo_clase = _clase_estado(evento.estado_nuevo)
        evento.detalles_historial = _resumen_evento(evento)
        if evento.oficina_contexto is not None:
            evento.oficina_mostrada = evento.oficina_contexto
        elif (
            evento.asignacion_autorizante is not None
            and evento.asignacion_autorizante.oficina is not None
        ):
            evento.oficina_mostrada = evento.asignacion_autorizante.oficina
        else:
            evento.oficina_mostrada = folio.oficina

        if evento.operacion == EventoFolio.Operacion.CREACION and evento_creacion is None:
            evento_creacion = evento
        if evento.operacion == EventoFolio.Operacion.RESOLUCION and evento_resolucion is None:
            evento_resolucion = evento
            if evento_cierre is None:
                evento_cierre = evento
        if evento.operacion == EventoFolio.Operacion.CIERRE_AUSENCIA and evento_cierre is None:
            evento_cierre = evento

        if isinstance(evento.datos_iniciales, dict):
            texto_nota = (
                evento.datos_iniciales.get("notas_resolucion")
                or evento.datos_iniciales.get("nota")
                or evento.datos_iniciales.get("notas")
            )
            if isinstance(texto_nota, str) and texto_nota.strip():
                notas_atencion.append(
                    {
                        "texto": texto_nota.strip(),
                        "fecha": evento.fecha,
                        "actor": evento.actor,
                        "operacion": evento.get_operacion_display(),
                        "estado_nuevo": evento.estado_nuevo_display,
                    }
                )

    registrado_por = evento_creacion.actor if evento_creacion is not None else folio.registrado_por
    referencia_fin = evento_cierre.fecha if evento_cierre is not None else timezone.now()
    tiempo_transcurrido = _formatear_duracion(referencia_fin - folio.llegada_original)
    duracion_atencion = (
        _formatear_duracion(referencia_fin - folio.inicio_atencion)
        if folio.inicio_atencion is not None
        else None
    )

    puede_editar_ciudadano = folio.estado in ESTADOS_NO_TERMINALES
    puede_trasladar = folio.estado == Folio.Estado.EN_ESPERA
    puede_cerrar_ausencia = folio.estado == Folio.Estado.EN_ESPERA

    oficinas_traslado, tramites_por_oficina = _catalogos_traslado()

    if form_editar_ciudadano is None:
        form_editar_ciudadano = FormularioEditarCiudadano(
            initial={
                "nombre_completo": folio.nombre_completo,
                "correo": folio.correo,
                "telefono": folio.telefono,
            }
        )
    if form_trasladar is None:
        form_trasladar = FormularioTrasladarFolio(
            initial={"oficina": folio.oficina_id, "tramite": folio.tramite_id}
        )
    if form_cerrar_ausencia is None:
        form_cerrar_ausencia = FormularioCerrarAusencia()

    return {
        "seccion": "atenciones",
        "folio": folio,
        "folio_codigo": codigo_folio(folio.pk),
        "estado_clase": _clase_estado(folio.estado),
        "registrado_por": registrado_por,
        "evento_resolucion": evento_resolucion,
        "evento_cierre": evento_cierre,
        "tiempo_transcurrido": tiempo_transcurrido,
        "duracion_atencion": duracion_atencion,
        "notas_atencion": notas_atencion,
        "eventos": eventos,
        "puede_editar_ciudadano": puede_editar_ciudadano,
        "puede_trasladar": puede_trasladar,
        "puede_cerrar_ausencia": puede_cerrar_ausencia,
        "oficinas_traslado": oficinas_traslado,
        "tramites_por_oficina": tramites_por_oficina,
        "form_editar_ciudadano": form_editar_ciudadano,
        "form_trasladar": form_trasladar,
        "form_cerrar_ausencia": form_cerrar_ausencia,
        "abrir_modal": abrir_modal,
    }


def _cargar_errores_validacion(form, exc):
    if hasattr(exc, "message_dict"):
        for field, errs in exc.message_dict.items():
            form.add_error(field if field in form.fields else None, errs)
    elif hasattr(exc, "messages"):
        for msg in exc.messages:
            form.add_error(None, msg)
    else:
        form.add_error(None, str(exc))


@requiere_rol(Usuario.Rol.RECEPCION)
@require_GET
def atenciones_dia(request):
    hoy, inicio_dia, fin_dia = _rango_dia_local()

    folios_hoy_base = (
        Folio.objects.select_related("oficina", "tramite", "operador_responsable")
        .filter(llegada_original__gte=inicio_dia, llegada_original__lt=fin_dia)
    )

    conteos = folios_hoy_base.aggregate(
        total=Count("id"),
        en_espera=Count("id", filter=Q(estado=Folio.Estado.EN_ESPERA)),
        llamado=Count("id", filter=Q(estado=Folio.Estado.LLAMADO)),
        en_atencion=Count("id", filter=Q(estado=Folio.Estado.EN_ATENCION)),
        finalizado=Count("id", filter=Q(estado=Folio.Estado.FINALIZADO)),
        denegado=Count("id", filter=Q(estado=Folio.Estado.DENEGADO)),
        ausente=Count("id", filter=Q(estado=Folio.Estado.AUSENTE)),
        cerrados=Count(
            "id",
            filter=Q(
                estado__in=[
                    Folio.Estado.FINALIZADO,
                    Folio.Estado.DENEGADO,
                    Folio.Estado.AUSENTE,
                ]
            ),
        ),
    )

    filtro_q = request.GET.get("q", "").strip()
    filtro_oficina = request.GET.get("oficina", "").strip()
    filtro_tramite = request.GET.get("tramite", "").strip()
    filtro_estado = request.GET.get("estado", "").strip().upper()
    if filtro_estado not in ESTADOS_VALIDOS:
        filtro_estado = ""

    oficina_id = None
    if filtro_oficina:
        try:
            oficina_id = int(filtro_oficina)
            filtro_oficina = str(oficina_id)
        except ValueError:
            filtro_oficina = ""

    tramite_id = None
    if filtro_tramite:
        try:
            tramite_id = int(filtro_tramite)
            filtro_tramite = str(tramite_id)
        except ValueError:
            filtro_tramite = ""

    qs = folios_hoy_base
    if filtro_q:
        q_codigo = filtro_q[4:].strip() if filtro_q.upper().startswith("FOL-") else filtro_q
        filtro_texto = Q(nombre_completo__icontains=filtro_q) | Q(id_texto__icontains=filtro_q)
        if q_codigo and q_codigo != filtro_q:
            filtro_texto |= Q(id_texto__icontains=q_codigo)
        qs = qs.annotate(id_texto=Cast("id", output_field=TextField())).filter(filtro_texto)
    if oficina_id is not None:
        qs = qs.filter(oficina_id=oficina_id)
    if tramite_id is not None:
        qs = qs.filter(tramite_id=tramite_id)
    if filtro_estado:
        qs = qs.filter(estado=filtro_estado)

    folios = list(qs.order_by("-llegada_original", "-id"))
    for folio in folios:
        folio.codigo = codigo_folio(folio.pk)
        folio.estado_clase = _clase_estado(folio.estado)

    hay_filtros = bool(filtro_q or filtro_oficina or filtro_tramite or filtro_estado)

    return render(
        request,
        "recepcion/atenciones_dia.html",
        {
            "seccion": "atenciones",
            "fecha_hoy": hoy,
            "conteos": conteos,
            "folios": folios,
            "oficinas_filtro": Oficina.objects.all().order_by("nombre"),
            "tramites_filtro": Tramite.objects.select_related("oficina").all().order_by(
                "oficina__nombre", "nombre"
            ),
            "estados": Folio.Estado.choices,
            "filtro_q": filtro_q,
            "filtro_oficina": filtro_oficina,
            "filtro_tramite": filtro_tramite,
            "filtro_estado": filtro_estado,
            "hay_filtros": hay_filtros,
        },
    )


@requiere_rol(Usuario.Rol.RECEPCION)
@require_GET
def detalle_atencion(request, folio_id):
    folio = get_object_or_404(
        Folio.objects.select_related("oficina", "tramite", "operador_responsable", "registrado_por"),
        pk=folio_id,
    )
    return render(
        request,
        "recepcion/detalle_atencion.html",
        _contexto_detalle_atencion(folio),
    )


@requiere_rol(Usuario.Rol.RECEPCION)
@require_POST
def editar_ciudadano(request, folio_id):
    folio = get_object_or_404(
        Folio.objects.select_related("oficina", "tramite", "operador_responsable", "registrado_por"),
        pk=folio_id,
    )
    form = FormularioEditarCiudadano(request.POST)
    if form.is_valid():
        datos = form.cleaned_data
        try:
            editar_datos_ciudadano(
                actor=request.user,
                folio_id=folio.pk,
                nombre_completo=datos["nombre_completo"],
                correo=datos["correo"],
                telefono=datos["telefono"],
            )
        except ValidationError as exc:
            _cargar_errores_validacion(form, exc)
            messages.error(request, "No se pudieron actualizar los datos del ciudadano.")
        else:
            messages.success(request, "Datos del ciudadano actualizados correctamente.")
            return redirect("usuarios:recepcion_detalle_atencion", folio_id=folio.pk)
    else:
        messages.error(request, "Revisa los datos del ciudadano antes de guardar.")

    return render(
        request,
        "recepcion/detalle_atencion.html",
        _contexto_detalle_atencion(
            folio, form_editar_ciudadano=form, abrir_modal="editar"
        ),
    )


@requiere_rol(Usuario.Rol.RECEPCION)
@require_POST
def trasladar_folio(request, folio_id):
    folio = get_object_or_404(
        Folio.objects.select_related("oficina", "tramite", "operador_responsable", "registrado_por"),
        pk=folio_id,
    )
    form = FormularioTrasladarFolio(request.POST)
    if form.is_valid():
        datos = form.cleaned_data
        try:
            trasladar_folio_en_espera(
                actor=request.user,
                folio_id=folio.pk,
                nueva_oficina_id=datos["oficina"].pk,
                nuevo_tramite_id=datos["tramite"].pk,
                motivo=datos["motivo"],
            )
        except ValidationError as exc:
            _cargar_errores_validacion(form, exc)
            messages.error(request, "No se pudo trasladar el folio.")
        else:
            messages.success(request, "Folio trasladado correctamente conservando su llegada original.")
            return redirect("usuarios:recepcion_detalle_atencion", folio_id=folio.pk)
    else:
        messages.error(request, "Revisa la oficina, el trámite y el motivo del traslado.")

    return render(
        request,
        "recepcion/detalle_atencion.html",
        _contexto_detalle_atencion(
            folio, form_trasladar=form, abrir_modal="trasladar"
        ),
    )


@requiere_rol(Usuario.Rol.RECEPCION)
@require_POST
def cerrar_ausencia(request, folio_id):
    folio = get_object_or_404(
        Folio.objects.select_related("oficina", "tramite", "operador_responsable", "registrado_por"),
        pk=folio_id,
    )
    form = FormularioCerrarAusencia(request.POST)
    if form.is_valid():
        try:
            cerrar_por_ausencia(
                actor=request.user,
                folio_id=folio.pk,
                motivo=form.cleaned_data["motivo"],
            )
        except ValidationError as exc:
            _cargar_errores_validacion(form, exc)
            messages.error(request, "No se pudo cerrar el folio por ausencia.")
        else:
            messages.success(request, "Folio cerrado por ausencia correctamente.")
            return redirect("usuarios:recepcion_detalle_atencion", folio_id=folio.pk)
    else:
        messages.error(request, "Escribe el motivo de cierre por ausencia.")

    return render(
        request,
        "recepcion/detalle_atencion.html",
        _contexto_detalle_atencion(
            folio, form_cerrar_ausencia=form, abrir_modal="ausencia"
        ),
    )


DISPONIBILIDADES_FILTRO = frozenset({"todas", "disponible", "en_pausa", "sin_operadores"})
ETIQUETAS_DISPONIBILIDAD = {
    "disponible": ("Disponible", "estado estado-en-atencion"),
    "en_pausa": ("En pausa", "estado disponibilidad-en_pausa"),
    "sin_operadores": ("Sin operadores", "estado"),
}


@requiere_rol(Usuario.Rol.RECEPCION)
@require_GET
def status_oficinas(request):
    actualizado_en = timezone.localtime()
    filtro_q = request.GET.get("q", "").strip()
    filtro_disponibilidad = request.GET.get("disponibilidad", "todas").strip().lower()
    if filtro_disponibilidad not in DISPONIBILIDADES_FILTRO:
        filtro_disponibilidad = "todas"

    oficinas_activas = list(
        Oficina.objects.filter(activo=True).order_by(Lower("nombre"), "pk")
    )
    oficina_ids = [oficina.pk for oficina in oficinas_activas]

    operadores_por_oficina: dict[int, set[int]] = {oid: set() for oid in oficina_ids}
    todos_operador_ids: set[int] = set()

    if oficina_ids:
        for oid, op_id in AsignacionOperadorOficina.objects.filter(
            oficina_id__in=oficina_ids,
            activo=True,
            operador__rol=Usuario.Rol.OPERADOR,
            operador__is_active=True,
        ).values_list("oficina_id", "operador_id"):
            operadores_por_oficina[oid].add(op_id)
            todos_operador_ids.add(op_id)

    operadores_en_pausa = (
        set(
            PausaOperador.objects.filter(
                operador_id__in=todos_operador_ids,
                fin__isnull=True,
            ).values_list("operador_id", flat=True)
        )
        if todos_operador_ids
        else set()
    )

    operadores_ocupados = (
        set(
            Folio.objects.filter(
                operador_responsable_id__in=todos_operador_ids,
                estado__in=[Folio.Estado.LLAMADO, Folio.Estado.EN_ATENCION],
            ).values_list("operador_responsable_id", flat=True)
        )
        if todos_operador_ids
        else set()
    )

    folios_por_oficina = (
        {
            fila["oficina_id"]: fila
            for fila in Folio.objects.filter(
                oficina_id__in=oficina_ids,
                estado__in=[
                    Folio.Estado.EN_ESPERA,
                    Folio.Estado.LLAMADO,
                    Folio.Estado.EN_ATENCION,
                ],
            )
            .values("oficina_id")
            .annotate(
                en_espera=Count("id", filter=Q(estado=Folio.Estado.EN_ESPERA)),
                llamado=Count("id", filter=Q(estado=Folio.Estado.LLAMADO)),
                en_atencion=Count("id", filter=Q(estado=Folio.Estado.EN_ATENCION)),
                activos_atencion=Count(
                    "id",
                    filter=Q(estado__in=[Folio.Estado.LLAMADO, Folio.Estado.EN_ATENCION]),
                ),
            )
        }
        if oficina_ids
        else {}
    )

    todas_filas = []
    resumen = {
        "total_oficinas": len(oficinas_activas),
        "disponibles": 0,
        "en_pausa": 0,
        "sin_operadores": 0,
        "sin_disponibilidad": 0,
        "total_en_espera": 0,
    }

    for oficina in oficinas_activas:
        ops = operadores_por_oficina[oficina.pk]
        total_ops = len(ops)
        ops_pausa = sum(1 for op_id in ops if op_id in operadores_en_pausa)
        ops_atencion = sum(
            1 for op_id in ops if op_id not in operadores_en_pausa and op_id in operadores_ocupados
        )
        ops_disponibles = total_ops - ops_pausa - ops_atencion

        if total_ops == 0:
            estado_clave = "sin_operadores"
            resumen["sin_operadores"] += 1
            resumen["sin_disponibilidad"] += 1
        elif ops_pausa == total_ops:
            estado_clave = "en_pausa"
            resumen["en_pausa"] += 1
            resumen["sin_disponibilidad"] += 1
        else:
            estado_clave = "disponible"
            resumen["disponibles"] += 1

        etiqueta_estado, clase_estado = ETIQUETAS_DISPONIBILIDAD[estado_clave]
        metricas_folios = folios_por_oficina.get(oficina.pk, {})
        en_espera = metricas_folios.get("en_espera", 0)
        activos_atencion = metricas_folios.get("activos_atencion", 0)
        resumen["total_en_espera"] += en_espera

        todas_filas.append(
            {
                "oficina": oficina,
                "disponibilidad": estado_clave,
                "disponibilidad_label": etiqueta_estado,
                "disponibilidad_clase": clase_estado,
                "operadores_total": total_ops,
                "operadores_disponibles": ops_disponibles,
                "operadores_en_atencion": ops_atencion,
                "operadores_en_pausa": ops_pausa,
                "en_espera": en_espera,
                "en_atencion": activos_atencion,
            }
        )

    filas_filtradas = todas_filas
    if filtro_q:
        q_lower = filtro_q.lower()
        filas_filtradas = [
            fila for fila in filas_filtradas if q_lower in fila["oficina"].nombre.lower()
        ]
    if filtro_disponibilidad != "todas":
        filas_filtradas = [
            fila for fila in filas_filtradas if fila["disponibilidad"] == filtro_disponibilidad
        ]

    hay_filtros = bool(filtro_q or filtro_disponibilidad != "todas")

    return render(
        request,
        "recepcion/status.html",
        {
            "seccion": "status",
            "actualizado_en": actualizado_en,
            "resumen": resumen,
            "oficinas_status": filas_filtradas,
            "filtro_q": filtro_q,
            "filtro_disponibilidad": filtro_disponibilidad,
            "hay_filtros": hay_filtros,
            "url_actualizar": request.get_full_path(),
        },
    )
