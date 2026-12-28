from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, router, transaction
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from usuarios.acceso import requiere_rol
from usuarios.models import Usuario

from .forms import FormularioEditarOficina, FormularioOficina
from .models import Oficina

ESTADOS_FILTRO = frozenset({"todos", "activa", "inactiva"})


def _leer_filtros(request):
    q = request.GET.get("q", "").strip()
    estado = request.GET.get("estado", "todos").strip().lower()
    if estado not in ESTADOS_FILTRO:
        estado = "todos"
    return q, estado


def _obtener_oficinas(*, q="", estado="todos"):
    qs = Oficina.objects.all()
    if q:
        qs = qs.filter(nombre__icontains=q)
    if estado == "activa":
        qs = qs.filter(activo=True)
    elif estado == "inactiva":
        qs = qs.filter(activo=False)
    return qs.order_by(Lower("nombre"), "pk")


def _contexto_oficinas(
    *,
    q="",
    estado="todos",
    form=None,
    form_editar=None,
    oficina_editando=None,
    abrir_modal_crear=False,
    abrir_modal_editar=False,
):
    return {
        "oficinas": _obtener_oficinas(q=q, estado=estado),
        "filtro_q": q,
        "filtro_estado": estado,
        "form": form if form is not None else FormularioOficina(),
        "form_editar": form_editar if form_editar is not None else FormularioEditarOficina(),
        "oficina_editando": oficina_editando,
        "abrir_modal_crear": abrir_modal_crear,
        "abrir_modal_editar": abrir_modal_editar,
        "seccion": "oficinas",
        "pagina": "oficinas",
    }


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
def gestion_oficinas(request):
    q, estado = _leer_filtros(request)

    if request.method == "POST":
        form = FormularioOficina(request.POST)
        if form.is_valid():
            nombre = form.cleaned_data["nombre"]
            activo = form.cleaned_data["activo"]
            using = router.db_for_write(Oficina)
            try:
                with transaction.atomic(using=using):
                    oficina = Oficina.objects.using(using).create(nombre=nombre, activo=activo)
                messages.success(request, f"Oficina «{oficina.nombre}» creada correctamente.")
                return redirect("oficinas:gestion_oficinas")
            except (IntegrityError, ValidationError):
                form.add_error(
                    "nombre",
                    "Ya existe una oficina con este nombre o los datos son inválidos.",
                )
                messages.error(request, "No se pudo crear la oficina. Revisa los datos ingresados.")
        else:
            messages.error(request, "Revisa los campos del formulario.")

        return render(
            request,
            "administracion/oficinas.html",
            _contexto_oficinas(
                q=q,
                estado=estado,
                form=form,
                abrir_modal_crear=True,
            ),
        )

    return render(
        request,
        "administracion/oficinas.html",
        _contexto_oficinas(q=q, estado=estado),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def editar_oficina(request, oficina_id):
    oficina = get_object_or_404(Oficina, pk=oficina_id)
    form_editar = FormularioEditarOficina(request.POST, oficina_id=oficina.pk)
    if form_editar.is_valid():
        nombre = form_editar.cleaned_data["nombre"]
        activo = form_editar.cleaned_data["activo"]
        using = router.db_for_write(Oficina)
        try:
            with transaction.atomic(using=using):
                oficina_db = Oficina.objects.using(using).select_for_update().get(pk=oficina.pk)
                oficina_db.nombre = nombre
                update_fields = ["nombre"]
                if activo is not None:
                    oficina_db.activo = activo
                    update_fields.append("activo")
                oficina_db.save(using=using, update_fields=update_fields)
            messages.success(request, f"Oficina «{oficina_db.nombre}» actualizada correctamente.")
            return redirect("oficinas:gestion_oficinas")
        except (IntegrityError, ValidationError):
            form_editar.add_error(
                "nombre",
                "Ya existe una oficina con este nombre o los datos son inválidos.",
            )
            messages.error(request, "No se pudo actualizar la oficina. Revisa los datos ingresados.")
    else:
        messages.error(request, "No se pudo actualizar la oficina. Revisa los campos del formulario.")

    return render(
        request,
        "administracion/oficinas.html",
        _contexto_oficinas(
            form_editar=form_editar,
            oficina_editando=oficina,
            abrir_modal_editar=True,
        ),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def cambiar_estado_oficina(request, oficina_id):
    oficina = get_object_or_404(Oficina, pk=oficina_id)
    using = router.db_for_write(Oficina)
    with transaction.atomic(using=using):
        oficina_db = Oficina.objects.using(using).select_for_update().get(pk=oficina.pk)
        nuevo_estado = not oficina_db.activo
        oficina_db.activo = nuevo_estado
        oficina_db.save(using=using, update_fields=["activo"])
    etiqueta = "activada" if nuevo_estado else "desactivada"
    messages.success(request, f"Oficina «{oficina_db.nombre}» {etiqueta} correctamente.")
    return redirect("oficinas:gestion_oficinas")
