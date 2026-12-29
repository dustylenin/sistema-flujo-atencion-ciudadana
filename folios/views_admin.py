"""Vistas administrativas de Historial e Incidencias e intervenciones sobre folios."""

from datetime import date, datetime, time, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, TextField
from django.db.models.functions import Cast, Coalesce, Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from oficinas.models import Oficina
from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .forms_admin import FormularioReasignarAdmin, FormularioRestaurarAdmin
from .models import EventoFolio, Folio
from .presentacion import (
    ESTADOS_CERRADOS,
    clase_estado,
    codigo_folio,
    construir_historial_y_notas,
    formatear_duracion,
)
from .services_admin_folios import (
    ESTADOS_REASIGNABLES,
    reasignar_folio_admin,
    restaurar_folio_admin,
)

TABS_ADMIN_HISTORIAL = frozenset({"todos", "incidencias"})
ESTADOS_VALIDOS = frozenset(Folio.Estado.values)
EVENTOS_INCIDENCIA = [
    EventoFolio.Operacion.TRASLADO,
    EventoFolio.Operacion.CIERRE_AUSENCIA,
    EventoFolio.Operacion.REASIGNACION_ADMIN,
    EventoFolio.Operacion.RESTAURACION_ADMIN,
]
DIAS_RANGO_DEFAULT = 7
FOLIOS_POR_PAGINA = 25


def _parsear_fecha_iso(valor: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor)
    except ValueError:
        return None


def _operadores_elegibles_para_folio(folio):
    """Operadores activos con asignación activa en la oficina y sin folio actual."""
    folios_activos_op = Folio.objects.filter(
        operador_responsable_id=OuterRef("pk"),
        estado__in=[Folio.Estado.LLAMADO, Folio.Estado.EN_ATENCION],
    )
    qs = (
        Usuario.objects.filter(
            rol=Usuario.Rol.OPERADOR,
            is_active=True,
            asignaciones_oficinas__oficina_id=folio.oficina_id,
            asignaciones_oficinas__activo=True,
        )
        .annotate(tiene_folio_activo=Exists(folios_activos_op))
        .filter(tiene_folio_activo=False)
        .distinct()
        .order_by(Lower("first_name"), "username")
    )
    if folio.operador_responsable_id is not None:
        qs = qs.exclude(pk=folio.operador_responsable_id)
    return qs


