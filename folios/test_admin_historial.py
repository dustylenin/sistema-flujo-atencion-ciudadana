"""Pruebas del módulo administrativo de Historial e Incidencias e intervenciones."""

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, models, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from oficinas.models import Oficina
from oficinas.services import crear_asignacion, desactivar_asignacion
from tramites.models import Tramite

from .models import EventoFolio, Folio
from .presentacion import codigo_folio
from .services import registrar_folio
from .services_admin_folios import reasignar_folio_admin, restaurar_folio_admin
from .services_inicio import iniciar_atencion
from .services_llamado import llamar_siguiente
from .services_operador_acciones import (
    cerrar_por_ausencia_operador,
    trasladar_folio_operador,
)
from .services_recepcion_acciones import cerrar_por_ausencia as cerrar_ausencia_recepcion
from .services_resolucion import finalizar_atencion

Usuario = get_user_model()


class AdminHistorialBaseTest(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            username="admin_hist_mod",
            password="PasswordSeguro123!",
            first_name="Admin Supervisión",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.recepcion = Usuario.objects.create_user(
            username="recepcion_hist_mod",
            password="PasswordSeguro123!",
            first_name="Recepción Test",
            rol=Usuario.Rol.RECEPCION,
        )
        self.operador_1 = Usuario.objects.create_user(
            username="op_hist_1",
            password="PasswordSeguro123!",
            first_name="Lucía Uno",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_2 = Usuario.objects.create_user(
            username="op_hist_2",
            password="PasswordSeguro123!",
            first_name="Diego Dos",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_otra_of = Usuario.objects.create_user(
            username="op_hist_3",
            password="PasswordSeguro123!",
            first_name="Laura Catastro",
            rol=Usuario.Rol.OPERADOR,
        )

        self.oficina_a = Oficina.objects.create(nombre="Tesorería", activo=True)
        self.oficina_b = Oficina.objects.create(nombre="Catastro", activo=True)

        self.tramite_a = Tramite.objects.create(
            oficina=self.oficina_a, nombre="Pago predial", activo=True
        )
        self.tramite_b = Tramite.objects.create(
            oficina=self.oficina_b, nombre="Constancia catastral", activo=True
        )

        self.asig_op1_a = crear_asignacion(
            actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk
        )
        self.asig_op2_a = crear_asignacion(
            actor=self.admin, operador_id=self.operador_2.pk, oficina_id=self.oficina_a.pk
        )
        self.asig_op3_b = crear_asignacion(
            actor=self.admin, operador_id=self.operador_otra_of.pk, oficina_id=self.oficina_b.pk
        )

        self.url_historial = reverse("usuarios:admin_historial")
        self.client = Client()
        self.client.force_login(self.admin)

    def _crear_folio(self, *, oficina=None, tramite=None, nombre="Ciudadano Admin"):
        oficina = oficina or self.oficina_a
        tramite = tramite or self.tramite_a
        res = registrar_folio(
            actor=self.recepcion,
            nombre_completo=nombre,
            correo="ciudadano@example.com",
            telefono="6621110000",
            oficina_id=oficina.pk,
            tramite_id=tramite.pk,
        )
        return Folio.objects.get(pk=res.folio_id)

    def _preparar_llamado(self, *, operador=None, oficina=None, tramite=None, nombre="Llamado"):
        operador = operador or self.operador_1
        folio = self._crear_folio(oficina=oficina, tramite=tramite, nombre=nombre)
        llamado = llamar_siguiente(actor=operador, solicitud_id=uuid4())
        self.assertEqual(llamado.folio_id, folio.pk)
        folio.refresh_from_db()
        return folio

    def _preparar_en_atencion(self, *, operador=None, oficina=None, tramite=None, nombre="En Atención"):
        operador = operador or self.operador_1
        folio = self._preparar_llamado(
            operador=operador, oficina=oficina, tramite=tramite, nombre=nombre
        )
        iniciar_atencion(actor=operador, folio_id=folio.pk, solicitud_id=uuid4())
        folio.refresh_from_db()
        return folio

    def _cerrar_resolucion(
        self,
        *,
        operador=None,
        oficina=None,
        tramite=None,
        nombre="Cerrado",
        resultado=Folio.Estado.FINALIZADO,
    ):
        operador = operador or self.operador_1
        folio = self._preparar_en_atencion(
            operador=operador, oficina=oficina, tramite=tramite, nombre=nombre
        )
        finalizar_atencion(
            actor=operador,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=resultado,
            notas_resolucion="Resolución de prueba.",
        )
        folio.refresh_from_db()
        return folio


class ControlAccesoYListadoAdminHistorialTests(AdminHistorialBaseTest):
    def test_anonimo_redirige_a_acceso_en_todas_las_rutas(self):
        folio = self._crear_folio()
        anon = Client()
        for url in (
            self.url_historial,
            reverse("usuarios:admin_detalle_historial", args=[folio.pk]),
        ):
            self.assertRedirects(anon.get(url), reverse("usuarios:login"))
        for url in (
            reverse("usuarios:admin_reasignar_folio", args=[folio.pk]),
            reverse("usuarios:admin_restaurar_folio", args=[folio.pk]),
        ):
            self.assertRedirects(anon.post(url, {}), reverse("usuarios:login"))

    def test_roles_no_admin_reciben_403_en_todas_las_rutas(self):
        folio = self._crear_folio()
        for usuario in (self.recepcion, self.operador_1):
            c = Client()
            c.force_login(usuario)
            self.assertEqual(c.get(self.url_historial).status_code, 403)
            self.assertEqual(
                c.get(reverse("usuarios:admin_detalle_historial", args=[folio.pk])).status_code,
                403,
            )
            self.assertEqual(
                c.post(reverse("usuarios:admin_reasignar_folio", args=[folio.pk]), {}).status_code,
                403,
            )
            self.assertEqual(
                c.post(reverse("usuarios:admin_restaurar_folio", args=[folio.pk]), {}).status_code,
                403,
            )

    def test_administrador_inactivo_es_bloqueado_en_servicios_y_vistas(self):
        folio = self._preparar_en_atencion()
        self.admin.is_active = False
        self.admin.save(update_fields=["is_active"])

        with self.assertRaises(PermissionDenied):
            reasignar_folio_admin(
                actor=self.admin, folio_id=folio.pk, destino="cola", motivo="Bloqueado"
            )
        with self.assertRaises(PermissionDenied):
            restaurar_folio_admin(actor=self.admin, folio_id=folio.pk, motivo="Bloqueado")

        self.assertEqual(self.client.get(self.url_historial).status_code, 302)
        self.assertEqual(
            self.client.post(
                reverse("usuarios:admin_reasignar_folio", args=[folio.pk]), {}
            ).status_code,
            302,
        )

    def test_metodos_http_405_y_cabecera_no_store(self):
        folio = self._crear_folio()
        url_detalle = reverse("usuarios:admin_detalle_historial", args=[folio.pk])
        url_reasignar = reverse("usuarios:admin_reasignar_folio", args=[folio.pk])
        url_restaurar = reverse("usuarios:admin_restaurar_folio", args=[folio.pk])

        self.assertEqual(self.client.post(self.url_historial).status_code, 405)
        self.assertEqual(self.client.post(url_detalle).status_code, 405)
        self.assertEqual(self.client.get(url_reasignar).status_code, 405)
        self.assertEqual(self.client.get(url_restaurar).status_code, 405)

        resp_lista = self.client.get(self.url_historial)
        self.assertEqual(resp_lista.status_code, 200)
        self.assertIn("no-store", resp_lista.headers.get("Cache-Control", ""))
        self.assertContains(resp_lista, 'href="/administracion/historial/" aria-current="page"')

        resp_det = self.client.get(url_detalle)
        self.assertEqual(resp_det.status_code, 200)
        self.assertIn("no-store", resp_det.headers.get("Cache-Control", ""))

    def test_detalle_y_acciones_devuelven_404_para_uuid_inexistente(self):
        inexistente = uuid4()
        self.assertEqual(
            self.client.get(reverse("usuarios:admin_detalle_historial", args=[inexistente])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse("usuarios:admin_reasignar_folio", args=[inexistente]), {}).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse("usuarios:admin_restaurar_folio", args=[inexistente]), {}).status_code,
            404,
        )

    def test_pestana_todos_vs_incidencias_incluyendo_operador_desactivado(self):
        f_normal = self._cerrar_resolucion(nombre="Normal Finalizado", resultado=Folio.Estado.FINALIZADO)
        f_denegado = self._cerrar_resolucion(nombre="Folio Denegado", resultado=Folio.Estado.DENEGADO)
        f_ausente = self._crear_folio(nombre="Folio Ausente")
        cerrar_ausencia_recepcion(actor=self.recepcion, folio_id=f_ausente.pk, motivo="No acudió.")

        f_trasladado = self._preparar_en_atencion(nombre="Folio Trasladado")
        trasladar_folio_operador(
            actor=self.operador_1,
            folio_id=f_trasladado.pk,
            solicitud_id=uuid4(),
            nueva_oficina_id=self.oficina_b.pk,
            nuevo_tramite_id=self.tramite_b.pk,
            motivo="Incidencia de oficina.",
        )

        # Folio activo con operador desactivado posteriormente
        f_op_inactivo = self._preparar_en_atencion(
            operador=self.operador_2, nombre="Folio Operador Inactivo"
        )
        self.operador_2.is_active = False
        self.operador_2.save(update_fields=["is_active"])

        resp_todos = self.client.get(f"{self.url_historial}?tab=todos")
        self.assertEqual(
            {f.pk for f in resp_todos.context["folios"]},
            {f_normal.pk, f_denegado.pk, f_ausente.pk, f_trasladado.pk, f_op_inactivo.pk},
        )
        self.assertEqual(resp_todos.context["resumen"]["operadores_inactivos"], 1)

        resp_inc = self.client.get(f"{self.url_historial}?tab=incidencias")
        ids_inc = {f.pk for f in resp_inc.context["folios"]}
        self.assertNotIn(f_normal.pk, ids_inc)
        self.assertEqual(
            ids_inc, {f_denegado.pk, f_ausente.pk, f_trasladado.pk, f_op_inactivo.pk}
        )
        self.assertContains(resp_inc, "Operador inactivo")

        # El detalle muestra la alerta destacada de operador desactivado
        resp_det = self.client.get(
            reverse("usuarios:admin_detalle_historial", args=[f_op_inactivo.pk])
        )
        self.assertTrue(resp_det.context["alerta_operador_inactivo"])
        self.assertContains(resp_det, "Operador responsable desactivado")

    def test_filtros_get_q_oficina_estado_y_rango_fechas(self):
        f_a = self._cerrar_resolucion(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Beatriz Filtro"
        )
        f_b = self._crear_folio(
            oficina=self.oficina_b, tramite=self.tramite_b, nombre="Roberto Catastro"
        )

        # Por nombre, código FOL y UUID
        self.assertEqual(
            [f.pk for f in self.client.get(f"{self.url_historial}?q=beatriz").context["folios"]],
            [f_a.pk],
        )
        self.assertEqual(
            [
                f.pk
                for f in self.client.get(
                    f"{self.url_historial}?q={codigo_folio(f_a.pk)}"
                ).context["folios"]
            ],
            [f_a.pk],
        )
        self.assertEqual(
            [f.pk for f in self.client.get(f"{self.url_historial}?q={f_b.pk}").context["folios"]],
            [f_b.pk],
        )

        # Por oficina y estado
        resp_comb = self.client.get(
            f"{self.url_historial}?oficina={self.oficina_b.pk}&estado=EN_ESPERA"
        )
        self.assertEqual([f.pk for f in resp_comb.context["folios"]], [f_b.pk])

        # Fechas inválidas e invertidas sin 500
        hoy = timezone.localdate()
        resp_inv = self.client.get(f"{self.url_historial}?desde=bad&hasta=2026-99-99")
        self.assertEqual(resp_inv.status_code, 200)
        self.assertTrue(resp_inv.context["fecha_invalida"])

        resp_swap = self.client.get(
            f"{self.url_historial}?desde={hoy.isoformat()}&hasta={(hoy - timedelta(days=2)).isoformat()}"
        )
        self.assertEqual(resp_swap.status_code, 200)
        self.assertTrue(resp_swap.context["fechas_invertidas"])

    def test_paginacion_25_por_pagina_preserva_filtros_get(self):
        for i in range(27):
            self._crear_folio(nombre=f"Ciudadano Admin {i:02d}")

        r1 = self.client.get(f"{self.url_historial}?tab=todos&estado=EN_ESPERA")
        self.assertEqual(len(r1.context["folios"]), 25)
        self.assertEqual(r1.context["page_obj"].paginator.num_pages, 2)
        self.assertContains(r1, "estado=EN_ESPERA")
        self.assertContains(r1, "page=2")

        r2 = self.client.get(f"{self.url_historial}?tab=todos&estado=EN_ESPERA&page=2")
        self.assertEqual(len(r2.context["folios"]), 2)
        self.assertContains(r2, "page=1")

    def test_historial_admin_sin_consultas_n_mas_1(self):
        self._cerrar_resolucion(nombre="Base 1")
        self._crear_folio(nombre="Base 2")

        with self.assertNumQueries(6):
            r1 = self.client.get(self.url_historial)
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(len(r1.context["folios"]), 2)

        for i in range(10):
            self._crear_folio(nombre=f"Extra {i}")

        with self.assertNumQueries(6):
            r2 = self.client.get(self.url_historial)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(len(r2.context["folios"]), 12)


class ReasignacionAdminServiceTests(AdminHistorialBaseTest):
    def test_reasignar_a_cola_desde_en_atencion_conserva_llegada_y_limpia_inicio(self):
        folio = self._preparar_en_atencion(nombre="Volver a Cola")
        llegada_orig = folio.llegada_original
        inicio_previo = folio.inicio_atencion

        res = reasignar_folio_admin(
            actor=self.admin,
            folio_id=folio.pk,
            destino="cola",
            motivo="El operador presentó una emergencia médica.",
        )

        self.assertEqual(res.destino, "cola")
        self.assertEqual(res.estado_nuevo, Folio.Estado.EN_ESPERA)
        self.assertIsNone(res.operador_destino_id)

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
        self.assertIsNone(folio.operador_responsable)
        self.assertIsNone(folio.inicio_atencion)
        self.assertEqual(folio.llegada_original, llegada_orig)

        ev = EventoFolio.objects.get(pk=res.evento_id)
        self.assertEqual(ev.operacion, EventoFolio.Operacion.REASIGNACION_ADMIN)
        self.assertEqual(ev.estado_anterior, Folio.Estado.EN_ATENCION)
        self.assertEqual(ev.estado_nuevo, Folio.Estado.EN_ESPERA)
        self.assertIsNone(ev.operador_responsable)
        self.assertEqual(ev.datos_iniciales["modo"], "cola")
        self.assertEqual(ev.datos_iniciales["operador_anterior_id"], self.operador_1.pk)
        self.assertEqual(ev.datos_iniciales["inicio_atencion_previo"], inicio_previo.isoformat())

    def test_reasignar_a_cola_desde_llamado_exitoso(self):
        folio = self._preparar_llamado(nombre="Llamado a Cola")
        res = reasignar_folio_admin(
            actor=self.admin,
            folio_id=folio.pk,
            destino="cola",
            motivo="Se libera ventanilla.",
        )
        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
        self.assertIsNone(folio.operador_responsable)
        ev = EventoFolio.objects.get(pk=res.evento_id)
        self.assertEqual(ev.estado_anterior, Folio.Estado.LLAMADO)
        self.assertEqual(ev.estado_nuevo, Folio.Estado.EN_ESPERA)

    def test_reasignar_a_otro_operador_desde_llamado_y_en_atencion(self):
        # Caso 1: LLAMADO -> LLAMADO
        f_llamado = self._preparar_llamado(operador=self.operador_1, nombre="Transferir Llamado")
        res1 = reasignar_folio_admin(
            actor=self.admin,
            folio_id=f_llamado.pk,
            destino="operador",
            operador_destino_id=self.operador_2.pk,
            motivo="Cambio de turno en ventanilla.",
        )
        f_llamado.refresh_from_db()
        self.assertEqual(f_llamado.estado, Folio.Estado.LLAMADO)
        self.assertEqual(f_llamado.operador_responsable_id, self.operador_2.pk)
        self.assertIsNone(f_llamado.inicio_atencion)
        ev1 = EventoFolio.objects.get(pk=res1.evento_id)
        self.assertEqual(ev1.operador_responsable_id, self.operador_2.pk)
        self.assertEqual(ev1.asignacion_autorizante_id, self.asig_op2_a.asignacion_id)

        # Caso 2: EN_ATENCION -> EN_ATENCION (iniciamos y devolvemos a operador_1 que ya está libre)
        iniciar_atencion(actor=self.operador_2, folio_id=f_llamado.pk, solicitud_id=uuid4())
        f_llamado.refresh_from_db()
        inicio_at = f_llamado.inicio_atencion

        res2 = reasignar_folio_admin(
            actor=self.admin,
            folio_id=f_llamado.pk,
            destino="operador",
            operador_destino_id=self.operador_1.pk,
            motivo="Operador 1 retoma la atención.",
        )
        f_llamado.refresh_from_db()
        self.assertEqual(f_llamado.estado, Folio.Estado.EN_ATENCION)
        self.assertEqual(f_llamado.operador_responsable_id, self.operador_1.pk)
        self.assertEqual(f_llamado.inicio_atencion, inicio_at)
        ev2 = EventoFolio.objects.get(pk=res2.evento_id)
        self.assertEqual(ev2.estado_anterior, Folio.Estado.EN_ATENCION)
        self.assertEqual(ev2.estado_nuevo, Folio.Estado.EN_ATENCION)

    def test_reasignar_rechaza_operador_ocupado(self):
        f1 = self._preparar_en_atencion(operador=self.operador_1, nombre="Folio 1")
        self._preparar_llamado(operador=self.operador_2, nombre="Folio 2 Ocupa Op2")

        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin,
                folio_id=f1.pk,
                destino="operador",
                operador_destino_id=self.operador_2.pk,
                motivo="Operador destino ocupado.",
            )

    def test_reasignar_rechaza_operador_inactivo_o_no_operador(self):
        f1 = self._preparar_en_atencion(operador=self.operador_1)
        self.operador_2.is_active = False
        self.operador_2.save(update_fields=["is_active"])

        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin,
                folio_id=f1.pk,
                destino="operador",
                operador_destino_id=self.operador_2.pk,
                motivo="Inactivo",
            )
        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin,
                folio_id=f1.pk,
                destino="operador",
                operador_destino_id=self.recepcion.pk,
                motivo="No operador",
            )

    def test_reasignar_rechaza_operador_sin_asignacion_activa_en_oficina(self):
        f1 = self._preparar_en_atencion(operador=self.operador_1)
        # operador_otra_of solo está asignado a Catastro, no a Tesorería
        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin,
                folio_id=f1.pk,
                destino="operador",
                operador_destino_id=self.operador_otra_of.pk,
                motivo="Sin asignación en Tesorería",
            )

        # Desactivar asignación de operador_2 en Tesorería también bloquea
        desactivar_asignacion(
            actor=self.admin, operador_id=self.operador_2.pk, oficina_id=self.oficina_a.pk
        )
        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin,
                folio_id=f1.pk,
                destino="operador",
                operador_destino_id=self.operador_2.pk,
                motivo="Asignación desactivada",
            )

    def test_reasignar_rechaza_mismo_operador_motivo_vacio_y_estados_no_permitidos(self):
        f_at = self._preparar_en_atencion(operador=self.operador_1)
        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin,
                folio_id=f_at.pk,
                destino="operador",
                operador_destino_id=self.operador_1.pk,
                motivo="Mismo operador",
            )
        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin, folio_id=f_at.pk, destino="cola", motivo="   "
            )

        f_espera = self._crear_folio(nombre="En Espera")
        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin, folio_id=f_espera.pk, destino="cola", motivo="No procede"
            )

        finalizar_atencion(
            actor=self.operador_1,
            folio_id=f_at.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Hecho.",
        )
        with self.assertRaises(ValidationError):
            reasignar_folio_admin(
                actor=self.admin, folio_id=f_at.pk, destino="cola", motivo="Ya cerrado"
            )


