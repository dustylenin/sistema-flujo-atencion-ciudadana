from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError

from .models import Usuario


ERROR_ACCESO = "No fue posible iniciar sesión. Verifica tu usuario y contraseña."


class FormularioAcceso(AuthenticationForm):
    error_messages = {"invalid_login": ERROR_ACCESO, "inactive": ERROR_ACCESO}

    password = forms.CharField(
        label="Contraseña",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = "Usuario"
        self.fields["username"].widget.attrs["autocomplete"] = "username"
        for field in self.fields.values():
            field.widget.attrs["class"] = "campo-acceso"

    def clean(self):
        try:
            return super().clean()
        except forms.ValidationError:
            for field in self.fields.values():
                field.widget.attrs.update({
                    "aria-invalid": "true", "aria-describedby": "error-acceso",
                })
            raise


class FormularioUsuarioAdmin(forms.Form):
    first_name = forms.CharField(
        max_length=150,
        required=True,
        error_messages={"required": "El nombre completo es obligatorio."},
        widget=forms.TextInput(
            attrs={
                "class": "campo",
                "placeholder": "Ej. Ana María López",
                "id": "id_first_name",
            }
        ),
        label="Nombre completo",
    )
    username = forms.CharField(
        max_length=150,
        required=True,
        validators=[Usuario.username_validator],
        error_messages={"required": "La cuenta de usuario es obligatoria."},
        widget=forms.TextInput(
            attrs={
                "class": "campo",
                "placeholder": "Ej. ana.lopez",
                "id": "id_username",
                "autocomplete": "off",
            }
        ),
        label="Cuenta de usuario",
    )
    rol = forms.ChoiceField(
        choices=Usuario.Rol.choices,
        required=True,
        error_messages={
            "required": "El rol es obligatorio.",
            "invalid_choice": "Selecciona un rol funcional válido.",
        },
        widget=forms.Select(attrs={"class": "campo", "id": "id_rol"}),
        label="Rol",
    )
    is_active = forms.CharField(
        required=False,
        initial="true",
        widget=forms.Select(
            choices=[("true", "Activo"), ("false", "Inactivo")],
            attrs={"class": "campo", "id": "id_is_active"},
        ),
        label="Estado",
    )
    password = forms.CharField(
        required=True,
        strip=False,
        error_messages={"required": "La contraseña inicial es obligatoria."},
        widget=forms.PasswordInput(
            attrs={
                "class": "campo",
                "id": "id_password",
                "autocomplete": "new-password",
            }
        ),
        label="Contraseña inicial",
    )
    password_confirm = forms.CharField(
        required=True,
        strip=False,
        error_messages={"required": "Debes confirmar la contraseña."},
        widget=forms.PasswordInput(
            attrs={
                "class": "campo",
                "id": "id_password_confirm",
                "autocomplete": "new-password",
            }
        ),
        label="Confirmar contraseña",
    )

    def clean_first_name(self):
        first_name = self.cleaned_data.get("first_name", "").strip()
        if not first_name:
            raise ValidationError("El nombre completo es obligatorio.")
        return first_name

    def clean_username(self):
        username = self.cleaned_data.get("username", "").strip()
        if not username:
            raise ValidationError("La cuenta de usuario es obligatoria.")
        Usuario.username_validator(username)
        return username

    def clean_password(self):
        password = self.cleaned_data.get("password", "")
        if not password or not password.strip():
            raise ValidationError("La contraseña inicial es obligatoria.")
        return password

    def clean_is_active(self):
        val = self.cleaned_data.get("is_active")
        if val is None or val == "":
            return True
        if isinstance(val, bool):
            return val
        s = str(val).strip().lower()
        if s in ("false", "0", "off", "no", "inactivo"):
            return False
        return True

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        password_confirm = cleaned_data.get("password_confirm")
        if (
            password is not None
            and password_confirm is not None
            and password != password_confirm
        ):
            self.add_error("password_confirm", "Las contraseñas no coinciden.")
        return cleaned_data


class FormularioEditarUsuarioAdmin(forms.Form):
    first_name = forms.CharField(
        max_length=150,
        required=True,
        error_messages={"required": "El nombre completo es obligatorio."},
        widget=forms.TextInput(
            attrs={
                "class": "campo",
                "placeholder": "Ej. Ana María López",
                "id": "id_editar_first_name",
            }
        ),
        label="Nombre completo",
    )
    username = forms.CharField(
        max_length=150,
        required=True,
        validators=[Usuario.username_validator],
        error_messages={"required": "La cuenta de usuario es obligatoria."},
        widget=forms.TextInput(
            attrs={
                "class": "campo",
                "placeholder": "Ej. ana.lopez",
                "id": "id_editar_username",
                "autocomplete": "off",
            }
        ),
        label="Cuenta de usuario",
    )
    rol = forms.ChoiceField(
        choices=[("", "")] + list(Usuario.Rol.choices),
        required=False,
        error_messages={"invalid_choice": "Selecciona un rol funcional válido."},
        widget=forms.Select(attrs={"class": "campo", "id": "id_editar_rol"}),
        label="Rol",
    )
    is_active = forms.CharField(
        required=False,
        widget=forms.Select(
            choices=[("true", "Activo"), ("false", "Inactivo")],
            attrs={"class": "campo", "id": "id_editar_is_active"},
        ),
        label="Estado",
    )

    def __init__(self, *args, usuario=None, actor=None, **kwargs):
        self.usuario = usuario
        self.actor = actor
        super().__init__(*args, **kwargs)

    def clean_first_name(self):
        first_name = self.cleaned_data.get("first_name", "").strip()
        if not first_name:
            raise ValidationError("El nombre completo es obligatorio.")
        return first_name

    def clean_username(self):
        username = self.cleaned_data.get("username", "").strip()
        if not username:
            raise ValidationError("La cuenta de usuario es obligatoria.")
        Usuario.username_validator(username)
        qs = Usuario.objects.filter(username=username)
        if self.usuario is not None:
            qs = qs.exclude(pk=self.usuario.pk)
        if qs.exists():
            raise ValidationError("Ya existe un usuario registrado con esta cuenta.")
        return username

    def clean_rol(self):
        rol = self.cleaned_data.get("rol", "")
        if not rol:
            return self.usuario.rol if self.usuario is not None else ""
        if self.usuario is not None:
            if self.usuario.rol == Usuario.Rol.OPERADOR and rol != Usuario.Rol.OPERADOR:
                raise ValidationError(
                    "Salir de OPERADOR está bloqueado hasta verificar folios reales."
                )
            if (
                self.actor is not None
                and self.usuario.pk == self.actor.pk
                and rol != Usuario.Rol.ADMINISTRADOR
            ):
                raise ValidationError(
                    "No puedes cambiar tu propio rol fuera de Administrador."
                )
        return rol

    def clean_is_active(self):
        val = self.cleaned_data.get("is_active")
        if val is None or val == "":
            return self.usuario.is_active if self.usuario is not None else None
        if isinstance(val, bool):
            activo = val
        else:
            s = str(val).strip().lower()
            activo = s not in ("false", "0", "off", "no", "inactivo")
        if (
            self.usuario is not None
            and self.actor is not None
            and self.usuario.pk == self.actor.pk
            and not activo
        ):
            raise ValidationError("No puedes desactivar tu propia cuenta de administrador.")
        return activo


class FormularioCambiarPasswordAdmin(forms.Form):
    password = forms.CharField(
        required=True,
        strip=False,
        error_messages={"required": "La nueva contraseña es obligatoria."},
        widget=forms.PasswordInput(
            attrs={
                "class": "campo",
                "id": "id_cambiar_password",
                "autocomplete": "new-password",
            }
        ),
        label="Nueva contraseña",
    )
    password_confirm = forms.CharField(
        required=True,
        strip=False,
        error_messages={"required": "Debes confirmar la nueva contraseña."},
        widget=forms.PasswordInput(
            attrs={
                "class": "campo",
                "id": "id_cambiar_password_confirm",
                "autocomplete": "new-password",
            }
        ),
        label="Confirmar contraseña",
    )

    def __init__(self, *args, usuario=None, **kwargs):
        self.usuario = usuario
        super().__init__(*args, **kwargs)

    def clean_password(self):
        password = self.cleaned_data.get("password", "")
        if not password or not password.strip():
            raise ValidationError("La nueva contraseña es obligatoria.")
        password_validation.validate_password(password, user=self.usuario)
        return password

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        password_confirm = cleaned_data.get("password_confirm")
        if (
            password is not None
            and password_confirm is not None
            and password != password_confirm
        ):
            self.add_error("password_confirm", "Las contraseñas no coinciden.")
        return cleaned_data
