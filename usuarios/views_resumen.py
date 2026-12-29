"""Tablero de Resumen Operativo para el rol Administrador."""

from datetime import date, datetime, time, timedelta

from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Q
from django.db.models.functions import Lower
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from folios.models import EventoFolio, Folio, PausaOperador
from folios.presentacion import formatear_duracion
from oficinas.models import AsignacionOperadorOficina, Oficina
from tramites.models import Tramite

from .acceso import requiere_rol
from .models import Usuario


def _parsear_fecha_iso(valor: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(valor)
    except ValueError:
        return None


def _formatear_porcentaje(valor: float) -> str:
    redondeado = round(valor, 1)
    if redondeado.is_integer():
        return f"{int(redondeado)}%"
    return f"{redondeado:.1f}%"


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_GET
def administracion(request):
    hoy = timezone.localdate()
    tz_local = timezone.get_current_timezone()

    raw_desde = request.GET.get("desde", "").strip()
    raw_hasta = request.GET.get("hasta", "").strip()
    fecha_desde = _parsear_fecha_iso(raw_desde)
    fecha_hasta = _parsear_fecha_iso(raw_hasta)
    fecha_invalida = bool(
        (raw_desde and fecha_desde is None) or (raw_hasta and fecha_hasta is None)
    )
    fechas_invertidas = False

    if fecha_desde is None:
        fecha_desde = hoy
    if fecha_hasta is None:
        fecha_hasta = hoy
    if fecha_desde > fecha_hasta:
        fecha_desde, fecha_hasta = fecha_hasta, fecha_desde
        fechas_invertidas = True

    inicio_rango = timezone.make_aware(datetime.combine(fecha_desde, time.min), tz_local)
    fin_rango = timezone.make_aware(
        datetime.combine(fecha_hasta + timedelta(days=1), time.min), tz_local
    )

    filtro_oficina = request.GET.get("oficina", "").strip()
    oficina_id = None
    if filtro_oficina:
        try:
            oficina_id = int(filtro_oficina)
            filtro_oficina = str(oficina_id)
        except ValueError:
            filtro_oficina = ""

    # 1. Catálogo de oficinas (para select, conteo en vivo y desglose)
    oficinas_todas = list(Oficina.objects.all().order_by(Lower("nombre"), "pk"))
    oficinas_activas_count = sum(1 for of in oficinas_todas if of.activo)
    oficina_seleccionada = (
        next((of for of in oficinas_todas if of.pk == oficina_id), None)
        if oficina_id is not None
        else None
    )

    # 2. KPIs agregados de folios en el periodo (sin iterar folios en Python)
    folios_periodo_qs = Folio.objects.filter(
        llegada_original__gte=inicio_rango,
        llegada_original__lt=fin_rango,
    )
    if oficina_id is not None:
        folios_periodo_qs = folios_periodo_qs.filter(oficina_id=oficina_id)

    kpi_folios = folios_periodo_qs.aggregate(
        total=Count("id"),
        en_espera=Count("id", filter=Q(estado=Folio.Estado.EN_ESPERA)),
        llamado=Count("id", filter=Q(estado=Folio.Estado.LLAMADO)),
        en_atencion=Count("id", filter=Q(estado=Folio.Estado.EN_ATENCION)),
        finalizados=Count("id", filter=Q(estado=Folio.Estado.FINALIZADO)),
        denegados=Count("id", filter=Q(estado=Folio.Estado.DENEGADO)),
        ausentes=Count("id", filter=Q(estado=Folio.Estado.AUSENTE)),
        espera_promedio=Avg(
            ExpressionWrapper(
                F("inicio_atencion") - F("llegada_original"),
                output_field=DurationField(),
            ),
            filter=Q(inicio_atencion__isnull=False),
        ),
    )

    cerrados_total = (
        kpi_folios["finalizados"] + kpi_folios["denegados"] + kpi_folios["ausentes"]
    )
    tasa_finalizacion_num = (
        round((kpi_folios["finalizados"] / cerrados_total) * 100, 1)
        if cerrados_total > 0
        else 0.0
    )
    tasa_finalizacion = _formatear_porcentaje(tasa_finalizacion_num)
    espera_promedio_delta = kpi_folios["espera_promedio"]
    espera_promedio_texto = (
        formatear_duracion(espera_promedio_delta)
        if espera_promedio_delta is not None
        else "-"
    )

    # 3. Desglose de folios por oficina (1 consulta agregada)
    folios_por_oficina = {
        fila["oficina_id"]: fila
        for fila in folios_periodo_qs.values("oficina_id").annotate(
            registrados=Count("id"),
            en_espera=Count("id", filter=Q(estado=Folio.Estado.EN_ESPERA)),
            en_atencion=Count(
                "id",
                filter=Q(estado__in=[Folio.Estado.LLAMADO, Folio.Estado.EN_ATENCION]),
            ),
            finalizados=Count("id", filter=Q(estado=Folio.Estado.FINALIZADO)),
            denegados=Count("id", filter=Q(estado=Folio.Estado.DENEGADO)),
            ausentes=Count("id", filter=Q(estado=Folio.Estado.AUSENTE)),
        )
    }

    # 4. Incidencias (TRASLADO y CIERRE_AUSENCIA) en el periodo agrupadas por oficina
    incidencias_qs = EventoFolio.objects.filter(
        fecha__gte=inicio_rango,
        fecha__lt=fin_rango,
        operacion__in=[
            EventoFolio.Operacion.TRASLADO,
            EventoFolio.Operacion.CIERRE_AUSENCIA,
        ],
    )
    if oficina_id is not None:
        incidencias_qs = incidencias_qs.filter(oficina_contexto_id=oficina_id)

    incidencias_por_oficina = {
        fila["oficina_contexto_id"]: fila
        for fila in incidencias_qs.values("oficina_contexto_id").annotate(
            traslados=Count("id", filter=Q(operacion=EventoFolio.Operacion.TRASLADO)),
            cierres_ausencia=Count(
                "id", filter=Q(operacion=EventoFolio.Operacion.CIERRE_AUSENCIA)
            ),
        )
    }
    total_traslados = sum(f["traslados"] for f in incidencias_por_oficina.values())
    total_cierres_ausencia = sum(
        f["cierres_ausencia"] for f in incidencias_por_oficina.values()
    )

    # 5. Asignaciones activas de operadores activos por oficina (en vivo)
    asignaciones_qs = AsignacionOperadorOficina.objects.filter(
        activo=True,
        operador__rol=Usuario.Rol.OPERADOR,
        operador__is_active=True,
    )
    if oficina_id is not None:
        asignaciones_qs = asignaciones_qs.filter(oficina_id=oficina_id)

    operadores_por_oficina: dict[int, set[int]] = {}
    operadores_en_alcance: set[int] = set()
    for oid, op_id in asignaciones_qs.values_list("oficina_id", "operador_id"):
        operadores_por_oficina.setdefault(oid, set()).add(op_id)
        operadores_en_alcance.add(op_id)

    # 6. Pausas abiertas actualmente (en vivo)
    operadores_en_pausa_todos = set(
        PausaOperador.objects.filter(
            fin__isnull=True,
            operador__rol=Usuario.Rol.OPERADOR,
            operador__is_active=True,
        ).values_list("operador_id", flat=True)
    )
    pausas_abiertas_alcance = (
        len(operadores_en_pausa_todos & operadores_en_alcance)
        if oficina_id is not None
        else len(operadores_en_pausa_todos)
    )

    # 7. Total de pausas iniciadas en el periodo
    pausas_periodo_qs = PausaOperador.objects.filter(
        inicio__gte=inicio_rango,
        inicio__lt=fin_rango,
    )
    if oficina_id is not None:
        pausas_periodo_qs = pausas_periodo_qs.filter(
            Q(oficina_contexto_id=oficina_id) | Q(operador_id__in=operadores_en_alcance)
        )
    pausas_periodo_total = pausas_periodo_qs.count()

    # 8-9. Contadores globales en vivo de trámites activos y operadores activos
    tramites_activos_count = Tramite.objects.filter(activo=True, oficina__activo=True).count()
    operadores_activos_count = Usuario.objects.filter(
        rol=Usuario.Rol.OPERADOR, is_active=True
    ).count()

    # Construcción de la tabla de desglose por oficina
    if oficina_id is not None:
        oficinas_tabla = [oficina_seleccionada] if oficina_seleccionada is not None else []
    else:
        oficinas_tabla = [
            of
            for of in oficinas_todas
            if of.activo or of.pk in folios_por_oficina or of.pk in incidencias_por_oficina
        ]

    desglose_oficinas = []
    for oficina in oficinas_tabla:
        m_folios = folios_por_oficina.get(oficina.pk, {})
        m_inc = incidencias_por_oficina.get(oficina.pk, {})
        ops_of = operadores_por_oficina.get(oficina.pk, set())
        ops_pausa = sum(1 for op_id in ops_of if op_id in operadores_en_pausa_todos)
        desglose_oficinas.append(
            {
                "oficina": oficina,
                "registrados": m_folios.get("registrados", 0),
                "en_espera": m_folios.get("en_espera", 0),
                "en_atencion": m_folios.get("en_atencion", 0),
                "finalizados": m_folios.get("finalizados", 0),
                "denegados": m_folios.get("denegados", 0),
                "ausentes": m_folios.get("ausentes", 0),
                "traslados": m_inc.get("traslados", 0),
                "operadores_activos": len(ops_of),
                "operadores_en_pausa": ops_pausa,
            }
        )

    presets = {
        "hoy_desde": hoy.isoformat(),
        "hoy_hasta": hoy.isoformat(),
        "siete_desde": (hoy - timedelta(days=6)).isoformat(),
        "treinta_desde": (hoy - timedelta(days=29)).isoformat(),
    }
    hay_filtros = bool(
        oficina_id is not None or fecha_desde != hoy or fecha_hasta != hoy
    )

    kpis = {
        "total": kpi_folios["total"],
        "en_espera": kpi_folios["en_espera"],
        "llamado": kpi_folios["llamado"],
        "en_atencion": kpi_folios["en_atencion"],
        "en_curso": kpi_folios["llamado"] + kpi_folios["en_atencion"],
        "finalizados": kpi_folios["finalizados"],
        "denegados": kpi_folios["denegados"],
        "ausentes": kpi_folios["ausentes"],
        "cerrados": cerrados_total,
        "tasa_finalizacion": tasa_finalizacion,
        "tasa_finalizacion_num": tasa_finalizacion_num,
        "espera_promedio_delta": espera_promedio_delta,
        "espera_promedio_texto": espera_promedio_texto,
        "traslados": total_traslados,
        "cierres_ausencia": total_cierres_ausencia,
        "pausas_periodo": pausas_periodo_total,
        "pausas_abiertas": pausas_abiertas_alcance,
    }
    estado_vivo = {
        "oficinas_activas": oficinas_activas_count,
        "tramites_activos": tramites_activos_count,
        "operadores_activos": operadores_activos_count,
        "operadores_en_pausa": len(operadores_en_pausa_todos),
    }

    return render(
        request,
        "administracion/resumen.html",
        {
            "seccion": "resumen",
            "pagina": "resumen",
            "actualizado_en": timezone.localtime(),
            "fecha_desde": fecha_desde,
            "fecha_hasta": fecha_hasta,
            "filtro_desde": fecha_desde.isoformat(),
            "filtro_hasta": fecha_hasta.isoformat(),
            "filtro_oficina": filtro_oficina,
            "oficina_seleccionada": oficina_seleccionada,
            "oficinas_filtro": oficinas_todas,
            "fecha_invalida": fecha_invalida,
            "fechas_invertidas": fechas_invertidas,
            "hay_filtros": hay_filtros,
            "presets": presets,
            "kpis": kpis,
            "desglose_oficinas": desglose_oficinas,
            "estado_vivo": estado_vivo,
            "url_actualizar": request.get_full_path(),
        },
    )