class RestauracionAdminServiceTests(AdminHistorialBaseTest):
    def test_restaurar_desde_finalizado_denegado_y_ausente_conserva_llegada_original(self):
        f_fin = self._cerrar_resolucion(nombre="Fin Rest", resultado=Folio.Estado.FINALIZADO)
        f_den = self._cerrar_resolucion(nombre="Den Rest", resultado=Folio.Estado.DENEGADO)
        f_aus = self._preparar_llamado(nombre="Aus Rest")
        cerrar_por_ausencia_operador(
            actor=self.operador_1, folio_id=f_aus.pk, solicitud_id=uuid4(), motivo="No estaba."
        )
        f_aus.refresh_from_db()

        for folio, estado_previo in (
            (f_fin, Folio.Estado.FINALIZADO),
            (f_den, Folio.Estado.DENEGADO),
            (f_aus, Folio.Estado.AUSENTE),
        ):
            llegada_orig = folio.llegada_original
            res = restaurar_folio_admin(
                actor=self.admin,
                folio_id=folio.pk,
                motivo=f"Restaurado desde {estado_previo}.",
            )
            self.assertEqual(res.estado_anterior, estado_previo)
            self.assertEqual(res.estado_nuevo, Folio.Estado.EN_ESPERA)

            folio.refresh_from_db()
            self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
            self.assertIsNone(folio.operador_responsable)
            self.assertIsNone(folio.inicio_atencion)
            self.assertEqual(folio.llegada_original, llegada_orig)

            ev = EventoFolio.objects.get(pk=res.evento_id)
            self.assertEqual(ev.operacion, EventoFolio.Operacion.RESTAURACION_ADMIN)
            self.assertEqual(ev.estado_anterior, estado_previo)
            self.assertEqual(ev.estado_nuevo, Folio.Estado.EN_ESPERA)

    def test_restaurar_rechaza_estados_abiertos_y_motivo_vacio(self):
        folio = self._crear_folio()
        with self.assertRaises(ValidationError):
            restaurar_folio_admin(actor=self.admin, folio_id=folio.pk, motivo="Ya abierto")

        llamar_siguiente(actor=self.operador_1, solicitud_id=uuid4())
        with self.assertRaises(ValidationError):
            restaurar_folio_admin(actor=self.admin, folio_id=folio.pk, motivo="En llamado")

        iniciar_atencion(actor=self.operador_1, folio_id=folio.pk, solicitud_id=uuid4())
        with self.assertRaises(ValidationError):
            restaurar_folio_admin(actor=self.admin, folio_id=folio.pk, motivo="En atención")

        finalizar_atencion(
            actor=self.operador_1,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Cerrado.",
        )
        with self.assertRaises(ValidationError):
            restaurar_folio_admin(actor=self.admin, folio_id=folio.pk, motivo="   ")

    def test_restaurar_rechaza_si_oficina_o_tramite_esta_inactivo(self):
        f1 = self._cerrar_resolucion(nombre="Oficina Inactiva")
        self.oficina_a.activo = False
        self.oficina_a.save(update_fields=["activo"])
        with self.assertRaises(ValidationError):
            restaurar_folio_admin(actor=self.admin, folio_id=f1.pk, motivo="Oficina desactivada")

        self.oficina_a.activo = True
        self.oficina_a.save(update_fields=["activo"])
        self.tramite_a.activo = False
        self.tramite_a.save(update_fields=["activo"])
        with self.assertRaises(ValidationError):
            restaurar_folio_admin(actor=self.admin, folio_id=f1.pk, motivo="Trámite desactivado")


