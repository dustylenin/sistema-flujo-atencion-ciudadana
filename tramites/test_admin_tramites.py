from django.urls import reverse

from oficinas.models import Oficina
from oficinas.testing import CatalogosPostgreSQLTestCase
from usuarios.models import Usuario

from .models import Tramite


class AdminTramitesViewTests(CatalogosPostgreSQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = Usuario.objects.create_user(
            username="admin_tramites_user",
            password="admin_password123",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.operador = Usuario.objects.create_user(
            username="operador_tramites_user",
            password="operador_password123",
            rol=Usuario.Rol.OPERADOR,
        )
        self.recepcion = Usuario.objects.create_user(
            username="recepcion_tramites_user",
            password="recepcion_password123",
            rol=Usuario.Rol.RECEPCION,
        )
        self.oficina1 = Oficina.objects.create(nombre="Vialidad y Tránsito", activo=True)
        self.oficina2 = Oficina.objects.create(nombre="Registro Civil", activo=True)
        self.oficina_inactiva = Oficina.objects.create(nombre="Módulo Desactivado", activo=False)
        self.url = reverse("tramites:gestion_tramites")

    def test_url_resolucion(self):
        self.assertEqual(self.url, "/administracion/tramites/")
        self.assertEqual(reverse("usuarios:admin_tramites"), "/administracion/tramites/")

    def test_acceso_anonimo_redirige_a_login(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("usuarios:login"))

    def test_acceso_roles_no_administrador_prohibido(self):
        for usuario in (self.operador, self.recepcion):
            self.client.force_login(usuario)
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 403)
            post_response = self.client.post(self.url, {"nombre": "Prueba"})
            self.assertEqual(post_response.status_code, 403)

    def test_administrador_get_lista_tramites_y_elementos_ui(self):
        tramite1 = Tramite.objects.create(nombre="Licencia de Conducir", oficina=self.oficina1, activo=True)
        tramite2 = Tramite.objects.create(nombre="Permiso de Carga", oficina=self.oficina1, activo=False)

        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        # Contexto
        self.assertIn("tramites", response.context)
        tramites_ctx = list(response.context["tramites"])
        self.assertIn(tramite1, tramites_ctx)
        self.assertIn(tramite2, tramites_ctx)

        # Oficinas en contexto solo deben ser activas
        self.assertIn("oficinas", response.context)
        oficinas_ctx = list(response.context["oficinas"])
        self.assertIn(self.oficina1, oficinas_ctx)
        self.assertIn(self.oficina2, oficinas_ctx)
        self.assertNotIn(self.oficina_inactiva, oficinas_ctx)

        contenido = response.content.decode("utf-8")

        # Estructura visual de tarjeta y tabla
        self.assertIn('class="tarjeta"', contenido)
        self.assertIn("<th scope=\"col\">Trámite</th>", contenido)
        self.assertIn("<th scope=\"col\">Estado</th>", contenido)
        self.assertIn("<th scope=\"col\">Oficina responsable</th>", contenido)
        self.assertIn("<th scope=\"col\">Acciones</th>", contenido)

        # Botones requeridos
        self.assertIn('class="boton primario"', contenido)
        self.assertIn('class="boton secundario"', contenido)
        self.assertIn("Nuevo trámite", contenido)
        self.assertIn("Editar", contenido)

        # Dialog modal HTML5 nativo
        self.assertIn("<dialog", contenido)
        self.assertIn('id="dialog-nuevo-tramite"', contenido)

        # Enlace del menú lateral a trámites
        self.assertIn(self.url, contenido)

        # Datos de trámites mostrados en la tabla
        self.assertIn("Licencia de Conducir", contenido)
        self.assertIn("Permiso de Carga", contenido)
        self.assertIn("Vialidad y Tránsito", contenido)
        self.assertIn("Activo", contenido)
        self.assertIn("Inactivo", contenido)

    def test_administrador_post_crear_tramite_exitoso(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "nombre": "Renovación de Placas",
                "oficina_id": self.oficina1.pk,
                "activo": "true",
                "descripcion": "Trámite anual vehicular",
            },
        )
        self.assertRedirects(response, self.url)

        tramite = Tramite.objects.filter(nombre="Renovación de Placas").first()
        self.assertIsNotNone(tramite)
        self.assertEqual(tramite.oficina, self.oficina1)
        self.assertTrue(tramite.activo)

        # Mensaje flash mostrado tras redirección
        follow_response = self.client.get(self.url)
        self.assertContains(follow_response, "Renovación de Placas")

    def test_administrador_post_crear_tramite_inactivo(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "nombre": "Permiso Especial Suspendido",
                "oficina_id": self.oficina1.pk,
                "activo": "false",
                "descripcion": "Suspendido temporalmente",
            },
        )
        self.assertRedirects(response, self.url)

        tramite = Tramite.objects.filter(nombre="Permiso Especial Suspendido").first()
        self.assertIsNotNone(tramite)
        self.assertFalse(tramite.activo)

    def test_administrador_post_duplicado_misma_oficina_rechazado(self):
        Tramite.objects.create(nombre="Acta de Defunción", oficina=self.oficina2, activo=True)
        self.client.force_login(self.admin)

        # Intento de duplicar en la misma oficina (con mayúsculas/espacios)
        response = self.client.post(
            self.url,
            {
                "nombre": "  acta de defunción  ",
                "oficina_id": self.oficina2.pk,
                "activo": "true",
                "descripcion": "Duplicado",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ya existe")
        self.assertEqual(
            Tramite.objects.filter(nombre__iexact="acta de defunción", oficina=self.oficina2).count(),
            1,
        )

    def test_administrador_post_mismo_nombre_distinta_oficina_permitido(self):
        Tramite.objects.create(nombre="Constancia de Residencia", oficina=self.oficina1, activo=True)
        self.client.force_login(self.admin)

        # Crear trámite con el mismo nombre pero en oficina distinta
        response = self.client.post(
            self.url,
            {
                "nombre": "Constancia de Residencia",
                "oficina_id": self.oficina2.pk,
                "activo": "true",
            },
        )
        self.assertRedirects(response, self.url)
        self.assertEqual(
            Tramite.objects.filter(nombre="Constancia de Residencia").count(),
            2,
        )

    def test_administrador_post_nombre_vacio_rechazado(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "nombre": "   ",
                "oficina_id": self.oficina1.pk,
                "activo": "true",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "El nombre debe tener contenido")

    def test_administrador_post_oficina_invalida_rechazado(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "nombre": "Trámite Sin Oficina",
                "oficina_id": 999999,
                "activo": "true",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Revisa los campos del formulario")

    def test_administrador_get_filtros_q_estado_y_oficina(self):
        t1 = Tramite.objects.create(nombre="Licencia Tipo A", oficina=self.oficina1, activo=True)
        t2 = Tramite.objects.create(nombre="Licencia Tipo B", oficina=self.oficina1, activo=False)
        t3 = Tramite.objects.create(nombre="Acta de Nacimiento", oficina=self.oficina2, activo=True)
        t4 = Tramite.objects.create(nombre="Permiso Histórico", oficina=self.oficina_inactiva, activo=False)

        self.client.force_login(self.admin)

        resp_q = self.client.get(self.url, {"q": "licencia"})
        self.assertEqual(resp_q.status_code, 200)
        self.assertEqual(list(resp_q.context["tramites"]), [t1, t2])
        self.assertContains(resp_q, "Limpiar filtros")

        resp_activos = self.client.get(self.url, {"estado": "activo"})
        self.assertEqual(list(resp_activos.context["tramites"]), [t3, t1])

        resp_inactivos = self.client.get(self.url, {"estado": "inactivo"})
        self.assertEqual(list(resp_inactivos.context["tramites"]), [t2, t4])

        resp_oficina = self.client.get(self.url, {"oficina": self.oficina2.pk})
        self.assertEqual(list(resp_oficina.context["tramites"]), [t3])

        # También permite filtrar trámites pertenecientes a una oficina inactiva
        resp_oficina_inactiva = self.client.get(self.url, {"oficina": self.oficina_inactiva.pk})
        self.assertEqual(list(resp_oficina_inactiva.context["tramites"]), [t4])

        resp_combinado = self.client.get(
            self.url,
            {"q": "LICENCIA", "estado": "activo", "oficina": self.oficina1.pk},
        )
        self.assertEqual(list(resp_combinado.context["tramites"]), [t1])

    def test_administrador_post_editar_tramite_exitoso_y_modal_solo_lectura(self):
        tramite = Tramite.objects.create(nombre="Licencia Provisional", oficina=self.oficina1, activo=True)
        editar_url = reverse("tramites:editar_tramite", args=[tramite.pk])

        self.client.force_login(self.admin)
        get_resp = self.client.get(self.url)
        self.assertContains(get_resp, 'id="dialog-editar-tramite"')
        self.assertContains(get_resp, 'id="id_editar_oficina_nombre"')
        self.assertContains(get_resp, "disabled readonly")

        response = self.client.post(
            editar_url,
            {"nombre": "Licencia Permanente", "activo": "false"},
        )
        self.assertRedirects(response, self.url)

        tramite.refresh_from_db()
        self.assertEqual(tramite.nombre, "Licencia Permanente")
        self.assertFalse(tramite.activo)
        self.assertEqual(tramite.oficina_id, self.oficina1.pk)

        # Permite guardar el mismo nombre con distinta grafía sin conflicto consigo mismo
        resp_mismo = self.client.post(editar_url, {"nombre": "LICENCIA PERMANENTE"})
        self.assertRedirects(resp_mismo, self.url)
        tramite.refresh_from_db()
        self.assertEqual(tramite.nombre, "LICENCIA PERMANENTE")
        self.assertFalse(tramite.activo)

    def test_administrador_post_editar_tramite_rechaza_cambio_de_oficina(self):
        tramite = Tramite.objects.create(nombre="Reposición de Licencia", oficina=self.oficina1, activo=True)
        editar_url = reverse("tramites:editar_tramite", args=[tramite.pk])

        self.client.force_login(self.admin)
        for campo in ("oficina_id", "oficina"):
            with self.subTest(campo=campo):
                response = self.client.post(
                    editar_url,
                    {
                        "nombre": "Reposición Modificada",
                        campo: self.oficina2.pk,
                        "activo": "true",
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "no puede modificarse")
                tramite.refresh_from_db()
                self.assertEqual(tramite.oficina_id, self.oficina1.pk)
                self.assertEqual(tramite.nombre, "Reposición de Licencia")

    def test_administrador_post_editar_tramite_rechaza_vacio_y_duplicado_en_misma_oficina(self):
        t1 = Tramite.objects.create(nombre="Permiso Temporal", oficina=self.oficina1, activo=True)
        Tramite.objects.create(nombre="Permiso Anual", oficina=self.oficina1, activo=True)
        Tramite.objects.create(nombre="Permiso Externo", oficina=self.oficina2, activo=True)
        editar_url = reverse("tramites:editar_tramite", args=[t1.pk])

        self.client.force_login(self.admin)

        resp_vacio = self.client.post(editar_url, {"nombre": "   "})
        self.assertEqual(resp_vacio.status_code, 200)
        self.assertContains(resp_vacio, "El nombre debe tener contenido")
        t1.refresh_from_db()
        self.assertEqual(t1.nombre, "Permiso Temporal")

        # Rechaza duplicado en la misma oficina (case-insensitive + espacios)
        resp_duplicado = self.client.post(editar_url, {"nombre": "  permiso anual  "})
        self.assertEqual(resp_duplicado.status_code, 200)
        self.assertContains(resp_duplicado, "Ya existe")
        t1.refresh_from_db()
        self.assertEqual(t1.nombre, "Permiso Temporal")

        # Permite renombrar a un nombre que solo existe en otra oficina
        resp_otra_oficina = self.client.post(editar_url, {"nombre": "Permiso Externo"})
        self.assertRedirects(resp_otra_oficina, self.url)
        t1.refresh_from_db()
        self.assertEqual(t1.nombre, "Permiso Externo")
        self.assertEqual(t1.oficina_id, self.oficina1.pk)

    def test_administrador_post_cambiar_estado_tramite_alterna_sin_eliminar(self):
        tramite = Tramite.objects.create(nombre="Constancia Vehicular", oficina=self.oficina1, activo=True)
        estado_url = reverse("tramites:cambiar_estado_tramite", args=[tramite.pk])

        self.client.force_login(self.admin)

        resp_desactivar = self.client.post(estado_url)
        self.assertRedirects(resp_desactivar, self.url)
        tramite.refresh_from_db()
        self.assertFalse(tramite.activo)

        resp_activar = self.client.post(estado_url)
        self.assertRedirects(resp_activar, self.url)
        tramite.refresh_from_db()
        self.assertTrue(tramite.activo)
        self.assertEqual(Tramite.objects.filter(pk=tramite.pk).count(), 1)

    def test_editar_y_estado_tramite_rechazan_get_405_y_roles_no_autorizados(self):
        tramite = Tramite.objects.create(nombre="Alta de Placas", oficina=self.oficina1, activo=True)
        editar_url = reverse("tramites:editar_tramite", args=[tramite.pk])
        estado_url = reverse("tramites:cambiar_estado_tramite", args=[tramite.pk])

        # Anónimo redirige a login
        self.assertRedirects(self.client.post(editar_url, {"nombre": "Otro"}), reverse("usuarios:login"))
        self.assertRedirects(self.client.post(estado_url), reverse("usuarios:login"))

        # Roles no administrador reciben 403
        for usuario in (self.operador, self.recepcion):
            self.client.force_login(usuario)
            self.assertEqual(self.client.post(editar_url, {"nombre": "Otro"}).status_code, 403)
            self.assertEqual(self.client.post(estado_url).status_code, 403)

        # GET como administrador recibe 405 Method Not Allowed
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(editar_url).status_code, 405)
        self.assertEqual(self.client.get(estado_url).status_code, 405)
        tramite.refresh_from_db()
        self.assertEqual(tramite.nombre, "Alta de Placas")
        self.assertTrue(tramite.activo)
