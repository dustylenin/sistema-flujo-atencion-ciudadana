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

    def test_administrador_get_filtros_q_rol_y_estado(self):
        inactivo = Usuario.objects.create_user(
            username="diego_inactivo",
            password="operador_password_123",
            first_name="Diego Inactivo",
            rol=Usuario.Rol.OPERADOR,
            is_active=False,
        )
        self.client.force_login(self.admin)

        resp_q_nombre = self.client.get(self.url, {"q": "carlos"})
        self.assertEqual(list(resp_q_nombre.context["usuarios"]), [self.operador])
        self.assertContains(resp_q_nombre, "Limpiar filtros")

        resp_q_username = self.client.get(self.url, {"q": "ana_recepcion"})
        self.assertEqual(list(resp_q_username.context["usuarios"]), [self.recepcion])

        resp_rol = self.client.get(self.url, {"rol": Usuario.Rol.OPERADOR})
        self.assertEqual(list(resp_rol.context["usuarios"]), [self.operador, inactivo])

        resp_estado_activo = self.client.get(self.url, {"estado": "activo"})
        self.assertEqual(
            list(resp_estado_activo.context["usuarios"]),
            [self.recepcion, self.operador, self.admin],
        )

        resp_estado_inactivo = self.client.get(self.url, {"estado": "inactivo"})
        self.assertEqual(list(resp_estado_inactivo.context["usuarios"]), [inactivo])

        resp_combinado = self.client.get(
            self.url,
            {"q": "diego", "rol": Usuario.Rol.OPERADOR, "estado": "inactivo"},
        )
        self.assertEqual(list(resp_combinado.context["usuarios"]), [inactivo])

    def test_administrador_post_editar_usuario_exitoso_y_modales_ui(self):
        editar_url = reverse("usuarios:editar_usuario", args=[self.recepcion.pk])
        self.client.force_login(self.admin)

        get_resp = self.client.get(self.url)
        self.assertContains(get_resp, 'id="dialog-editar-usuario"')
        self.assertContains(get_resp, 'id="dialog-cambiar-password"')
        self.assertContains(get_resp, "Mostrar contraseñas")

        # Editar recepción: nombre, cuenta, rol permitido y estado
        response = self.client.post(
            editar_url,
            {
                "first_name": "Ana María Recepción",
                "username": "ana.recepcion.nueva",
                "rol": Usuario.Rol.ADMINISTRADOR,
                "is_active": "false",
            },
        )
        self.assertRedirects(response, self.url)
        self.recepcion.refresh_from_db()
        self.assertEqual(self.recepcion.first_name, "Ana María Recepción")
        self.assertEqual(self.recepcion.username, "ana.recepcion.nueva")
        self.assertEqual(self.recepcion.rol, Usuario.Rol.ADMINISTRADOR)
        self.assertFalse(self.recepcion.is_active)

        # Editar operador sin enviar rol (select deshabilitado en UI) conserva rol OPERADOR
        editar_op_url = reverse("usuarios:editar_usuario", args=[self.operador.pk])
        resp_op = self.client.post(
            editar_op_url,
            {
                "first_name": "Carlos Operador Actualizado",
                "username": "carlos_operador",
                "is_active": "true",
            },
        )
        self.assertRedirects(resp_op, self.url)
        self.operador.refresh_from_db()
        self.assertEqual(self.operador.first_name, "Carlos Operador Actualizado")
        self.assertEqual(self.operador.rol, Usuario.Rol.OPERADOR)

    def test_administrador_post_editar_rechaza_username_duplicado(self):
        editar_url = reverse("usuarios:editar_usuario", args=[self.recepcion.pk])
        self.client.force_login(self.admin)

        response = self.client.post(
            editar_url,
            {
                "first_name": "Ana Recepción",
                "username": self.operador.username,
                "rol": Usuario.Rol.RECEPCION,
                "is_active": "true",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ya existe un usuario registrado con esta cuenta")
        self.recepcion.refresh_from_db()
        self.assertEqual(self.recepcion.username, "ana_recepcion")
        mensajes = list(response.context["messages"])
        self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_administrador_post_editar_bloquea_cambio_de_rol_operador(self):
        editar_url = reverse("usuarios:editar_usuario", args=[self.operador.pk])
        self.client.force_login(self.admin)

        for nuevo_rol in (Usuario.Rol.RECEPCION, Usuario.Rol.ADMINISTRADOR):
            with self.subTest(nuevo_rol=nuevo_rol):
                response = self.client.post(
                    editar_url,
                    {
                        "first_name": "Carlos Operador",
                        "username": "carlos_operador",
                        "rol": nuevo_rol,
                        "is_active": "true",
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Salir de OPERADOR")
                self.operador.refresh_from_db()
                self.assertEqual(self.operador.rol, Usuario.Rol.OPERADOR)
                mensajes = list(response.context["messages"])
                self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_administrador_bloquea_autodesactivacion_y_autocambio_de_rol(self):
        editar_url = reverse("usuarios:editar_usuario", args=[self.admin.pk])
        estado_url = reverse("usuarios:cambiar_estado_usuario", args=[self.admin.pk])
        self.client.force_login(self.admin)

        # Intento de auto-desactivación desde editar_usuario
        resp_desact = self.client.post(
            editar_url,
            {
                "first_name": self.admin.first_name,
                "username": self.admin.username,
                "rol": Usuario.Rol.ADMINISTRADOR,
                "is_active": "false",
            },
        )
        self.assertEqual(resp_desact.status_code, 200)
        self.assertContains(resp_desact, "No puedes desactivar tu propia cuenta")
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)

        # Intento de auto-cambio de rol desde editar_usuario
        resp_rol = self.client.post(
            editar_url,
            {
                "first_name": self.admin.first_name,
                "username": self.admin.username,
                "rol": Usuario.Rol.RECEPCION,
                "is_active": "true",
            },
        )
        self.assertEqual(resp_rol.status_code, 200)
        self.assertContains(resp_rol, "No puedes cambiar tu propio rol")
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.rol, Usuario.Rol.ADMINISTRADOR)

        # Intento de auto-desactivación desde cambiar_estado_usuario
        resp_estado = self.client.post(estado_url)
        self.assertRedirects(resp_estado, self.url)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        mensajes = list(get_messages(resp_estado.wsgi_request))
        self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_administrador_post_cambiar_password_exitoso_y_login(self):
        password_url = reverse("usuarios:cambiar_password_usuario", args=[self.operador.pk])
        nueva_clave = "NuevaClaveRobusta#2026!"
        self.client.force_login(self.admin)

        response = self.client.post(
            password_url,
            {
                "password": nueva_clave,
                "password_confirm": nueva_clave,
            },
        )
        self.assertRedirects(response, self.url)
        self.operador.refresh_from_db()
        self.assertTrue(self.operador.check_password(nueva_clave))
        self.assertFalse(self.operador.check_password("operador_password_123"))

        # Verifica login real con la nueva contraseña
        self.client.logout()
        login_resp = self.client.post(
            reverse("usuarios:login"),
            {"username": self.operador.username, "password": nueva_clave},
        )
        self.assertRedirects(login_resp, reverse("usuarios:operacion"))

    def test_administrador_cambia_su_propia_password_conserva_sesion(self):
        password_url = reverse("usuarios:cambiar_password_usuario", args=[self.admin.pk])
        nueva_clave = "AdminClaveNueva#2026!"
        self.client.force_login(self.admin)

        response = self.client.post(
            password_url,
            {"password": nueva_clave, "password_confirm": nueva_clave},
        )
        self.assertRedirects(response, self.url)
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password(nueva_clave))

        # Sigue autenticado tras update_session_auth_hash
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_administrador_post_cambiar_password_rechaza_distintas_o_debiles(self):
        password_url = reverse("usuarios:cambiar_password_usuario", args=[self.operador.pk])
        hash_original = self.operador.password
        self.client.force_login(self.admin)

        # Contraseñas que no coinciden
        resp_distintas = self.client.post(
            password_url,
            {
                "password": "ClaveFuerteUno#2026",
                "password_confirm": "ClaveFuerteDos#2026",
            },
        )
        self.assertEqual(resp_distintas.status_code, 200)
        self.assertContains(resp_distintas, "Las contraseñas no coinciden")
        self.assertNotContains(resp_distintas, "ClaveFuerteUno#2026")
        self.operador.refresh_from_db()
        self.assertEqual(self.operador.password, hash_original)

        # Contraseña débil rechazada por AUTH_PASSWORD_VALIDATORS
        resp_debil = self.client.post(
            password_url,
            {"password": "123", "password_confirm": "123"},
        )
        self.assertEqual(resp_debil.status_code, 200)
        self.operador.refresh_from_db()
        self.assertEqual(self.operador.password, hash_original)
        mensajes = list(resp_debil.context["messages"])
        self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_administrador_post_cambiar_estado_usuario_alterna(self):
        estado_url = reverse("usuarios:cambiar_estado_usuario", args=[self.recepcion.pk])
        self.client.force_login(self.admin)

        resp_desactivar = self.client.post(estado_url)
        self.assertRedirects(resp_desactivar, self.url)
        self.recepcion.refresh_from_db()
        self.assertFalse(self.recepcion.is_active)

        resp_activar = self.client.post(estado_url)
        self.assertRedirects(resp_activar, self.url)
        self.recepcion.refresh_from_db()
        self.assertTrue(self.recepcion.is_active)

    def test_acciones_usuario_rechazan_get_405_y_roles_no_autorizados(self):
        editar_url = reverse("usuarios:editar_usuario", args=[self.recepcion.pk])
        password_url = reverse("usuarios:cambiar_password_usuario", args=[self.recepcion.pk])
        estado_url = reverse("usuarios:cambiar_estado_usuario", args=[self.recepcion.pk])

        # Anónimo redirige a login
        for accion_url in (editar_url, password_url, estado_url):
            self.assertRedirects(self.client.post(accion_url), reverse("usuarios:login"))

        # Roles no administrador reciben 403
        for usuario in (self.operador, self.recepcion):
            self.client.force_login(usuario)
            for accion_url in (editar_url, password_url, estado_url):
                self.assertEqual(self.client.post(accion_url).status_code, 403)

        # GET como administrador recibe 405 Method Not Allowed
        self.client.force_login(self.admin)
        for accion_url in (editar_url, password_url, estado_url):
            self.assertEqual(self.client.get(accion_url).status_code, 405)
