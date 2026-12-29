"""Pruebas del Tablero de Resumen Operativo (/administracion/) para el Administrador."""

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import models
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from folios.models import EventoFolio, Folio, PausaOperador
from folios.services import registrar_folio
from folios.services_disponibilidad import pausar_operador, reanudar_operador
from folios.services_inicio import iniciar_atencion
from folios.services_llamado import llamar_siguiente
from folios.services_operador_acciones import (
    cerrar_por_ausencia_operador,
    trasladar_folio_operador,
)
from folios.services_recepcion_acciones import cerrar_por_ausencia as cerrar_ausencia_recepcion
from folios.services_resolucion import finalizar_atencion
from oficinas.models import Oficina
from oficinas.services import crear_asignacion
from tramites.models import Tramite

Usuario = get_user_model()


class AdminResumenOperativoTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            username="admin_resumen",
            password="PasswordSeguro123!",
            first_name="Admin Resumen",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.recepcion = Usuario.objects.create_user(
            username="recepcion_resumen",
            password="PasswordSeguro123!",
            first_name="Recepción Resumen",
            rol=Usuario.Rol.RECEPCION,
        )
        self.operador_a = Usuario.objects.create_user(
            username="operador_res_a",
            password="PasswordSeguro123!",
            first_name="Operador A",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_b = Usuario.objects.create_user(
            username="operador_res_b",
            password="PasswordSeguro123!",
            first_name="Operador B",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_inactivo = Usuario.objects.create_user(
            username="operador_res_inactivo",
            password="PasswordSeguro123!",
            first_name="Operador Inactivo",
            rol=Usuario.Rol.OPERADOR,
            is_active=False,
        )

        self.oficina_a = Oficina.objects.create(nombre="Tesorería", activo=True)
        self.oficina_b = Oficina.objects.create(nombre="Catastro", activo=True)
        self.oficina_inactiva = Oficina.objects.create(nombre="Archivo Histórico", activo=False)

        self.tramite_a = Tramite.objects.create(
            oficina=self.oficina_a, nombre="Pago de predial", activo=True
        )
        self.tramite_b = Tramite.objects.create(
            oficina=self.oficina_b, nombre="Constancia catastral", activo=True
        )
        self.tramite_inactivo = Tramite.objects.create(
            oficina=self.oficina_a, nombre="Trámite inactivo", activo=False
        )

        crear_asignacion(actor=self.admin, operador_id=self.operador_a.pk, oficina_id=self.oficina_a.pk)
        crear_asignacion(actor=self.admin, operador_id=self.operador_b.pk, oficina_id=self.oficina_b.pk)

        self.url = reverse("usuarios:administracion")
        self.client = Client()
        self.client.force_login(self.admin)

    def _crear_folio(self, *, oficina, tramite, nombre="Ciudadano Resumen"):
        res = registrar_folio(
            actor=self.recepcion,
            nombre_completo=nombre,
            correo="ciudadano@example.com",
            telefono="6620001122",
            oficina_id=oficina.pk,
            tramite_id=tramite.pk,
        )
        return Folio.objects.get(pk=res.folio_id)

    def _cerrar_resolucion(
        self, *, operador, oficina, tramite, nombre, resultado=Folio.Estado.FINALIZADO
    ):
        folio = self._crear_folio(oficina=oficina, tramite=tramite, nombre=nombre)
        llamar_siguiente(actor=operador, solicitud_id=uuid4())
        iniciar_atencion(actor=operador, folio_id=folio.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=operador,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=resultado,
            notas_resolucion="Resolución registrada en prueba.",
        )
        folio.refresh_from_db()
        return folio

    def test_anonimo_redirige_a_acceso(self):
        resp = Client().get(self.url)
        self.assertRedirects(resp, reverse("usuarios:login"))

    def test_roles_ajenos_reciben_403(self):
        for usuario in (self.recepcion, self.operador_a):
            c = Client()
            c.force_login(usuario)
            self.assertEqual(c.get(self.url).status_code, 403)

    def test_administrador_inactivo_es_bloqueado(self):
        self.admin.is_active = False
        self.admin.save(update_fields=["is_active"])
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)

    def test_post_devuelve_405_y_get_incluye_no_store_y_nav_activa(self):
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "administracion/resumen.html")
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        self.assertContains(resp, "Resumen operativo")
        self.assertContains(resp, 'href="/administracion/" aria-current="page"')

    def test_rango_por_defecto_es_hoy_local_y_excluye_dias_anteriores(self):
        hoy = timezone.localdate()
        self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="Folio Hoy")
        folio_ayer = self._crear_folio(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Folio Ayer"
        )

        # Mover folio_ayer 2 días atrás respetando coherencia temporal
        hace_dos_dias = timezone.now() - timedelta(days=2)
        folio_ayer.llegada_original = hace_dos_dias
        models.Model.save(folio_ayer, force_update=True, update_fields=["llegada_original"])
        for ev in EventoFolio.objects.filter(folio=folio_ayer):
            ev.fecha = hace_dos_dias
            models.Model.save(ev, force_update=True, update_fields=["fecha"])

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["fecha_desde"], hoy)
        self.assertEqual(resp.context["fecha_hasta"], hoy)
        self.assertEqual(resp.context["kpis"]["total"], 1)

    def test_filtros_desde_y_hasta_incluyen_periodo_ampliado(self):
        hoy = timezone.localdate()
        self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="Hoy")
        folio_antiguo = self._crear_folio(
            oficina=self.oficina_b, tramite=self.tramite_b, nombre="Hace 5 Días"
        )
        hace_5 = timezone.now() - timedelta(days=5)
        folio_antiguo.llegada_original = hace_5
        models.Model.save(folio_antiguo, force_update=True, update_fields=["llegada_original"])
        for ev in EventoFolio.objects.filter(folio=folio_antiguo):
            ev.fecha = hace_5
            models.Model.save(ev, force_update=True, update_fields=["fecha"])

        desde_7 = (hoy - timedelta(days=6)).isoformat()
        resp = self.client.get(f"{self.url}?desde={desde_7}&hasta={hoy.isoformat()}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["kpis"]["total"], 2)
        self.assertTrue(resp.context["hay_filtros"])

    def test_fechas_invalidas_y_fechas_invertidas_se_normalizan_sin_500(self):
        hoy = timezone.localdate()

        resp_inv = self.client.get(f"{self.url}?desde=invalida&hasta=2026-99-99")
        self.assertEqual(resp_inv.status_code, 200)
        self.assertTrue(resp_inv.context["fecha_invalida"])
        self.assertEqual(resp_inv.context["fecha_desde"], hoy)
        self.assertEqual(resp_inv.context["fecha_hasta"], hoy)
        self.assertContains(resp_inv, "formato válido")

        desde_mayor = hoy.isoformat()
        hasta_menor = (hoy - timedelta(days=3)).isoformat()
        resp_swap = self.client.get(f"{self.url}?desde={desde_mayor}&hasta={hasta_menor}")
        self.assertEqual(resp_swap.status_code, 200)
        self.assertTrue(resp_swap.context["fechas_invertidas"])
        self.assertEqual(resp_swap.context["fecha_desde"], hoy - timedelta(days=3))
        self.assertEqual(resp_swap.context["fecha_hasta"], hoy)
        self.assertContains(resp_swap, "ajustó automáticamente")

    def test_kpis_por_estado_y_tasa_finalizacion_exactos(self):
        # Sin datos: tasa 0% y espera "-"
        resp_vacio = self.client.get(self.url)
        self.assertEqual(resp_vacio.context["kpis"]["total"], 0)
        self.assertEqual(resp_vacio.context["kpis"]["tasa_finalizacion"], "0%")
        self.assertEqual(resp_vacio.context["kpis"]["espera_promedio_texto"], "-")

        # 2 finalizados, 1 denegado, 1 ausente (operador), 1 ausente (recepción) -> 5 cerrados (2/5 = 40%)
        self._cerrar_resolucion(
            operador=self.operador_a,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Fin 1",
            resultado=Folio.Estado.FINALIZADO,
        )
        self._cerrar_resolucion(
            operador=self.operador_a,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Fin 2",
            resultado=Folio.Estado.FINALIZADO,
        )
        self._cerrar_resolucion(
            operador=self.operador_a,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Den 1",
            resultado=Folio.Estado.DENEGADO,
        )
        f_aus_op = self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="Aus Op")
        llamar_siguiente(actor=self.operador_a, solicitud_id=uuid4())
        cerrar_por_ausencia_operador(
            actor=self.operador_a, folio_id=f_aus_op.pk, solicitud_id=uuid4(), motivo="No acudió."
        )
        f_aus_rec = self._crear_folio(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Aus Rec"
        )
        cerrar_ausencia_recepcion(
            actor=self.recepcion, folio_id=f_aus_rec.pk, motivo="Se retiró."
        )

        # 1 EN_ATENCION (operador_a), 1 LLAMADO (operador_b), 1 EN_ESPERA (oficina_a)
        f_en_at = self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="En Atención")
        llamar_siguiente(actor=self.operador_a, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_a, folio_id=f_en_at.pk, solicitud_id=uuid4())

        self._crear_folio(oficina=self.oficina_b, tramite=self.tramite_b, nombre="Llamado B")
        llamar_siguiente(actor=self.operador_b, solicitud_id=uuid4())

        self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="En Espera A")

        resp = self.client.get(self.url)
        kpis = resp.context["kpis"]
        self.assertEqual(kpis["total"], 8)
        self.assertEqual(kpis["en_espera"], 1)
        self.assertEqual(kpis["llamado"], 1)
        self.assertEqual(kpis["en_atencion"], 1)
        self.assertEqual(kpis["finalizados"], 2)
        self.assertEqual(kpis["denegados"], 1)
        self.assertEqual(kpis["ausentes"], 2)
        self.assertEqual(kpis["cerrados"], 5)
        self.assertEqual(kpis["tasa_finalizacion"], "40%")

    def test_tiempo_promedio_de_espera_calculado_en_postgresql(self):
        # Folio 1: espera de 10 min; Folio 2: espera de 20 min -> promedio 15 min
        f1 = self._cerrar_resolucion(
            operador=self.operador_a,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Espera 10",
        )
        f2 = self._cerrar_resolucion(
            operador=self.operador_b,
            oficina=self.oficina_b,
            tramite=self.tramite_b,
            nombre="Espera 20",
        )
        base = timezone.localtime().replace(hour=9, minute=0, second=0, microsecond=0)
        f1.llegada_original = base
        f1.inicio_atencion = base + timedelta(minutes=10)
        models.Model.save(f1, force_update=True, update_fields=["llegada_original", "inicio_atencion"])

        f2.llegada_original = base
        f2.inicio_atencion = base + timedelta(minutes=20)
        models.Model.save(f2, force_update=True, update_fields=["llegada_original", "inicio_atencion"])

        resp = self.client.get(self.url)
        self.assertEqual(resp.context["kpis"]["espera_promedio_texto"], "15 min")
        self.assertContains(resp, "15 min")

    def test_conteo_de_traslados_y_cierres_por_ausencia_en_periodo(self):
        f_tras = self._crear_folio(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Folio Traslado"
        )
        llamar_siguiente(actor=self.operador_a, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_a, folio_id=f_tras.pk, solicitud_id=uuid4())
        trasladar_folio_operador(
            actor=self.operador_a,
            folio_id=f_tras.pk,
            solicitud_id=uuid4(),
            nueva_oficina_id=self.oficina_b.pk,
            nuevo_tramite_id=self.tramite_b.pk,
            motivo="Corresponde a Catastro.",
        )

        f_aus = self._crear_folio(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Folio Ausente"
        )
        cerrar_ausencia_recepcion(
            actor=self.recepcion, folio_id=f_aus.pk, motivo="No se encontró en sala."
        )

        resp = self.client.get(self.url)
        kpis = resp.context["kpis"]
        self.assertEqual(kpis["traslados"], 1)
        self.assertEqual(kpis["cierres_ausencia"], 1)

        filas_por_id = {f["oficina"].pk: f for f in resp.context["desglose_oficinas"]}
        self.assertEqual(filas_por_id[self.oficina_b.pk]["traslados"], 1)
        self.assertEqual(filas_por_id[self.oficina_a.pk]["traslados"], 0)

    def test_conteo_de_pausas_del_periodo_y_pausas_abiertas_en_vivo(self):
        # Pausa 1 cerrada hoy (operador A)
        p1 = pausar_operador(actor=self.operador_a, solicitud_id=uuid4(), motivo="Comida breve")
        reanudar_operador(actor=self.operador_a, solicitud_id=uuid4(), pausa_id=p1.pausa_id)

        # Pausa 2 abierta actualmente (operador B)
        pausar_operador(actor=self.operador_b, solicitud_id=uuid4(), motivo="Reunión interna")

        # Pausa 3 cerrada hace 10 días (fuera del rango por defecto de hoy)
        p3_res = pausar_operador(actor=self.operador_a, solicitud_id=uuid4(), motivo="Pausa antigua")
        reanudar_operador(actor=self.operador_a, solicitud_id=uuid4(), pausa_id=p3_res.pausa_id)
        p3 = PausaOperador.objects.get(pk=p3_res.pausa_id)
        hace_10 = timezone.now() - timedelta(days=10)
        p3.inicio = hace_10
        p3.fin = hace_10 + timedelta(minutes=15)
        models.Model.save(p3, force_update=True, update_fields=["inicio", "fin"])

        resp = self.client.get(self.url)
        self.assertEqual(resp.context["kpis"]["pausas_periodo"], 2)
        self.assertEqual(resp.context["kpis"]["pausas_abiertas"], 1)
        self.assertEqual(resp.context["estado_vivo"]["operadores_en_pausa"], 1)

    def test_filtro_por_oficina_acota_kpis_tabla_y_pausas(self):
        self._cerrar_resolucion(
            operador=self.operador_a,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Folio A",
            resultado=Folio.Estado.FINALIZADO,
        )
        self._cerrar_resolucion(
            operador=self.operador_b,
            oficina=self.oficina_b,
            tramite=self.tramite_b,
            nombre="Folio B",
            resultado=Folio.Estado.DENEGADO,
        )
        pausar_operador(actor=self.operador_b, solicitud_id=uuid4(), motivo="Pausa B")

        resp = self.client.get(f"{self.url}?oficina={self.oficina_a.pk}")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["kpis"]["total"], 1)
        self.assertEqual(resp.context["kpis"]["finalizados"], 1)
        self.assertEqual(resp.context["kpis"]["denegados"], 0)
        self.assertEqual(resp.context["kpis"]["pausas_abiertas"], 0)
        self.assertEqual(len(resp.context["desglose_oficinas"]), 1)
        self.assertEqual(resp.context["desglose_oficinas"][0]["oficina"].pk, self.oficina_a.pk)

    def test_desglose_por_oficina_y_estado_vivo_con_accesos_rapidos(self):
        self._crear_folio(oficina=self.oficina_a, tramite=self.tramite_a, nombre="Espera A")
        pausar_operador(actor=self.operador_a, solicitud_id=uuid4(), motivo="Descanso")

        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

        estado_vivo = resp.context["estado_vivo"]
        self.assertEqual(estado_vivo["oficinas_activas"], 2)
        self.assertEqual(estado_vivo["tramites_activos"], 2)
        self.assertEqual(estado_vivo["operadores_activos"], 2)
        self.assertEqual(estado_vivo["operadores_en_pausa"], 1)

        # Oficina inactiva sin movimiento no aparece en la tabla
        oficinas_tabla_ids = [f["oficina"].pk for f in resp.context["desglose_oficinas"]]
        self.assertNotIn(self.oficina_inactiva.pk, oficinas_tabla_ids)

        filas = {f["oficina"].pk: f for f in resp.context["desglose_oficinas"]}
        self.assertEqual(filas[self.oficina_a.pk]["registrados"], 1)
        self.assertEqual(filas[self.oficina_a.pk]["operadores_activos"], 1)
        self.assertEqual(filas[self.oficina_a.pk]["operadores_en_pausa"], 1)

        # Accesos rápidos presentes
        self.assertContains(resp, reverse("oficinas:gestion_oficinas"))
        self.assertContains(resp, reverse("tramites:gestion_tramites"))
        self.assertContains(resp, reverse("usuarios:gestion_usuarios"))
        self.assertContains(resp, reverse("usuarios:gestion_asignaciones"))

    def test_sin_consultas_n_mas_1_al_crecer_oficinas_y_folios(self):
        self._cerrar_resolucion(
            operador=self.operador_a,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Base 1",
        )
        with self.assertNumQueries(11):
            r1 = self.client.get(self.url)
            self.assertEqual(r1.status_code, 200)

        # Agregar 5 oficinas nuevas con trámites y 10 folios nuevos
        for i in range(5):
            of = Oficina.objects.create(nombre=f"Oficina Extra {i}", activo=True)
            tr = Tramite.objects.create(oficina=of, nombre=f"Trámite Extra {i}", activo=True)
            self._crear_folio(oficina=of, tramite=tr, nombre=f"Extra A {i}")
            self._crear_folio(oficina=of, tramite=tr, nombre=f"Extra B {i}")

        with self.assertNumQueries(11):
            r2 = self.client.get(self.url)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.context["kpis"]["total"], 11)
