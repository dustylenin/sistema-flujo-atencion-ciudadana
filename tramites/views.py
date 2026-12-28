from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, router, transaction
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from oficinas.models import Oficina
from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .forms import FormularioEditarTramite, FormularioTramite
from .models import Tramite

ESTADOS_FILTRO = frozenset({"todos", "activo", "inactivo"})


def _leer_filtros(request):
    q = request.GET.get("q", "").strip()
    estado = request.GET.get("estado", "todos").strip().lower()
    if estado not in ESTADOS_FILTRO:
        estado = "todos"
    oficina_raw = request.GET.get("oficina", "").strip()
    oficina_id = ""
    if oficina_raw:
        try:
            oficina_id = str(int(oficina_raw))
        except ValueError:
            oficina_id = ""
    return q, estado, oficina_id


def _obtener_tramites(*, q="", estado="todos", oficina_id=""):
    qs = Tramite.objects.select_related("oficina").all()
    if q:
        qs = qs.filter(nombre__icontains=q)
    if estado == "activo":
        qs = qs.filter(activo=True)
    elif estado == "inactivo":
        qs = qs.filter(activo=False)
    if oficina_id:
        qs = qs.filter(oficina_id=int(oficina_id))
    return qs.order_by(Lower("nombre"), "pk")


def _contexto_tramites(
    *,
    q="",
    estado="todos",
    oficina_id="",
    form=None,
    form_editar=None,
    tramite_editando=None,
    abrir_modal_crear=False,
    abrir_modal_editar=False,
):
    oficinas_activas = Oficina.objects.filter(activo=True).order_by(Lower("nombre"), "pk")
    oficinas_filtro = Oficina.objects.all().order_by(Lower("nombre"), "pk")
    return {
        "tramites": _obtener_tramites(q=q, estado=estado, oficina_id=oficina_id),
        "oficinas": oficinas_activas,
        "oficinas_disponibles": oficinas_activas,
        "oficinas_filtro": oficinas_filtro,
        "filtro_q": q,
        "filtro_estado": estado,
        "filtro_oficina": oficina_id,
        "form": form if form is not None else FormularioTramite(),
        "form_editar": form_editar if form_editar is not None else FormularioEditarTramite(),
        "tramite_editando": tramite_editando,
        "abrir_modal_crear": abrir_modal_crear,
        "abrir_modal_editar": abrir_modal_editar,
        "seccion": "tramites",
        "pagina": "tramites",
    }


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
def gestion_tramites(request):
    q, estado, oficina_id = _leer_filtros(request)

    if request.method == "POST":
        form = FormularioTramite(request.POST)
        if form.is_valid():
            nombre = form.cleaned_data["nombre"]
            oficina = form.cleaned_data["oficina_id"]
            activo = form.cleaned_data["activo"]
            using = router.db_for_write(Tramite)
            try:
                with transaction.atomic(using=using):
                    tramite = Tramite.objects.using(using).create(
                        nombre=nombre,
                        oficina=oficina,
                        activo=activo,
                    )
                messages.success(request, f"Trámite «{tramite.nombre}» creado correctamente.")
                return redirect("tramites:gestion_tramites")
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for field, errs in exc.message_dict.items():
                        form.add_error(field if field in form.fields else None, errs)
                elif hasattr(exc, "messages"):
                    for msg in exc.messages:
                        form.add_error("nombre", msg)
                else:
                    form.add_error("nombre", str(exc))
                messages.error(request, "No se pudo crear el trámite. Revisa los datos ingresados.")
            except IntegrityError:
                form.add_error(
                    "nombre",
                    "Ya existe un trámite con este nombre en la oficina seleccionada.",
                )
                messages.error(
                    request,
                    "No se pudo crear el trámite. Ya existe en la oficina seleccionada.",
                )
        else:
            messages.error(request, "Revisa los campos del formulario.")

        return render(
            request,
            "administracion/tramites.html",
            _contexto_tramites(
                q=q,
                estado=estado,
                oficina_id=oficina_id,
                form=form,
                abrir_modal_crear=True,
            ),
        )

    return render(
        request,
        "administracion/tramites.html",
        _contexto_tramites(q=q, estado=estado, oficina_id=oficina_id),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def editar_tramite(request, tramite_id):
    tramite = get_object_or_404(Tramite.objects.select_related("oficina"), pk=tramite_id)
    form_editar = FormularioEditarTramite(request.POST, tramite=tramite)
    if form_editar.is_valid():
        nombre = form_editar.cleaned_data["nombre"]
        activo = form_editar.cleaned_data["activo"]
        using = router.db_for_write(Tramite)
        try:
            with transaction.atomic(using=using):
                tramite_db = Tramite.objects.using(using).select_for_update().get(pk=tramite.pk)
                tramite_db.nombre = nombre
                update_fields = ["nombre"]
                if activo is not None:
                    tramite_db.activo = activo
                    update_fields.append("activo")
                tramite_db.save(using=using, update_fields=update_fields)
            messages.success(request, f"Trámite «{tramite_db.nombre}» actualizado correctamente.")
            return redirect("tramites:gestion_tramites")
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for field, errs in exc.message_dict.items():
                    form_editar.add_error(field if field in form_editar.fields else None, errs)
            elif hasattr(exc, "messages"):
                for msg in exc.messages:
                    form_editar.add_error(None, msg)
            else:
                form_editar.add_error(None, str(exc))
            messages.error(request, "No se pudo actualizar el trámite. Revisa los datos ingresados.")
        except IntegrityError:
            form_editar.add_error(
                "nombre",
                "Ya existe un trámite con este nombre en la oficina responsable.",
            )
            messages.error(
                request,
                "No se pudo actualizar el trámite. Ya existe en la oficina responsable.",
            )
    else:
        messages.error(request, "No se pudo actualizar el trámite. Revisa los campos del formulario.")

    return render(
        request,
        "administracion/tramites.html",
        _contexto_tramites(
            form_editar=form_editar,
            tramite_editando=tramite,
            abrir_modal_editar=True,
        ),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def cambiar_estado_tramite(request, tramite_id):
    tramite = get_object_or_404(Tramite, pk=tramite_id)
    using = router.db_for_write(Tramite)
    with transaction.atomic(using=using):
        tramite_db = Tramite.objects.using(using).select_for_update().get(pk=tramite.pk)
        nuevo_estado = not tramite_db.activo
        tramite_db.activo = nuevo_estado
        tramite_db.save(using=using, update_fields=["activo"])
    etiqueta = "activado" if nuevo_estado else "desactivado"
    messages.success(request, f"Trámite «{tramite_db.nombre}» {etiqueta} correctamente.")
    return redirect("tramites:gestion_tramites")
