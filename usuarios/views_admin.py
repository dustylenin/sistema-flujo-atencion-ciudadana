from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.core.exceptions import ValidationError
from django.db import IntegrityError, router, transaction
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from oficinas.models import AsignacionOperadorOficina

from .acceso import requiere_rol
from .forms import (
    FormularioCambiarPasswordAdmin,
    FormularioEditarUsuarioAdmin,
    FormularioUsuarioAdmin,
)
from .models import Usuario

ESTADOS_FILTRO = frozenset({"todos", "activo", "inactivo"})
ROLES_FILTRO = frozenset(Usuario.Rol.values)


def _leer_filtros(request):
    q = request.GET.get("q", "").strip()
    rol_raw = request.GET.get("rol", "todos").strip().upper()
    rol = rol_raw if rol_raw in ROLES_FILTRO else "todos"
    estado = request.GET.get("estado", "todos").strip().lower()
    if estado not in ESTADOS_FILTRO:
        estado = "todos"
    return q, rol, estado


def _obtener_usuarios(*, q="", rol="todos", estado="todos"):
    qs = Usuario.objects.all()
    if q:
        qs = qs.filter(Q(first_name__icontains=q) | Q(username__icontains=q))
    if rol in ROLES_FILTRO:
        qs = qs.filter(rol=rol)
    if estado == "activo":
        qs = qs.filter(is_active=True)
    elif estado == "inactivo":
        qs = qs.filter(is_active=False)
    return qs.order_by("first_name", "username").prefetch_related(
        Prefetch(
            "asignaciones_oficinas",
            queryset=AsignacionOperadorOficina.objects.filter(activo=True).select_related("oficina"),
            to_attr="asignaciones_activas",
        )
    )


