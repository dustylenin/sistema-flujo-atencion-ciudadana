"""Utilidades compartidas de presentación para folios, notas e historial de eventos."""

from datetime import timedelta

from .models import EventoFolio, Folio

ESTADOS_CERRADOS = frozenset({
    Folio.Estado.FINALIZADO,
    Folio.Estado.DENEGADO,
    Folio.Estado.AUSENTE,
})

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


def clase_estado(estado: str) -> str:
    return CLASES_ESTADO.get(estado, "estado")


def etiqueta_estado(estado: str | None) -> str:
    if not estado:
        return "-"
    try:
        return Folio.Estado(estado).label
    except ValueError:
        return estado


def formatear_duracion(delta: timedelta) -> str:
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


def resumen_evento(evento) -> list[str]:
    """Formatea detalles legibles de un EventoFolio para las vistas de historial."""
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
    elif evento.operacion == EventoFolio.Operacion.REASIGNACION_ADMIN:
        modo = datos.get("modo")
        op_ant = (
            datos.get("operador_anterior_nombre")
            or datos.get("operador_anterior_username")
            or "Sin operador"
        )
        if modo == "cola":
            lineas.append(f"Devuelto a cola en espera (responsable anterior: {op_ant})")
        elif modo == "operador":
            op_nuevo = (
                datos.get("operador_nuevo_nombre")
                or datos.get("operador_nuevo_username")
                or "-"
            )
            lineas.append(f"Reasignado: {op_ant} → {op_nuevo}")
        motivo = datos.get("motivo")
        if motivo:
            lineas.append(f"Motivo: {motivo}")
    elif evento.operacion == EventoFolio.Operacion.RESTAURACION_ADMIN:
        est_ant = etiqueta_estado(datos.get("estado_anterior") or evento.estado_anterior)
        lineas.append(f"Restaurado desde {est_ant} a En espera")
        motivo = datos.get("motivo")
        if motivo:
            lineas.append(f"Motivo: {motivo}")
    return lineas


def construir_historial_y_notas(folio):
    """Carga eventos del folio en una sola consulta y extrae notas e hitos clave."""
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
        evento.estado_nuevo_display = etiqueta_estado(evento.estado_nuevo)
        evento.estado_nuevo_clase = clase_estado(evento.estado_nuevo)
        evento.detalles_historial = resumen_evento(evento)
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

    return eventos, notas_atencion, evento_creacion, evento_resolucion, evento_cierre
