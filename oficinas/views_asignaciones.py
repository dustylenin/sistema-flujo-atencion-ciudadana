from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q
from django.db.models.functions import Lower
from django.shortcuts import redirect, render

from tramites.models import Tramite
from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .forms import FormularioAsignacionOperador
from .models import AsignacionOperadorOficina, EventoAsignacion, Oficina
from .services import sincronizar_asignaciones_operador

ESTADOS_FILTRO = frozenset({"todos", "activo", "desactivado"})


def _obtener_operadores(*, q="", estado="todos"):
    qs = Usuario.objects.filter(rol=Usuario.Rol.OPERADOR)
    if q:
        qs = qs.filter(Q(first_name__icontains=q) | Q(username__icontains=q))
    if estado == "activo":
        qs = qs.filter(is_active=True)
    elif estado == "desactivado":
        qs = qs.filter(is_active=False)

    operadores = list(
        qs.order_by(Lower("first_name"), Lower("username"), "pk").prefetch_related(
            Prefetch(
                "asignaciones_oficinas",
                queryset=AsignacionOperadorOficina.objects.filter(activo=True)
                .select_related("oficina")
                .order_by("oficina__nombre"),
                to_attr="asignaciones_activas",
            ),
            Prefetch(
                "asignaciones_oficinas",
                queryset=AsignacionOperadorOficina.objects.select_related("oficina")
                .prefetch_related(
                    Prefetch(
                        "eventos",
                        queryset=EventoAsignacion.objects.select_related("actor").order_by(
                            "-fecha", "-pk"
                        ),
                        to_attr="eventos_ordenados",
                    )
                )
                .order_by("oficina__nombre"),
                to_attr="todas_asignaciones",
            ),
        )
    )

    for operador in operadores:
        operador.oficinas_activas_ids = [
            asignacion.oficina_id for asignacion in operador.asignaciones_activas
        ]
        operador.oficinas_activas_ids_csv = ",".join(
            str(oficina_id) for oficina_id in operador.oficinas_activas_ids
        )
        ultimo_evento = None
        for asignacion in operador.todas_asignaciones:
            if asignacion.eventos_ordenados:
                candidato = asignacion.eventos_ordenados[0]
                if ultimo_evento is None or (candidato.fecha, candidato.pk) > (
                    ultimo_evento.fecha,
                    ultimo_evento.pk,
                ):
                    ultimo_evento = candidato
        operador.ultimo_evento = ultimo_evento

    return operadores


def _obtener_oficinas_activas():
    return list(
        Oficina.objects.filter(activo=True)
        .prefetch_related(
            Prefetch(
                "tramites",
                queryset=Tramite.objects.filter(activo=True).order_by("nombre"),
                to_attr="tramites_activos",
            )
        )
        .order_by("nombre")
    )


def _obtener_operadores_activos():
    return list(
        Usuario.objects.filter(rol=Usuario.Rol.OPERADOR, is_active=True)
        .prefetch_related(
            Prefetch(
                "asignaciones_oficinas",
                queryset=AsignacionOperadorOficina.objects.filter(activo=True)
                .select_related("oficina")
                .order_by("oficina__nombre"),
                to_attr="asignaciones_activas",
            )
        )
        .order_by(Lower("first_name"), Lower("username"), "pk")
    )


def _construir_contexto(
    *,
    q="",
    estado="todos",
    form=None,
    abrir_modal=False,
    operador_seleccionado_id="",
    oficinas_seleccionadas_ids=None,
):
    operadores_activos = _obtener_operadores_activos()
    asignaciones_por_operador = {
        str(operador.pk): [asig.oficina_id for asig in operador.asignaciones_activas]
        for operador in operadores_activos
    }
    return {
        "operadores": _obtener_operadores(q=q, estado=estado),
        "operadores_activos": operadores_activos,
        "oficinas_activas": _obtener_oficinas_activas(),
        "asignaciones_por_operador": asignaciones_por_operador,
        "filtro_q": q,
        "filtro_estado": estado,
        "form": form if form is not None else FormularioAsignacionOperador(),
        "abrir_modal": abrir_modal,
        "operador_seleccionado_id": str(operador_seleccionado_id or ""),
        "oficinas_seleccionadas_ids": set(oficinas_seleccionadas_ids or ()),
        "seccion": "asignaciones",
        "pagina": "asignaciones",
    }


def _mensaje_resumen_sincronizacion(operador, resultado):
    nombre = operador.first_name or operador.username
    if not resultado.hubo_cambios:
        return f"No hubo cambios en las asignaciones de «{nombre}»."
    detalles = []
    if resultado.creadas:
        detalles.append(f"{len(resultado.creadas)} creada(s)")
    if resultado.reactivadas:
        detalles.append(f"{len(resultado.reactivadas)} reactivada(s)")
    if resultado.desactivadas:
        detalles.append(f"{len(resultado.desactivadas)} desactivada(s)")
    return f"Asignaciones actualizadas para «{nombre}»: {', '.join(detalles)}."


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
def gestion_asignaciones(request):
    q = request.GET.get("q", "").strip()
    estado = request.GET.get("estado", "todos").strip().lower()
    if estado not in ESTADOS_FILTRO:
        estado = "todos"

    if request.method == "POST":
        form = FormularioAsignacionOperador(request.POST)
        operador_seleccionado_id = request.POST.get("operador_id", "").strip()
        oficinas_seleccionadas_ids = request.POST.getlist("oficinas") or request.POST.getlist(
            "oficina_ids"
        )
        if form.is_valid():
            operador = form.cleaned_data["operador_id"]
            oficina_ids = [oficina.pk for oficina in form.cleaned_data["oficinas"]]
            try:
                resultado = sincronizar_asignaciones_operador(
                    actor=request.user,
                    operador_id=operador.pk,
                    oficina_ids=oficina_ids,
                )
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for field, errs in exc.message_dict.items():
                        destino = (
                            "operador_id"
                            if field == "operador"
                            else field
                            if field in form.fields
                            else None
                        )
                        form.add_error(destino, errs)
                elif hasattr(exc, "messages"):
                    for msg in exc.messages:
                        form.add_error(None, msg)
                else:
                    form.add_error(None, str(exc))
                messages.error(
                    request,
                    "No se pudieron actualizar las asignaciones. Revisa los datos seleccionados.",
                )
            else:
                messages.success(request, _mensaje_resumen_sincronizacion(operador, resultado))
                return redirect("usuarios:gestion_asignaciones")
        else:
            messages.error(
                request,
                "No se pudieron guardar las asignaciones. Revisa los campos seleccionados.",
            )

        return render(
            request,
            "administracion/asignaciones.html",
            _construir_contexto(
                q=q,
                estado=estado,
                form=form,
                abrir_modal=True,
                operador_seleccionado_id=operador_seleccionado_id,
                oficinas_seleccionadas_ids=oficinas_seleccionadas_ids,
            ),
        )

    return render(
        request,
        "administracion/asignaciones.html",
        _construir_contexto(q=q, estado=estado),
    )
