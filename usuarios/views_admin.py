from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, router, transaction
from django.db.models import Prefetch
from django.shortcuts import redirect, render

from oficinas.models import AsignacionOperadorOficina

from .acceso import requiere_rol
from .forms import FormularioUsuarioAdmin
from .models import Usuario


def _obtener_usuarios():
    return (
        Usuario.objects.all()
        .order_by("first_name")
        .prefetch_related(
            Prefetch(
                "asignaciones_oficinas",
                queryset=AsignacionOperadorOficina.objects.filter(activo=True).select_related("oficina"),
                to_attr="asignaciones_activas",
            )
        )
    )


@requiere_rol(Usuario.Rol.ADMINISTRADOR)
def gestion_usuarios(request):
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
            {
                "usuarios": _obtener_usuarios(),
                "roles": Usuario.Rol.choices,
                "form": form,
                "seccion": "usuarios",
                "pagina": "usuarios",
            },
        )

    form = FormularioUsuarioAdmin()
    return render(
        request,
        "administracion/usuarios.html",
        {
            "usuarios": _obtener_usuarios(),
            "roles": Usuario.Rol.choices,
            "form": form,
            "seccion": "usuarios",
            "pagina": "usuarios",
        },
    )
