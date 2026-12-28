from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models
from django.urls import reverse

from tramites.models import Tramite
from usuarios.models import Usuario

from .models import AsignacionOperadorOficina, EventoAsignacion, Oficina
from .services import (
    EstadoAsignacion,
    crear_asignacion,
    desactivar_asignacion,
    sincronizar_asignaciones_operador,
)
from .testing import CatalogosPostgreSQLTestCase


class AdminAsignacionesViewTests(CatalogosPostgreSQLTestCase):
    def setUp(self):
        super().setUp()
        self.admin = Usuario.objects.create_user(
            username="admin_asig",
            password="admin_password_123",
            first_name="Sofía Administradora",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.operador_a = Usuario.objects.create_user(
            username="ana.operadora",
            password="operador_password_123",
            first_name="Ana Operadora",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_b = Usuario.objects.create_user(
            username="carlos.operador",
            password="operador_password_123",
            first_name="Carlos Operador",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_inactivo = Usuario.objects.create_user(
            username="bruno.inactivo",
            password="operador_password_123",
            first_name="Bruno Inactivo",
            rol=Usuario.Rol.OPERADOR,
            is_active=False,
        )
        self.recepcion = Usuario.objects.create_user(
            username="recepcion_asig",
            password="recepcion_password_123",
            first_name="Laura Recepción",
            rol=Usuario.Rol.RECEPCION,
        )
        self.oficina_norte = Oficina.objects.create(nombre="Oficina Norte", activo=True)
        self.oficina_sur = Oficina.objects.create(nombre="Oficina Sur", activo=True)
        self.oficina_inactiva = Oficina.objects.create(nombre="Oficina Cerrada", activo=False)

        self.tramite_norte = Tramite.objects.create(
            nombre="Licencia Nueva", oficina=self.oficina_norte, activo=True
        )
        self.tramite_norte_inactivo = Tramite.objects.create(
            nombre="Trámite Obsoleto", oficina=self.oficina_norte, activo=False
        )
        self.url = reverse("usuarios:gestion_asignaciones")

    def test_url_resolucion_y_enlace_menu_lateral(self):
        self.assertEqual(self.url, "/administracion/asignaciones/")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("usuarios:administracion"))
        self.assertContains(response, f'href="{self.url}"')

    def test_acceso_anonimo_redirige_a_login(self):
        self.assertRedirects(self.client.get(self.url), reverse("usuarios:login"))
        self.assertRedirects(
            self.client.post(self.url, {"operador_id": self.operador_a.pk}),
            reverse("usuarios:login"),
        )

    def test_acceso_roles_no_administrador_prohibido(self):
        for usuario in (self.operador_a, self.recepcion):
            with self.subTest(rol=usuario.rol):
                self.client.force_login(usuario)
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertEqual(
                    self.client.post(
                        self.url,
                        {"operador_id": self.operador_a.pk, "oficinas": [self.oficina_norte.pk]},
                    ).status_code,
                    403,
                )

    def test_acceso_administrador_inactivo_cierra_sesion_y_redirige(self):
        self.client.force_login(self.admin)
        Usuario.objects.filter(pk=self.admin.pk).update(is_active=False)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("usuarios:login"))

    def test_administrador_get_lista_operadores_elementos_ui_y_contexto(self):
        crear_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )

        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "administracion/asignaciones.html")

        # Solo usuarios OPERADOR ordenados alfabéticamente (Ana -> Bruno -> Carlos)
        operadores = list(response.context["operadores"])
        self.assertEqual(
            [op.username for op in operadores],
            ["ana.operadora", "bruno.inactivo", "carlos.operador"],
        )

        # Solo oficinas activas y operadores activos para el modal
        self.assertEqual(
            [o.pk for o in response.context["oficinas_activas"]],
            [self.oficina_norte.pk, self.oficina_sur.pk],
        )
        self.assertEqual(
            [op.pk for op in response.context["operadores_activos"]],
            [self.operador_a.pk, self.operador_b.pk],
        )

        contenido = response.content.decode("utf-8")
        self.assertIn("Asignación de oficinas", contenido)
        self.assertIn("Gestiona qué oficinas puede atender cada operador.", contenido)
        self.assertIn("Operadores y sus oficinas", contenido)
        self.assertIn('id="dialog-asignar-oficinas"', contenido)
        self.assertIn('class="boton primario"', contenido)
        self.assertIn("Asignar oficinas", contenido)
        self.assertIn("Editar oficinas", contenido)
        self.assertIn("Ver usuarios", contenido)
        self.assertIn(reverse("usuarios:gestion_usuarios"), contenido)

        # Columnas requeridas
        for columna in (
            "Operador",
            "Estado de la cuenta",
            "Oficinas asignadas",
            "Último cambio",
            "Acciones",
        ):
            self.assertIn(f'<th scope="col">{columna}</th>', contenido)

        # Trámites activos visibles, inactivos y oficinas inactivas ausentes
        self.assertIn("Licencia Nueva", contenido)
        self.assertNotIn("Trámite Obsoleto", contenido)
        self.assertNotIn("Oficina Cerrada", contenido)

        # Sin asignar para operador sin oficinas y actor del último cambio visible
        self.assertIn("Sin asignar", contenido)
        self.assertIn("Sofía Administradora", contenido)
        self.assertIn("1 oficina", contenido)

    def test_administrador_get_filtros_q_y_estado(self):
        self.client.force_login(self.admin)

        resp_q_nombre = self.client.get(self.url, {"q": "Carlos"})
        self.assertEqual(
            [op.username for op in resp_q_nombre.context["operadores"]],
            ["carlos.operador"],
        )

        resp_q_user = self.client.get(self.url, {"q": "bruno.inactivo"})
        self.assertEqual(
            [op.username for op in resp_q_user.context["operadores"]],
            ["bruno.inactivo"],
        )

        resp_activos = self.client.get(self.url, {"estado": "activo"})
        self.assertEqual(
            [op.username for op in resp_activos.context["operadores"]],
            ["ana.operadora", "carlos.operador"],
        )

        resp_desactivados = self.client.get(self.url, {"estado": "desactivado"})
        self.assertEqual(
            [op.username for op in resp_desactivados.context["operadores"]],
            ["bruno.inactivo"],
        )

        resp_combinado = self.client.get(self.url, {"q": "ana", "estado": "desactivado"})
        self.assertEqual(list(resp_combinado.context["operadores"]), [])

    def test_post_asignacion_multiple_inicial_crea_asignaciones_y_eventos(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "operador_id": self.operador_a.pk,
                "oficinas": [self.oficina_norte.pk, self.oficina_sur.pk],
            },
        )
        self.assertRedirects(response, self.url)

        asignaciones = list(
            AsignacionOperadorOficina.objects.filter(operador=self.operador_a).order_by("oficina_id")
        )
        self.assertEqual(len(asignaciones), 2)
        self.assertTrue(all(asig.activo for asig in asignaciones))
        self.assertEqual(
            {asig.oficina_id for asig in asignaciones},
            {self.oficina_norte.pk, self.oficina_sur.pk},
        )

        eventos = list(EventoAsignacion.objects.filter(asignacion__operador=self.operador_a))
        self.assertEqual(len(eventos), 2)
        for evento in eventos:
            self.assertEqual(evento.operacion, EventoAsignacion.Operacion.CREACION)
            self.assertIsNone(evento.activo_anterior)
            self.assertTrue(evento.activo_nuevo)
            self.assertEqual(evento.actor_id, self.admin.pk)

        mensajes = list(get_messages(response.wsgi_request))
        self.assertTrue(any(m.level == message_constants.SUCCESS for m in mensajes))

    def test_post_desactivar_oficina_al_desmarcar_y_registrar_evento(self):
        res_norte = crear_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        res_sur = crear_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_sur.pk,
        )

        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "operador_id": self.operador_a.pk,
                "oficinas": [self.oficina_norte.pk],
            },
        )
        self.assertRedirects(response, self.url)

        asig_norte = AsignacionOperadorOficina.objects.get(pk=res_norte.asignacion_id)
        asig_sur = AsignacionOperadorOficina.objects.get(pk=res_sur.asignacion_id)
        self.assertTrue(asig_norte.activo)
        self.assertFalse(asig_sur.activo)

        # Oficina Norte no generó eventos extra; Oficina Sur agregó evento DESACTIVACION
        self.assertEqual(asig_norte.eventos.count(), 1)
        eventos_sur = list(asig_sur.eventos.order_by("pk"))
        self.assertEqual(len(eventos_sur), 2)
        self.assertEqual(eventos_sur[0].operacion, EventoAsignacion.Operacion.CREACION)
        self.assertEqual(eventos_sur[1].operacion, EventoAsignacion.Operacion.DESACTIVACION)
        self.assertTrue(eventos_sur[1].activo_anterior)
        self.assertFalse(eventos_sur[1].activo_nuevo)
        self.assertEqual(eventos_sur[1].actor_id, self.admin.pk)

    def test_post_reactivar_oficina_previamente_desactivada_conserva_pk_y_evento(self):
        res = crear_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        desactivar_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        asig = AsignacionOperadorOficina.objects.get(pk=res.asignacion_id)
        self.assertFalse(asig.activo)

        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {
                "operador_id": self.operador_a.pk,
                "oficinas": [self.oficina_norte.pk],
            },
        )
        self.assertRedirects(response, self.url)

        self.assertEqual(
            AsignacionOperadorOficina.objects.filter(
                operador=self.operador_a, oficina=self.oficina_norte
            ).count(),
            1,
        )
        asig.refresh_from_db()
        self.assertTrue(asig.activo)

        operaciones = list(asig.eventos.order_by("pk").values_list("operacion", "activo_anterior", "activo_nuevo"))
        self.assertEqual(
            operaciones,
            [
                ("CREACION", None, True),
                ("DESACTIVACION", True, False),
                ("REACTIVACION", False, True),
            ],
        )

    def test_post_desmarcar_todas_las_oficinas_deja_operador_sin_asignar(self):
        crear_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        self.client.force_login(self.admin)
        response = self.client.post(
            self.url,
            {"operador_id": self.operador_a.pk},
        )
        self.assertRedirects(response, self.url)
        self.assertFalse(
            AsignacionOperadorOficina.objects.filter(operador=self.operador_a, activo=True).exists()
        )

        get_resp = self.client.get(self.url, {"q": "ana.operadora"})
        operador_ctx = get_resp.context["operadores"][0]
        self.assertEqual(operador_ctx.asignaciones_activas, [])
        self.assertIsNotNone(operador_ctx.ultimo_evento)
        self.assertEqual(
            operador_ctx.ultimo_evento.operacion, EventoAsignacion.Operacion.DESACTIVACION
        )

    def test_post_rechaza_operador_inactivo_y_usuarios_no_operadores(self):
        self.client.force_login(self.admin)
        for destino in (self.operador_inactivo.pk, self.recepcion.pk, self.admin.pk, 999999):
            with self.subTest(operador_id=destino):
                response = self.client.post(
                    self.url,
                    {
                        "operador_id": destino,
                        "oficinas": [self.oficina_norte.pk],
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(AsignacionOperadorOficina.objects.count(), 0)
                self.assertEqual(EventoAsignacion.objects.count(), 0)
                mensajes = list(response.context["messages"])
                self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_post_rechaza_oficina_inactiva_o_inexistente_sin_persistir_cambios(self):
        self.client.force_login(self.admin)
        for oficinas_payload in (
            [self.oficina_norte.pk, self.oficina_inactiva.pk],
            [self.oficina_norte.pk, 999999],
        ):
            with self.subTest(oficinas=oficinas_payload):
                response = self.client.post(
                    self.url,
                    {
                        "operador_id": self.operador_a.pk,
                        "oficinas": oficinas_payload,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(AsignacionOperadorOficina.objects.count(), 0)
                self.assertEqual(EventoAsignacion.objects.count(), 0)
                mensajes = list(response.context["messages"])
                self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_servicio_desactivar_y_sincronizar_validaciones_y_check_constraint(self):
        # Inexistente no crea registros ni eventos
        res_inexistente = desactivar_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        self.assertEqual(res_inexistente.estado, EstadoAsignacion.ASIGNACION_INEXISTENTE)
        self.assertIsNone(res_inexistente.asignacion_id)
        self.assertEqual(EventoAsignacion.objects.count(), 0)

        # Creación -> desactivación -> segunda desactivación idempotente (YA_INACTIVA)
        creada = crear_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        desactivada = desactivar_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        self.assertEqual(desactivada.estado, EstadoAsignacion.DESACTIVADA)
        self.assertEqual(desactivada.asignacion_id, creada.asignacion_id)
        self.assertIsNotNone(desactivada.evento_id)

        ya_inactiva = desactivar_asignacion(
            actor=self.admin,
            operador_id=self.operador_a.pk,
            oficina_id=self.oficina_norte.pk,
        )
        self.assertEqual(ya_inactiva.estado, EstadoAsignacion.YA_INACTIVA)
        self.assertIsNone(ya_inactiva.evento_id)
        self.assertEqual(EventoAsignacion.objects.count(), 2)

        # Actor sin rol administrador rechazado
        with self.assertRaises(PermissionDenied):
            desactivar_asignacion(
                actor=self.recepcion,
                operador_id=self.operador_a.pk,
                oficina_id=self.oficina_norte.pk,
            )
        with self.assertRaises(PermissionDenied):
            sincronizar_asignaciones_operador(
                actor=self.recepcion,
                operador_id=self.operador_a.pk,
                oficina_ids=[self.oficina_norte.pk],
            )

        # Oficina inactiva rechazada a nivel de servicio de sincronización
        with self.assertRaises(ValidationError):
            sincronizar_asignaciones_operador(
                actor=self.admin,
                operador_id=self.operador_a.pk,
                oficina_ids=[self.oficina_norte.pk, self.oficina_inactiva.pk],
            )

        # CheckConstraint de PostgreSQL valida combinaciones inválidas de DESACTIVACION
        asignacion = AsignacionOperadorOficina.objects.get(pk=creada.asignacion_id)
        for anterior, nuevo in ((None, False), (False, False), (True, True), (False, True)):
            evento_invalido = EventoAsignacion(
                asignacion=asignacion,
                actor=self.admin,
                operacion=EventoAsignacion.Operacion.DESACTIVACION,
                activo_anterior=anterior,
                activo_nuevo=nuevo,
            )
            with self.subTest(anterior=anterior, nuevo=nuevo):
                self.assert_rechazo_postgresql(
                    lambda: models.Model.save(evento_invalido, force_insert=True),
                    "23514",
                    "oficinas_eventoasignacion_estados_coherentes",
                )
