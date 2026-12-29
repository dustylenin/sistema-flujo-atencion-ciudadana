"""Pruebas del Registro de actividad unificado (/administracion/registro-actividad/)."""

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import models
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from oficinas.models import EventoAsignacion, Oficina
from oficinas.services import crear_asignacion, desactivar_asignacion, reactivar_asignacion
from tramites.models import Tramite

from .models import EventoDisponibilidad, EventoFolio, Folio
from .presentacion import codigo_folio
from .services import registrar_folio
from .services_admin_folios import reasignar_folio_admin, restaurar_folio_admin
from .services_disponibilidad import pausar_operador, reanudar_operador
from .services_inicio import iniciar_atencion
from .services_llamado import llamar_siguiente
from .services_operador_acciones import agregar_nota_atencion
from .services_resolucion import finalizar_atencion

Usuario = get_user_model()


class AdminRegistroActividadTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            username="admin_act",
            password="PasswordSeguro123!",
            first_name="Admin Bitácora",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.recepcion = Usuario.objects.create_user(
            username="recepcion_act",
            password="PasswordSeguro123!",
            first_name="Clara Recepción",
            rol=Usuario.Rol.RECEPCION,
        )
        self.operador_1 = Usuario.objects.create_user(
            username="operador_act_1",
            password="PasswordSeguro123!",
            first_name="Mateo Operador",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_2 = Usuario.objects.create_user(
            username="operador_act_2",
            password="PasswordSeguro123!",
            first_name="Nadia Operadora",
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

        self.url = reverse("usuarios:admin_registro_actividad")
        self.client = Client()
        self.client.force_login(self.admin)

    def _crear_folio(self, *, oficina=None, tramite=None, nombre="Ciudadano Actividad"):
        oficina = oficina or self.oficina_a
        tramite = tramite or self.tramite_a
        res = registrar_folio(
            actor=self.recepcion,
            nombre_completo=nombre,
            correo="ciudadano@example.com",
            telefono="6621234567",
            oficina_id=oficina.pk,
            tramite_id=tramite.pk,
        )
        return Folio.objects.get(pk=res.folio_id)

    def test_anonimo_redirige_a_acceso(self):
        resp = Client().get(self.url)
        self.assertRedirects(resp, reverse("usuarios:login"))

    def test_roles_no_admin_reciben_403(self):
        for usuario in (self.recepcion, self.operador_1):
            c = Client()
            c.force_login(usuario)
            self.assertEqual(c.get(self.url).status_code, 403)

    def test_administrador_inactivo_es_bloqueado(self):
        self.admin.is_active = False
        self.admin.save(update_fields=["is_active"])
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_post_devuelve_405_y_get_incluye_no_store_y_nav_activa(self):
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "administracion/registro_actividad.html")
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        self.assertContains(
            resp, 'href="/administracion/registro-actividad/" aria-current="page"'
        )

    def test_consolidacion_de_las_tres_fuentes_y_orden_cronologico_descendente(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        folio = self._crear_folio(nombre="Ciudadano Consolidado")
        llamar_siguiente(actor=self.operador_1, solicitud_id=uuid4())
        pausa = pausar_operador(
            actor=self.operador_1, solicitud_id=uuid4(), motivo="Pausa breve de refrigerio"
        )
        reanudar_operador(actor=self.operador_1, solicitud_id=uuid4(), pausa_id=pausa.pausa_id)

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        resumen = resp.context["resumen"]
        self.assertEqual(resumen["asignaciones"], 1)
        self.assertEqual(resumen["folios"], 2)  # CREACION + LLAMADO
        self.assertEqual(resumen["pausas"], 2)  # PAUSA + REANUDACION
        self.assertEqual(resumen["total"], 5)

        eventos = resp.context["eventos"]
        self.assertEqual(len(eventos), 5)
        # Orden descendente por fecha
        fechas = [ev["fecha"] for ev in eventos]
        self.assertEqual(fechas, sorted(fechas, reverse=True))
        categorias_presentes = {ev["categoria"] for ev in eventos}
        self.assertEqual(categorias_presentes, {"folios", "asignaciones", "pausas"})
        self.assertContains(resp, codigo_folio(folio.pk))
        self.assertContains(resp, "Pausa breve de refrigerio")

    def test_filtro_categoria_folios_asignaciones_y_pausas(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        self._crear_folio()
        pausar_operador(actor=self.operador_1, solicitud_id=uuid4(), motivo="Motivo pausa cat")

        for cat, esperado in (("folios", 1), ("asignaciones", 1), ("pausas", 1)):
            resp = self.client.get(f"{self.url}?categoria={cat}")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(len(resp.context["eventos"]), esperado)
            self.assertTrue(all(ev["categoria"] == cat for ev in resp.context["eventos"]))
            # Los contadores del periodo siguen reflejando las 3 categorías
            self.assertEqual(resp.context["resumen"]["total"], 3)

    def test_filtro_q_por_actor_codigo_folio_oficina_y_motivo(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        folio = self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="Andrés Único")
        pausar_operador(
            actor=self.operador_1, solicitud_id=uuid4(), motivo="Incidencia eléctrica en módulo"
        )

        # Por código FOL-XXXXXXXX
        r_cod = self.client.get(f"{self.url}?q={codigo_folio(folio.pk)}")
        self.assertEqual(len(r_cod.context["eventos"]), 1)
        self.assertEqual(r_cod.context["eventos"][0]["folio_codigo"], codigo_folio(folio.pk))

        # Por motivo de pausa
        r_mot = self.client.get(f"{self.url}?q=eléctrica")
        self.assertEqual(len(r_mot.context["eventos"]), 1)
        self.assertEqual(r_mot.context["eventos"][0]["categoria"], "pausas")

        # Por actor (recepción)
        r_actor = self.client.get(f"{self.url}?q=clara")
        self.assertEqual(len(r_actor.context["eventos"]), 1)
        self.assertEqual(r_actor.context["eventos"][0]["actor_username"], self.recepcion.username)

        # Por oficina
        r_of = self.client.get(f"{self.url}?q=tesorería")
        self.assertGreaterEqual(len(r_of.context["eventos"]), 2)

    def test_filtro_actor_e_integracion_consultar_pausas(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        pausar_operador(
            actor=self.operador_1, solicitud_id=uuid4(), motivo="Capacitación breve"
        )
        pausar_operador(
            actor=self.operador_2, solicitud_id=uuid4(), motivo="Pausa otro operador"
        )

        resp = self.client.get(f"{self.url}?actor={self.operador_1.pk}&categoria=pausas")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["eventos"]), 1)
        self.assertEqual(len(resp.context["pausas_consultadas"]), 1)
        self.assertEqual(resp.context["pausas_consultadas"][0].motivo, "Capacitación breve")
        self.assertContains(resp, "Resumen de pausas de Mateo Operador")
        self.assertNotContains(resp, "Pausa otro operador")

    def test_filtro_oficina_acota_las_tres_fuentes(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        crear_asignacion(actor=self.admin, operador_id=self.operador_2.pk, oficina_id=self.oficina_b.pk)
        f_a = self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="Folio A")
        self._crear_folio(oficina=self.oficina_b, tramite=self.tramite_b, nombre="Folio B")

        # Pausa en contexto de oficina A (con folio A llamado)
        llamar_siguiente(actor=self.operador_1, solicitud_id=uuid4())
        pausar_operador(actor=self.operador_1, solicitud_id=uuid4(), motivo="Pausa en A")

        resp_b = self.client.get(f"{self.url}?oficina={self.oficina_b.pk}")
        self.assertEqual(resp_b.status_code, 200)
        self.assertEqual(resp_b.context["resumen"]["asignaciones"], 1)
        self.assertEqual(resp_b.context["resumen"]["folios"], 1)
        self.assertEqual(resp_b.context["resumen"]["pausas"], 0)
        self.assertNotContains(resp_b, codigo_folio(f_a.pk))

    def test_filtros_fechas_desde_hasta_y_normalizacion_segura(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        ev_antiguo = EventoAsignacion.objects.first()
        hace_15 = timezone.now() - timedelta(days=15)
        ev_antiguo.fecha = hace_15
        models.Model.save(ev_antiguo, force_update=True, update_fields=["fecha"])

        self._crear_folio(nombre="Hoy Reciente")

        # Rango por defecto (últimos 7 días) excluye la asignación de hace 15 días
        r_def = self.client.get(self.url)
        self.assertEqual(r_def.context["resumen"]["asignaciones"], 0)
        self.assertEqual(r_def.context["resumen"]["folios"], 1)

        # Ampliando rango a 20 días aparecen ambos
        hoy = timezone.localdate()
        desde_20 = (hoy - timedelta(days=20)).isoformat()
        r_amp = self.client.get(f"{self.url}?desde={desde_20}&hasta={hoy.isoformat()}")
        self.assertEqual(r_amp.context["resumen"]["asignaciones"], 1)
        self.assertEqual(r_amp.context["resumen"]["folios"], 1)

        # Fechas inválidas e invertidas se normalizan sin 500
        r_inv = self.client.get(f"{self.url}?desde=mala&hasta=2026-99-99")
        self.assertEqual(r_inv.status_code, 200)
        self.assertTrue(r_inv.context["fecha_invalida"])

        r_swap = self.client.get(
            f"{self.url}?desde={hoy.isoformat()}&hasta={(hoy - timedelta(days=3)).isoformat()}"
        )
        self.assertEqual(r_swap.status_code, 200)
        self.assertTrue(r_swap.context["fechas_invertidas"])

    def test_paginacion_25_por_pagina_preserva_querystring(self):
        for i in range(28):
            self._crear_folio(nombre=f"Paginado {i:02d}")

        r1 = self.client.get(f"{self.url}?categoria=folios&oficina={self.oficina_a.pk}")
        self.assertEqual(len(r1.context["eventos"]), 25)
        self.assertEqual(r1.context["page_obj"].paginator.num_pages, 2)
        self.assertContains(r1, "categoria=folios")
        self.assertContains(r1, f"oficina={self.oficina_a.pk}")
        self.assertContains(r1, "page=2")

        r2 = self.client.get(f"{self.url}?categoria=folios&oficina={self.oficina_a.pk}&page=2")
        self.assertEqual(len(r2.context["eventos"]), 3)
        self.assertContains(r2, "page=1")

    def test_datos_modal_detalle_y_enlace_directo_a_detalle_folio(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        folio = self._crear_folio(nombre="Modal Ciudadano")
        llamar_siguiente(actor=self.operador_1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_1, folio_id=folio.pk, solicitud_id=uuid4())
        agregar_nota_atencion(
            actor=self.operador_1,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            nota="Nota visible en modal.",
        )

        resp = self.client.get(self.url)
        self.assertContains(resp, 'id="dialog-detalle-actividad"')
        url_folio = reverse("usuarios:admin_detalle_historial", args=[folio.pk])
        self.assertContains(resp, url_folio)

        detalles = resp.context["detalles_pagina"]
        evento_nota = next(
            d for d in detalles.values() if d["accion"] == "Nota de atención"
        )
        self.assertEqual(evento_nota["folio_codigo"], codigo_folio(folio.pk))
        self.assertEqual(evento_nota["folio_url"], url_folio)
        self.assertEqual(evento_nota["motivo"], "Nota visible en modal.")
        self.assertNotIn("token", str(evento_nota).lower())
        self.assertNotIn("password", str(evento_nota).lower())

    def test_intervenciones_admin_aparecen_en_bitacora_con_resumen(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        folio = self._crear_folio(nombre="Intervención Bitácora")
        llamar_siguiente(actor=self.operador_1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_1, folio_id=folio.pk, solicitud_id=uuid4())
        reasignar_folio_admin(
            actor=self.admin, folio_id=folio.pk, destino="cola", motivo="Devolución administrativa."
        )
        llamar_siguiente(actor=self.operador_1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_1, folio_id=folio.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador_1,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Resuelto.",
        )
        restaurar_folio_admin(
            actor=self.admin, folio_id=folio.pk, motivo="Reapertura autorizada."
        )

        resp = self.client.get(f"{self.url}?categoria=folios")
        self.assertContains(resp, "Reasignación administrativa")
        self.assertContains(resp, "Restauración administrativa")
        self.assertContains(resp, "Restaurado desde Finalizado a En espera")

    def test_sidebar_y_resumen_enlazan_registro_actividad(self):
        resp_resumen = self.client.get(reverse("usuarios:administracion"))
        self.assertContains(resp_resumen, self.url)
        self.assertContains(resp_resumen, "Registro de actividad")

    def test_rango_vacio_muestra_estado_vacio_sin_errores(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["resumen"]["total"], 0)
        self.assertContains(resp, "No se encontraron eventos de actividad")

    def test_sin_consultas_n_mas_1_al_crecer_eventos(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        self._crear_folio(nombre="Base")
        p1 = pausar_operador(actor=self.operador_1, solicitud_id=uuid4(), motivo="Pausa base")
        reanudar_operador(actor=self.operador_1, solicitud_id=uuid4(), pausa_id=p1.pausa_id)

        with self.assertNumQueries(7):
            r1 = self.client.get(self.url)
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.context["resumen"]["total"], 4)

        # Multiplicar eventos en las tres fuentes
        desactivar_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        reactivar_asignacion(actor=self.admin, operador_id=self.operador_1.pk, oficina_id=self.oficina_a.pk)
        crear_asignacion(actor=self.admin, operador_id=self.operador_2.pk, oficina_id=self.oficina_b.pk)
        for i in range(6):
            self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre=f"Lote {i}")
        for i in range(2):
            p = pausar_operador(actor=self.operador_2, solicitud_id=uuid4(), motivo=f"Pausa extra {i}")
            reanudar_operador(actor=self.operador_2, solicitud_id=uuid4(), pausa_id=p.pausa_id)

        with self.assertNumQueries(7):
            r2 = self.client.get(self.url)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.context["resumen"]["total"], 17)