def _cargar_errores_validacion(form, exc: ValidationError):
    if hasattr(exc, "message_dict"):
        for campo, errores in exc.message_dict.items():
            destino = campo if campo in form.fields else None
            for mensaje in errores:
                form.add_error(destino, mensaje)
    else:
        for mensaje in exc.messages:
            form.add_error(None, mensaje)


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_GET
def historial_admin(request):
    hoy = timezone.localdate()
    tz_local = timezone.get_current_timezone()
    fecha_desde_default = hoy - timedelta(days=DIAS_RANGO_DEFAULT - 1)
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

    tab = request.GET.get("tab", "todos").strip().lower()
    if tab not in TABS_ADMIN_HISTORIAL:
        tab = "todos"

    filtro_q = request.GET.get("q", "").strip()
    filtro_estado = request.GET.get("estado", "todos").strip().upper()
    if filtro_estado not in ESTADOS_VALIDOS:
        filtro_estado = "todos"

    filtro_oficina = request.GET.get("oficina", "").strip()
    oficina_id = None
    if filtro_oficina:
        try:
            oficina_id = int(filtro_oficina)
            filtro_oficina = str(oficina_id)
        except ValueError:
            filtro_oficina = ""

    oficinas_filtro = list(Oficina.objects.all().order_by(Lower("nombre"), "pk"))

    ultimo_evento_qs = EventoFolio.objects.filter(folio_id=OuterRef("pk")).order_by("-fecha", "-pk")
    evento_incidencia_qs = EventoFolio.objects.filter(
        folio_id=OuterRef("pk"),
        operacion__in=EVENTOS_INCIDENCIA,
    )

    qs_base = Folio.objects.annotate(
        tiene_evento_incidencia=Exists(evento_incidencia_qs),
        ultimo_evento_fecha=Coalesce(
            Subquery(ultimo_evento_qs.values("fecha")[:1]),
            F("llegada_original"),
        ),
    ).filter(
        ultimo_evento_fecha__gte=inicio_rango,
        ultimo_evento_fecha__lt=fin_rango,
    )

    filtro_incidencia_q = (
        Q(tiene_evento_incidencia=True)
        | Q(estado__in=[Folio.Estado.DENEGADO, Folio.Estado.AUSENTE])
        | Q(
            estado__in=[Folio.Estado.LLAMADO, Folio.Estado.EN_ATENCION],
            operador_responsable__is_active=False,
        )
    )

    resumen = qs_base.aggregate(
        total=Count("id"),
        incidencias=Count("id", filter=filtro_incidencia_q),
        operadores_inactivos=Count(
            "id",
            filter=Q(
                estado__in=[Folio.Estado.LLAMADO, Folio.Estado.EN_ATENCION],
                operador_responsable__is_active=False,
            ),
        ),
        cerrados=Count("id", filter=Q(estado__in=ESTADOS_CERRADOS)),
    )

    qs = qs_base.select_related("oficina", "tramite", "operador_responsable")
    if tab == "incidencias":
        qs = qs.filter(filtro_incidencia_q)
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

    qs = qs.order_by("-ultimo_evento_fecha", "-llegada_original", "-id")

    paginator = Paginator(qs, FOLIOS_POR_PAGINA)
    page_obj = paginator.get_page(request.GET.get("page"))
    for folio in page_obj.object_list:
        folio.codigo = codigo_folio(folio.pk)
        folio.estado_clase = clase_estado(folio.estado)
        folio.alerta_operador_inactivo = bool(
            folio.estado in ESTADOS_REASIGNABLES
            and folio.operador_responsable is not None
            and not folio.operador_responsable.is_active
        )
        folio.es_incidencia = bool(
            folio.tiene_evento_incidencia
            or folio.estado in {Folio.Estado.DENEGADO, Folio.Estado.AUSENTE}
            or folio.alerta_operador_inactivo
        )

    params_paginacion = request.GET.copy()
    params_paginacion.pop("page", None)
    querystring_paginacion = params_paginacion.urlencode()

    hay_filtros = bool(
        filtro_q
        or filtro_oficina
        or filtro_estado != "todos"
        or fecha_desde != fecha_desde_default
        or fecha_hasta != fecha_hasta_default
    )

    return render(
        request,
        "administracion/historial.html",
        {
            "seccion": "historial",
            "pagina": "historial",
            "tab": tab,
            "page_obj": page_obj,
            "folios": page_obj.object_list,
            "resumen": resumen,
            "oficinas_filtro": oficinas_filtro,
            "estados": Folio.Estado.choices,
            "filtro_q": filtro_q,
            "filtro_oficina": filtro_oficina,
            "filtro_estado": filtro_estado,
            "filtro_desde": fecha_desde.isoformat(),
            "filtro_hasta": fecha_hasta.isoformat(),
            "fecha_desde": fecha_desde,
            "fecha_hasta": fecha_hasta,
            "fecha_invalida": fecha_invalida,
            "fechas_invertidas": fechas_invertidas,
            "hay_filtros": hay_filtros,
            "querystring_paginacion": querystring_paginacion,
            "url_actualizar": request.get_full_path(),
        },
    )