def _contexto_usuarios(
    *,
    q="",
    rol="todos",
    estado="todos",
    form=None,
    form_editar=None,
    form_password=None,
    usuario_editando=None,
    usuario_password=None,
    abrir_modal_crear=False,
    abrir_modal_editar=False,
    abrir_modal_password=False,
):
    return {
        "usuarios": _obtener_usuarios(q=q, rol=rol, estado=estado),
        "roles": Usuario.Rol.choices,
        "filtro_q": q,
        "filtro_rol": rol,
        "filtro_estado": estado,
        "form": form if form is not None else FormularioUsuarioAdmin(),
        "form_editar": form_editar if form_editar is not None else FormularioEditarUsuarioAdmin(),
        "form_password": form_password if form_password is not None else FormularioCambiarPasswordAdmin(),
        "usuario_editando": usuario_editando,
        "usuario_password": usuario_password,
        "abrir_modal_crear": abrir_modal_crear,
        "abrir_modal_editar": abrir_modal_editar,
        "abrir_modal_password": abrir_modal_password,
        "seccion": "usuarios",
        "pagina": "usuarios",
    }


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
def gestion_usuarios(request):
    q, rol_filtro, estado_filtro = _leer_filtros(request)

    if request.method == "POST":
        form = FormularioUsuarioAdmin(request.POST)
        if form.is_valid():
            first_name = form.cleaned_data["first_name"]
            username = form.cleaned_data["username"]
            rol = form.cleaned_data["rol"]
            is_active = form.cleaned_data["is_active"]
            password = form.cleaned_data["password"]
            using = router.db_for_write(Usuario)
            try:
                with transaction.atomic(using=using):
                    nuevo_usuario = Usuario.objects.create_user(
                        username=username,
                        password=password,
                        first_name=first_name,
                        rol=rol,
                        is_active=is_active,
                    )
                messages.success(
                    request,
                    f"Usuario «{nuevo_usuario.username}» creado correctamente.",
                )
                return redirect("usuarios:gestion_usuarios")
            except IntegrityError:
                form.add_error(
                    "username",
                    "Ya existe un usuario registrado con esta cuenta.",
                )
                messages.error(
                    request,
                    "No se pudo crear el usuario: la cuenta de usuario ya existe.",
                )
            except ValidationError as exc:
                if hasattr(exc, "message_dict"):
                    for field, errs in exc.message_dict.items():
                        form.add_error(field if field in form.fields else None, errs)
                elif hasattr(exc, "messages"):
                    for msg in exc.messages:
                        form.add_error(None, msg)
                else:
                    form.add_error(None, str(exc))
                messages.error(
                    request,
                    "No se pudo crear el usuario. Revisa los datos ingresados.",
                )
        else:
            if "password_confirm" in form.errors:
                messages.error(
                    request,
                    "Las contraseñas no coinciden. Revisa los campos del formulario.",
                )
            else:
                messages.error(request, "Revisa los campos del formulario.")

        return render(
            request,
            "administracion/usuarios.html",
            _contexto_usuarios(
                q=q,
                rol=rol_filtro,
                estado=estado_filtro,
                form=form,
                abrir_modal_crear=True,
            ),
        )

    return render(
        request,
        "administracion/usuarios.html",
        _contexto_usuarios(q=q, rol=rol_filtro, estado=estado_filtro),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def editar_usuario(request, usuario_id):
    usuario = get_object_or_404(Usuario, pk=usuario_id)
    form_editar = FormularioEditarUsuarioAdmin(
        request.POST,
        usuario=usuario,
        actor=request.user,
    )
    if form_editar.is_valid():
        first_name = form_editar.cleaned_data["first_name"]
        username = form_editar.cleaned_data["username"]
        nuevo_rol = form_editar.cleaned_data["rol"]
        nuevo_is_active = form_editar.cleaned_data["is_active"]
        using = router.db_for_write(Usuario)
        try:
            with transaction.atomic(using=using):
                usuario_db = Usuario.objects.using(using).select_for_update().get(pk=usuario.pk)
                if usuario_db.pk == request.user.pk:
                    if nuevo_rol != Usuario.Rol.ADMINISTRADOR:
                        raise ValidationError(
                            {"rol": "No puedes cambiar tu propio rol fuera de Administrador."}
                        )
                    if nuevo_is_active is False:
                        raise ValidationError(
                            {"is_active": "No puedes desactivar tu propia cuenta de administrador."}
                        )
                if usuario_db.rol == Usuario.Rol.OPERADOR and nuevo_rol != Usuario.Rol.OPERADOR:
                    raise ValidationError(
                        {"rol": "Salir de OPERADOR está bloqueado hasta verificar folios reales."}
                    )

                usuario_db.first_name = first_name
                usuario_db.username = username
                usuario_db.rol = nuevo_rol
                update_fields = ["first_name", "username", "rol"]
                if nuevo_is_active is not None:
                    usuario_db.is_active = nuevo_is_active
                    update_fields.append("is_active")
                usuario_db.save(using=using, update_fields=update_fields)
            messages.success(
                request,
                f"Usuario «{usuario_db.username}» actualizado correctamente.",
            )
            return redirect("usuarios:gestion_usuarios")
        except IntegrityError:
            form_editar.add_error(
                "username",
                "Ya existe un usuario registrado con esta cuenta.",
            )
            messages.error(
                request,
                "No se pudo actualizar el usuario: la cuenta de usuario ya existe.",
            )
        except ValidationError as exc:
            if hasattr(exc, "message_dict"):
                for field, errs in exc.message_dict.items():
                    form_editar.add_error(field if field in form_editar.fields else None, errs)
            elif hasattr(exc, "messages"):
                for msg in exc.messages:
                    form_editar.add_error(None, msg)
            else:
                form_editar.add_error(None, str(exc))
            messages.error(
                request,
                "No se pudo actualizar el usuario. Revisa las restricciones aplicables.",
            )
    else:
        if "is_active" in form_editar.errors:
            messages.error(request, form_editar.errors["is_active"][0])
        elif "rol" in form_editar.errors:
            messages.error(request, form_editar.errors["rol"][0])
        elif "username" in form_editar.errors:
            messages.error(request, form_editar.errors["username"][0])
        else:
            messages.error(
                request,
                "No se pudo actualizar el usuario. Revisa los campos del formulario.",
            )

    return render(
        request,
        "administracion/usuarios.html",
        _contexto_usuarios(
            form_editar=form_editar,
            usuario_editando=usuario,
            abrir_modal_editar=True,
        ),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def cambiar_password_usuario(request, usuario_id):
    usuario = get_object_or_404(Usuario, pk=usuario_id)
    form_password = FormularioCambiarPasswordAdmin(request.POST, usuario=usuario)
    if form_password.is_valid():
        nueva_password = form_password.cleaned_data["password"]
        using = router.db_for_write(Usuario)
        with transaction.atomic(using=using):
            usuario_db = Usuario.objects.using(using).select_for_update().get(pk=usuario.pk)
            usuario_db.set_password(nueva_password)
            usuario_db.save(using=using, update_fields=["password"])
        if usuario_db.pk == request.user.pk:
            update_session_auth_hash(request, usuario_db)
        messages.success(
            request,
            f"Contraseña actualizada correctamente para «{usuario_db.username}».",
        )
        return redirect("usuarios:gestion_usuarios")

    if "password_confirm" in form_password.errors:
        messages.error(request, form_password.errors["password_confirm"][0])
    elif "password" in form_password.errors:
        messages.error(request, form_password.errors["password"][0])
    else:
        messages.error(
            request,
            "No se pudo cambiar la contraseña. Revisa los campos del formulario.",
        )

    return render(
        request,
        "administracion/usuarios.html",
        _contexto_usuarios(
            form_password=form_password,
            usuario_password=usuario,
            abrir_modal_password=True,
        ),
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
@require_POST
def cambiar_estado_usuario(request, usuario_id):
    usuario = get_object_or_404(Usuario, pk=usuario_id)
    using = router.db_for_write(Usuario)
    with transaction.atomic(using=using):
        usuario_db = Usuario.objects.using(using).select_for_update().get(pk=usuario.pk)
        if usuario_db.pk == request.user.pk and usuario_db.is_active:
            messages.error(request, "No puedes desactivar tu propia cuenta de administrador.")
            return redirect("usuarios:gestion_usuarios")
        nuevo_estado = not usuario_db.is_active
        usuario_db.is_active = nuevo_estado
        usuario_db.save(using=using, update_fields=["is_active"])
    etiqueta = "activado" if nuevo_estado else "desactivado"
    messages.success(request, f"Usuario «{usuario_db.username}» {etiqueta} correctamente.")
    return redirect("usuarios:gestion_usuarios")
