from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.urls import reverse

from oficinas.models import Oficina
from oficinas.services import crear_asignacion
from oficinas.testing import CatalogosPostgreSQLTestCase

from .models import Usuario


class AdminUsuariosViewTests(CatalogosPostgreSQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = Usuario.objects.create_user(
            username="admin_usuarios",
            password="admin_password_123",
            first_name="Zulema Administradora",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.operador = Usuario.objects.create_user(
            username="carlos_operador",
            password="operador_password_123",
            first_name="Carlos Operador",
            rol=Usuario.Rol.OPERADOR,
        )
        self.recepcion = Usuario.objects.create_user(
            username="ana_recepcion",
            password="recepcion_password_123",
            first_name="Ana Recepción",
            rol=Usuario.Rol.RECEPCION,
        )
        self.url = reverse("usuarios:gestion_usuarios")

    def test_url_resolucion_y_enlace_menu_lateral(self):
        self.assertEqual(self.url, "/administracion/usuarios/")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("usuarios:administracion"))
        self.assertContains(response, f'href="{self.url}"')

    def test_acceso_anonimo_redirige_a_login(self):
        get_response = self.client.get(self.url)
        self.assertRedirects(get_response, reverse("usuarios:login"))

        post_response = self.client.post(self.url, {"username": "intento"})
        self.assertRedirects(post_response, reverse("usuarios:login"))

    def test_acceso_roles_no_administrador_prohibido(self):
        for usuario in (self.operador, self.recepcion):
            with self.subTest(rol=usuario.rol):
                self.client.force_login(usuario)
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertEqual(
                    self.client.post(self.url, {"username": "bloqueado"}).status_code,
                    403,
                )

    def test_acceso_administrador_inactivo_cierra_sesion_y_redirige(self):
        self.client.force_login(self.admin)
        Usuario.objects.filter(pk=self.admin.pk).update(is_active=False)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("usuarios:login"))

    def test_administrador_get_lista_ordenada_y_elementos_ui(self):
        oficina = Oficina.objects.create(nombre="Registro Civil", activo=True)
        crear_asignacion(
            actor=self.admin,
            operador_id=self.operador.pk,
            oficina_id=oficina.pk,
        )

        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "administracion/usuarios.html")

        # Verifica ordenamiento por first_name: Ana -> Carlos -> Zulema
        self.assertIn("usuarios", response.context)
        nombres = [u.first_name for u in response.context["usuarios"]]
        self.assertEqual(
            nombres,
            ["Ana Recepción", "Carlos Operador", "Zulema Administradora"],
        )

        contenido = response.content.decode("utf-8")

        # Columnas semánticas requeridas
        for columna in (
            "Usuario",
            "Cuenta",
            "Rol",
            "Estado",
            "Oficinas asignadas",
            "Acciones",
        ):
            self.assertIn(f'<th scope="col">{columna}</th>', contenido)

        # Botones y modal requeridos
        self.assertIn('class="boton primario"', contenido)
        self.assertIn("Nuevo usuario", contenido)
        self.assertIn("Editar", contenido)
        self.assertIn("Desactivar", contenido)
        self.assertIn('id="dialog-nuevo-usuario"', contenido)
        self.assertIn('class="grupo grupo-campo"', contenido)

        # Campos del modal
        for campo in (
            'name="first_name"',
            'name="username"',
            'name="rol"',
            'name="is_active"',
            'name="password"',
            'name="password_confirm"',
        ):
            self.assertIn(campo, contenido)

        # Datos renderizados y oficina asignada del operador
        self.assertIn("Registro Civil", contenido)
        self.assertIn("carlos_operador", contenido)
        self.assertIn("ana_recepcion", contenido)

    def test_administrador_post_creacion_exitosa_y_password_encriptada(self):
        self.client.force_login(self.admin)
        clave_plana = "ClaveSegura#2026!"
        response = self.client.post(
            self.url,
            {
                "first_name": "Elena Martínez",
                "username": "elena.martinez",
                "rol": Usuario.Rol.OPERADOR,
                "is_active": "true",
                "password": clave_plana,
                "password_confirm": clave_plana,
            },
        )
        self.assertRedirects(response, self.url)

        creado = Usuario.objects.filter(username="elena.martinez").first()
        self.assertIsNotNone(creado)
        self.assertEqual(creado.first_name, "Elena Martínez")
        self.assertEqual(creado.rol, Usuario.Rol.OPERADOR)
        self.assertTrue(creado.is_active)
        self.assertFalse(creado.is_staff)
        self.assertFalse(creado.is_superuser)
        self.assertNotEqual(creado.password, clave_plana)
        self.assertTrue(creado.check_password(clave_plana))

        mensajes = list(get_messages(response.wsgi_request))
        self.assertTrue(any(m.level == message_constants.SUCCESS for m in mensajes))

    def test_administrador_post_creacion_usuario_inactivo(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "first_name": "Roberto Morales",
                "username": "roberto.morales",
                "rol": Usuario.Rol.RECEPCION,
                "is_active": "false",
                "password": "PasswordTemporal99",
                "password_confirm": "PasswordTemporal99",
            },
        )
        self.assertRedirects(response, self.url)

        creado = Usuario.objects.get(username="roberto.morales")
        self.assertEqual(creado.rol, Usuario.Rol.RECEPCION)
        self.assertFalse(creado.is_active)
        self.assertTrue(creado.check_password("PasswordTemporal99"))

    def test_administrador_post_contrasenas_no_coincidentes_rechazado(self):
        self.client.force_login(self.admin)
        total_inicial = Usuario.objects.count()

        response = self.client.post(
            self.url,
            {
                "first_name": "Laura Gómez",
                "username": "laura.gomez",
                "rol": Usuario.Rol.RECEPCION,
                "is_active": "true",
                "password": "SecretoUno123",
                "password_confirm": "SecretoDistinto456",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Usuario.objects.count(), total_inicial)
        self.assertFalse(Usuario.objects.filter(username="laura.gomez").exists())
        self.assertContains(response, "Las contraseñas no coinciden")
        self.assertNotContains(response, "SecretoUno123")
        self.assertNotContains(response, "SecretoDistinto456")

        mensajes = list(response.context["messages"])
        self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_administrador_post_usuario_duplicado_maneja_integrity_error(self):
        self.client.force_login(self.admin)
        total_inicial = Usuario.objects.count()

        response = self.client.post(
            self.url,
            {
                "first_name": "Otro Carlos",
                "username": "carlos_operador",
                "rol": Usuario.Rol.ADMINISTRADOR,
                "is_active": "true",
                "password": "ClaveValida123",
                "password_confirm": "ClaveValida123",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Usuario.objects.count(), total_inicial)
        # Verifica que el rol del usuario existente tampoco cambió
        self.operador.refresh_from_db()
        self.assertEqual(self.operador.rol, Usuario.Rol.OPERADOR)

        self.assertContains(response, "existe")
        mensajes = list(response.context["messages"])
        self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_administrador_post_rol_invalido_o_nombre_vacio_rechazado(self):
        self.client.force_login(self.admin)
        total_inicial = Usuario.objects.count()

        for payload in (
            {
                "first_name": "   ",
                "username": "usuario.valido",
                "rol": Usuario.Rol.OPERADOR,
                "is_active": "true",
                "password": "Clave123!",
                "password_confirm": "Clave123!",
            },
            {
                "first_name": "Nombre Válido",
                "username": "usuario.rol.invalido",
                "rol": "SUPERADMIN",
                "is_active": "true",
                "password": "Clave123!",
                "password_confirm": "Clave123!",
            },
        ):
            with self.subTest(username=payload["username"]):
                response = self.client.post(self.url, payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(Usuario.objects.count(), total_inicial)
                mensajes = list(response.context["messages"])
                self.assertTrue(
                    any(m.level == message_constants.ERROR for m in mensajes)
                )