def _contexto_detalle_admin(
    folio,
    *,
    form_reasignar=None,
    form_restaurar=None,
    abrir_modal="",
):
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

    puede_reasignar = folio.estado in ESTADOS_REASIGNABLES
    puede_restaurar = folio.estado in ESTADOS_CERRADOS
    alerta_operador_inactivo = bool(
        puede_reasignar
        and folio.operador_responsable is not None
        and not folio.operador_responsable.is_active
    )

    operadores_elegibles = (
        list(_operadores_elegibles_para_folio(folio)) if puede_reasignar else []
    )
    if puede_reasignar and form_reasignar is None:
        form_reasignar = FormularioReasignarAdmin(
            operadores_queryset=_operadores_elegibles_para_folio(folio)
        )
    if puede_restaurar and form_restaurar is None:
        form_restaurar = FormularioRestaurarAdmin()

    return {
        "seccion": "historial",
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
        "puede_reasignar": puede_reasignar,
        "puede_restaurar": puede_restaurar,
        "alerta_operador_inactivo": alerta_operador_inactivo,
        "operadores_elegibles": operadores_elegibles,
        "oficina_y_tramite_activos": bool(folio.oficina.activo and folio.tramite.activo),
        "form_reasignar": form_reasignar,
        "form_restaurar": form_restaurar,
        "abrir_modal": abrir_modal,
    }


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_GET
def detalle_historial_admin(request, folio_id):
    folio = get_object_or_404(
        Folio.objects.select_related("oficina", "tramite", "operador_responsable", "registrado_por"),
        pk=folio_id,
    )
    return render(
        request,
        "administracion/detalle_historial.html",
        _contexto_detalle_admin(folio),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def reasignar_folio_admin_view(request, folio_id):
    folio = get_object_or_404(
        Folio.objects.select_related("oficina", "tramite", "operador_responsable", "registrado_por"),
        pk=folio_id,
    )
    operadores_qs = _operadores_elegibles_para_folio(folio)
    form = FormularioReasignarAdmin(request.POST, operadores_queryset=operadores_qs)
    if form.is_valid():
        datos = form.cleaned_data
        op_destino = datos.get("operador_destino")
        try:
            res = reasignar_folio_admin(
                actor=request.user,
                folio_id=folio.pk,
                destino=datos["destino"],
                operador_destino_id=op_destino.pk if op_destino is not None else None,
                motivo=datos["motivo"],
            )
        except ValidationError as exc:
            _cargar_errores_validacion(form, exc)
            messages.error(request, "No se pudo reasignar el folio.")
        else:
            if res.destino == "cola":
                messages.success(
                    request,
                    "Folio devuelto a la cola en espera conservando su llegada original.",
                )
            else:
                messages.success(
                    request,
                    "Folio reasignado correctamente al nuevo operador.",
                )
            return redirect("usuarios:admin_detalle_historial", folio_id=folio.pk)
    else:
        messages.error(request, "Revisa los datos de la reasignación.")

    return render(
        request,
        "administracion/detalle_historial.html",
        _contexto_detalle_admin(folio, form_reasignar=form, abrir_modal="reasignar"),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def restaurar_folio_admin_view(request, folio_id):
    folio = get_object_or_404(
        Folio.objects.select_related("oficina", "tramite", "operador_responsable", "registrado_por"),
        pk=folio_id,
    )
    form = FormularioRestaurarAdmin(request.POST)
    if form.is_valid():
        try:
            restaurar_folio_admin(
                actor=request.user,
                folio_id=folio.pk,
                motivo=form.cleaned_data["motivo"],
            )
        except ValidationError as exc:
            _cargar_errores_validacion(form, exc)
            messages.error(request, "No se pudo restaurar el folio.")
        else:
            messages.success(
                request,
                "Folio restaurado a la cola en espera conservando su llegada original.",
            )
            return redirect("usuarios:admin_detalle_historial", folio_id=folio.pk)
    else:
        messages.error(request, "Escribe el motivo de la restauración.")

    return render(
        request,
        "administracion/detalle_historial.html",
        _contexto_detalle_admin(folio, form_restaurar=form, abrir_modal="restaurar"),
    )