class VistasIntervencionYConstraintsTests(AdminHistorialBaseTest):
    def test_vista_post_reasignar_prg_y_errores_validacion(self):
        folio = self._preparar_en_atencion(nombre="UI Reasignar")
        url_detalle = reverse("usuarios:admin_detalle_historial", args=[folio.pk])
        url_reasignar = reverse("usuarios:admin_reasignar_folio", args=[folio.pk])

        # Detalle muestra modal de reasignar y operador_2 como elegible
        resp_get = self.client.get(url_detalle)
        self.assertContains(resp_get, 'id="dialog-reasignar-folio"')
        self.assertNotContains(resp_get, 'id="dialog-restaurar-folio"')
        self.assertEqual([u.pk for u in resp_get.context["operadores_elegibles"]], [self.operador_2.pk])

        # Motivo vacío vuelve a renderizar con modal abierto
        resp_err = self.client.post(
            url_reasignar,
            {"destino": "operador", "operador_destino": self.operador_2.pk, "motivo": "  "},
        )
        self.assertEqual(resp_err.status_code, 200)
        self.assertEqual(resp_err.context["abrir_modal"], "reasignar")

        # Reasignación válida a operador_2
        resp_ok = self.client.post(
            url_reasignar,
            {
                "destino": "operador",
                "operador_destino": self.operador_2.pk,
                "motivo": "Reasignado por carga de trabajo.",
            },
            follow=True,
        )
        self.assertRedirects(resp_ok, url_detalle)
        self.assertContains(resp_ok, "Folio reasignado correctamente")
        self.assertContains(resp_ok, "Reasignación administrativa")
        self.assertContains(resp_ok, "Reasignado por carga de trabajo.")

    def test_vista_post_restaurar_prg_y_errores_validacion(self):
        folio = self._cerrar_resolucion(nombre="UI Restaurar", resultado=Folio.Estado.DENEGADO)
        url_detalle = reverse("usuarios:admin_detalle_historial", args=[folio.pk])
        url_restaurar = reverse("usuarios:admin_restaurar_folio", args=[folio.pk])

        resp_get = self.client.get(url_detalle)
        self.assertContains(resp_get, 'id="dialog-restaurar-folio"')
        self.assertNotContains(resp_get, 'id="dialog-reasignar-folio"')

        resp_err = self.client.post(url_restaurar, {"motivo": ""})
        self.assertEqual(resp_err.status_code, 200)
        self.assertEqual(resp_err.context["abrir_modal"], "restaurar")

        resp_ok = self.client.post(
            url_restaurar,
            {"motivo": "Ciudadano presentó documento faltante."},
            follow=True,
        )
        self.assertRedirects(resp_ok, url_detalle)
        self.assertContains(resp_ok, "Folio restaurado a la cola en espera")
        self.assertContains(resp_ok, "Restauración administrativa")
        self.assertContains(resp_ok, "Restaurado desde Denegado a En espera")

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)

    def test_check_constraints_postgres_para_reasignacion_y_restauracion(self):
        folio = self._preparar_en_atencion()
        ahora = timezone.now() + timedelta(seconds=1)

        # 1. REASIGNACION_ADMIN hacia EN_ESPERA con operador_responsable no nulo viola constraint
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ev = EventoFolio(
                    folio=folio,
                    actor=self.admin,
                    fecha=ahora,
                    operacion=EventoFolio.Operacion.REASIGNACION_ADMIN,
                    estado_anterior=Folio.Estado.EN_ATENCION,
                    estado_nuevo=Folio.Estado.EN_ESPERA,
                    operador_responsable=self.operador_2,
                    asignacion_autorizante=None,
                    oficina_contexto=self.oficina_a,
                    datos_iniciales={"modo": "cola", "motivo": "Inválido"},
                )
                models.Model.save(ev, force_insert=True)

        # 2. REASIGNACION_ADMIN a operador sin asignacion_autorizante viola constraint
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ev = EventoFolio(
                    folio=folio,
                    actor=self.admin,
                    fecha=ahora,
                    operacion=EventoFolio.Operacion.REASIGNACION_ADMIN,
                    estado_anterior=Folio.Estado.EN_ATENCION,
                    estado_nuevo=Folio.Estado.EN_ATENCION,
                    operador_responsable=self.operador_2,
                    asignacion_autorizante=None,
                    oficina_contexto=self.oficina_a,
                    datos_iniciales={"modo": "operador", "motivo": "Sin asignación"},
                )
                models.Model.save(ev, force_insert=True)

        # 3. RESTAURACION_ADMIN desde estado abierto EN_ATENCION viola constraint
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ev = EventoFolio(
                    folio=folio,
                    actor=self.admin,
                    fecha=ahora,
                    operacion=EventoFolio.Operacion.RESTAURACION_ADMIN,
                    estado_anterior=Folio.Estado.EN_ATENCION,
                    estado_nuevo=Folio.Estado.EN_ESPERA,
                    operador_responsable=None,
                    asignacion_autorizante=None,
                    oficina_contexto=self.oficina_a,
                    datos_iniciales={"motivo": "Desde abierto"},
                )
                models.Model.save(ev, force_insert=True)
