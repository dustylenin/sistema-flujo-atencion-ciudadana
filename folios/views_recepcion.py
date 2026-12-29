"""Pantallas de seguimiento en modo consulta para el rol Recepción."""

from datetime import datetime, time, timedelta

from django.db.models import Count, Q, TextField
from django.db.models.functions import Cast
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from oficinas.models import Oficina
from tramites.models import Tramite
from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .models import EventoFolio, Folio

ESTADOS_VALIDOS = frozenset(Folio.Estado.values)
CLASES_ESTADO = {
    Folio.Estado.EN_ESPERA: "estado",
    Folio.Estado.LLAMADO: "estado estado-llamado",
    Folio.Estado.EN_ATENCION: "estado estado-en-atencion",
    Folio.Estado.FINALIZADO: "estado disponibilidad-libre",
    Folio.Estado.DENEGADO: "estado disponibilidad-en_pausa",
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
        cerrados=Count(
            "id",
            filter=Q(estado__in=[Folio.Estado.FINALIZADO, Folio.Estado.DENEGADO]),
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
    notas_atencion = []

    for evento in eventos:
        evento.estado_nuevo_display = _etiqueta_estado(evento.estado_nuevo)
        evento.estado_nuevo_clase = _clase_estado(evento.estado_nuevo)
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

        if isinstance(evento.datos_iniciales, dict):
            texto_nota = (
                evento.datos_iniciales.get("notas_resolucion")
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
    referencia_fin = evento_resolucion.fecha if evento_resolucion is not None else timezone.now()
    tiempo_transcurrido = _formatear_duracion(referencia_fin - folio.llegada_original)
    duracion_atencion = (
        _formatear_duracion(referencia_fin - folio.inicio_atencion)
        if folio.inicio_atencion is not None
        else None
    )

    return render(
        request,
        "recepcion/detalle_atencion.html",
        {
            "seccion": "atenciones",
            "folio": folio,
            "folio_codigo": codigo_folio(folio.pk),
            "estado_clase": _clase_estado(folio.estado),
            "registrado_por": registrado_por,
            "evento_resolucion": evento_resolucion,
            "tiempo_transcurrido": tiempo_transcurrido,
            "duracion_atencion": duracion_atencion,
            "notas_atencion": notas_atencion,
            "eventos": eventos,
        },
    )
