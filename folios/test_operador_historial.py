"""Pruebas del Historial de atenciones y Detalle solo lectura para el Operador."""

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import models
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from oficinas.models import Oficina
from oficinas.services import crear_asignacion
from tramites.models import Tramite

from .models import EventoFolio, Folio
from .presentacion import codigo_folio
from .services import registrar_folio
from .services_inicio import iniciar_atencion
from .services_llamado import llamar_siguiente
from .services_operador_acciones import (
    agregar_nota_atencion,
    cerrar_por_ausencia_operador,
    trasladar_folio_operador,
)
from .services_recepcion_acciones import cerrar_por_ausencia as cerrar_ausencia_recepcion
from .services_resolucion import finalizar_atencion

Usuario = get_user_model()


class OperadorHistorialTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            username="admin_hist",
            password="PasswordSeguro123!",
            first_name="Admin Historial",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.recepcion = Usuario.objects.create_user(
            username="recepcion_hist",
            password="PasswordSeguro123!",
            first_name="Recepción Historial",
            rol=Usuario.Rol.RECEPCION,
        )
        self.operador = Usuario.objects.create_user(
            username="operador_hist",
            password="PasswordSeguro123!",
            first_name="Elena Operadora",
            rol=Usuario.Rol.OPERADOR,
        )
        self.colega = Usuario.objects.create_user(
            username="operador_colega",
            password="PasswordSeguro123!",
            first_name="Marco Colega",
            rol=Usuario.Rol.OPERADOR,
        )
        self.operador_ajeno = Usuario.objects.create_user(
            username="operador_ajeno",
            password="PasswordSeguro123!",
            first_name="Luis Ajeno",
            rol=Usuario.Rol.OPERADOR,
        )

        self.oficina_a = Oficina.objects.create(nombre="Tesorería", activo=True)
        self.oficina_b = Oficina.objects.create(nombre="Catastro", activo=True)
        self.oficina_c = Oficina.objects.create(nombre="Obras Públicas", activo=True)

        self.tramite_a = Tramite.objects.create(
            oficina=self.oficina_a, nombre="Pago predial", activo=True
        )
        self.tramite_b = Tramite.objects.create(
            oficina=self.oficina_b, nombre="Constancia catastral", activo=True
        )
        self.tramite_c = Tramite.objects.create(
            oficina=self.oficina_c, nombre="Permiso de obra", activo=True
        )

        # Operador asignado solo a oficina A; colega asignado a oficina A; ajeno a oficinas B y C
        crear_asignacion(actor=self.admin, operador_id=self.operador.pk, oficina_id=self.oficina_a.pk)
        crear_asignacion(actor=self.admin, operador_id=self.colega.pk, oficina_id=self.oficina_a.pk)
        crear_asignacion(actor=self.admin, operador_id=self.operador_ajeno.pk, oficina_id=self.oficina_b.pk)
        crear_asignacion(actor=self.admin, operador_id=self.operador_ajeno.pk, oficina_id=self.oficina_c.pk)

        self.url_historial = reverse("usuarios:operador_historial")
        self.client = Client()
        self.client.force_login(self.operador)

    def _crear_folio(self, *, oficina, tramite, nombre="Ciudadano Test"):
        res = registrar_folio(
            actor=self.recepcion,
            nombre_completo=nombre,
            correo="ciudadano@example.com",
            telefono="6621112233",
            oficina_id=oficina.pk,
            tramite_id=tramite.pk,
        )
        return Folio.objects.get(pk=res.folio_id)

    def _cerrar_resolucion(
        self,
        *,
        operador,
        oficina,
        tramite,
        nombre,
        resultado=Folio.Estado.FINALIZADO,
        notas="Atención concluida satisfactoriamente.",
        nota_intermedia=None,
    ):
        folio = self._crear_folio(oficina=oficina, tramite=tramite, nombre=nombre)
        llamado = llamar_siguiente(actor=operador, solicitud_id=uuid4())
        self.assertEqual(llamado.folio_id, folio.pk)
        iniciar_atencion(actor=operador, folio_id=folio.pk, solicitud_id=uuid4())
        if nota_intermedia:
            agregar_nota_atencion(
                actor=operador, folio_id=folio.pk, solicitud_id=uuid4(), nota=nota_intermedia
            )
        finalizar_atencion(
            actor=operador,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=resultado,
            notas_resolucion=notas,
        )
        folio.refresh_from_db()
        return folio

    def _cerrar_ausente_operador(self, *, operador, oficina, tramite, nombre, motivo="No se presentó."):
        folio = self._crear_folio(oficina=oficina, tramite=tramite, nombre=nombre)
        llamado = llamar_siguiente(actor=operador, solicitud_id=uuid4())
        self.assertEqual(llamado.folio_id, folio.pk)
        cerrar_por_ausencia_operador(
            actor=operador, folio_id=folio.pk, solicitud_id=uuid4(), motivo=motivo
        )
        folio.refresh_from_db()
        return folio

    def test_anonimo_redirige_a_acceso_en_historial_y_detalle(self):
        folio = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Ana Anónima",
        )
        anon = Client()
        self.assertRedirects(anon.get(self.url_historial), reverse("usuarios:login"))
        url_detalle = reverse("usuarios:operador_detalle_historial", args=[folio.pk])
        self.assertRedirects(anon.get(url_detalle), reverse("usuarios:login"))

    def test_roles_ajenos_reciben_403_en_historial_y_detalle(self):
        folio = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Carlos Rol",
        )
        url_detalle = reverse("usuarios:operador_detalle_historial", args=[folio.pk])
        for usuario in (self.recepcion, self.admin):
            c = Client()
            c.force_login(usuario)
            self.assertEqual(c.get(self.url_historial).status_code, 403)
            self.assertEqual(c.get(url_detalle).status_code, 403)

    def test_operador_inactivo_es_bloqueado(self):
        folio = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Inactivo Test",
        )
        self.operador.is_active = False
        self.operador.save(update_fields=["is_active"])
        self.assertEqual(self.client.get(self.url_historial).status_code, 302)
        url_detalle = reverse("usuarios:operador_detalle_historial", args=[folio.pk])
        self.assertEqual(self.client.get(url_detalle).status_code, 302)

    def test_post_devuelve_405_y_get_incluye_no_store_y_nav_activa(self):
        folio = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Cabecera Test",
        )
        url_detalle = reverse("usuarios:operador_detalle_historial", args=[folio.pk])

        self.assertEqual(self.client.post(self.url_historial).status_code, 405)
        self.assertEqual(self.client.post(url_detalle).status_code, 405)

        resp = self.client.get(self.url_historial)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        self.assertContains(resp, 'href="/operacion/historial/" aria-current="page"')

        resp_det = self.client.get(url_detalle)
        self.assertEqual(resp_det.status_code, 200)
        self.assertIn("no-store", resp_det.headers.get("Cache-Control", ""))

    def test_aislamiento_seguridad_no_expone_oficinas_ajenas_ni_en_lista_ni_en_detalle(self):
        folio_propio = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Visible Tesorería",
        )
        folio_ajeno = self._cerrar_resolucion(
            operador=self.operador_ajeno,
            oficina=self.oficina_c,
            tramite=self.tramite_c,
            nombre="Secreto Obras Públicas",
        )

        resp = self.client.get(self.url_historial)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Visible Tesorería")
        self.assertNotContains(resp, "Secreto Obras Públicas")
        self.assertEqual(resp.context["resumen"]["total"], 1)
        self.assertNotIn(self.oficina_c, resp.context["oficinas_filtro"])

        # Intento de forzar oficina ajena vía querystring no expone nada
        resp_forzado = self.client.get(f"{self.url_historial}?oficina={self.oficina_c.pk}")
        self.assertEqual(resp_forzado.status_code, 200)
        self.assertEqual(len(resp_forzado.context["folios"]), 0)
        self.assertNotContains(resp_forzado, "Secreto Obras Públicas")

        # Acceso directo al detalle de folio ajeno devuelve 404
        url_detalle_ajeno = reverse("usuarios:operador_detalle_historial", args=[folio_ajeno.pk])
        self.assertEqual(self.client.get(url_detalle_ajeno).status_code, 404)

        # Acceso directo al folio propio devuelve 200
        url_detalle_propio = reverse("usuarios:operador_detalle_historial", args=[folio_propio.pk])
        self.assertEqual(self.client.get(url_detalle_propio).status_code, 200)

    def test_folio_trasladado_por_operador_sigue_visible_aunque_cambie_a_oficina_no_asignada(self):
        folio = self._crear_folio(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Ciudadano Trasladado"
        )
        llamar_siguiente(actor=self.operador, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador, folio_id=folio.pk, solicitud_id=uuid4())
        agregar_nota_atencion(
            actor=self.operador,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            nota="Requiere validación catastral previa.",
        )
        trasladar_folio_operador(
            actor=self.operador,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            nueva_oficina_id=self.oficina_b.pk,
            nuevo_tramite_id=self.tramite_b.pk,
            motivo="Se turna a Catastro.",
        )

        # Otro operador en Catastro (oficina NO asignada a self.operador) finaliza el folio
        llamar_siguiente(actor=self.operador_ajeno, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_ajeno, folio_id=folio.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador_ajeno,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Constancia emitida en Catastro.",
        )

        # Visible tanto en alcance por defecto como en alcance=mios
        for query in ("", "?alcance=mios"):
            resp = self.client.get(f"{self.url_historial}{query}")
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "Ciudadano Trasladado")
            self.assertEqual([f.pk for f in resp.context["folios"]], [folio.pk])

        # Detalle accesible y con notas + traslado
        url_detalle = reverse("usuarios:operador_detalle_historial", args=[folio.pk])
        resp_det = self.client.get(url_detalle)
        self.assertEqual(resp_det.status_code, 200)
        self.assertContains(resp_det, "Requiere validación catastral previa.")
        self.assertContains(resp_det, "Constancia emitida en Catastro.")
        self.assertContains(resp_det, "Se turna a Catastro.")

    def test_folio_en_espera_sin_participacion_no_aparece_y_detalle_da_404(self):
        folio_espera = self._crear_folio(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Aún En Espera"
        )
        resp = self.client.get(self.url_historial)
        self.assertNotContains(resp, "Aún En Espera")
        self.assertEqual(resp.context["resumen"]["total"], 0)

        url_detalle = reverse("usuarios:operador_detalle_historial", args=[folio_espera.pk])
        self.assertEqual(self.client.get(url_detalle).status_code, 404)

    def test_resumen_contadores_exactos_y_estables_ante_filtros_busqueda(self):
        self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Uno Finalizado",
            resultado=Folio.Estado.FINALIZADO,
        )
        self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Dos Denegado",
            resultado=Folio.Estado.DENEGADO,
        )
        self._cerrar_ausente_operador(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Tres Ausente",
        )
        folio_rec_aus = self._crear_folio(
            oficina=self.oficina_a, tramite=self.tramite_a, nombre="Cuatro Ausente Recepción"
        )
        cerrar_ausencia_recepcion(
            actor=self.recepcion, folio_id=folio_rec_aus.pk, motivo="Se retiró de sala."
        )

        # Incluso filtrando por estado=FINALIZADO, el resumen refleja el rango completo
        resp = self.client.get(f"{self.url_historial}?estado=FINALIZADO")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["resumen"]["total"], 4)
        self.assertEqual(resp.context["resumen"]["finalizados"], 1)
        self.assertEqual(resp.context["resumen"]["denegados"], 1)
        self.assertEqual(resp.context["resumen"]["ausentes"], 2)
        self.assertEqual(len(resp.context["folios"]), 1)

    def test_filtro_alcance_mios_vs_oficinas(self):
        folio_mio = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Atendido Por Mí",
        )
        folio_colega = self._cerrar_resolucion(
            operador=self.colega,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Atendido Por Colega",
        )

        resp_oficinas = self.client.get(f"{self.url_historial}?alcance=oficinas")
        ids_oficinas = {f.pk for f in resp_oficinas.context["folios"]}
        self.assertEqual(ids_oficinas, {folio_mio.pk, folio_colega.pk})

        resp_mios = self.client.get(f"{self.url_historial}?alcance=mios")
        ids_mios = {f.pk for f in resp_mios.context["folios"]}
        self.assertEqual(ids_mios, {folio_mio.pk})
        self.assertEqual(resp_mios.context["resumen"]["total"], 1)

    def test_filtro_q_por_nombre_codigo_fol_y_uuid(self):
        f1 = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Valeria Quintero",
        )
        self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Pedro Morales",
        )

        # Por nombre parcial case-insensitive
        r_nombre = self.client.get(f"{self.url_historial}?q=valeria")
        self.assertEqual([f.pk for f in r_nombre.context["folios"]], [f1.pk])

        # Por código FOL-XXXXXXXX
        r_codigo = self.client.get(f"{self.url_historial}?q={codigo_folio(f1.pk).lower()}")
        self.assertEqual([f.pk for f in r_codigo.context["folios"]], [f1.pk])

        # Por UUID completo
        r_uuid = self.client.get(f"{self.url_historial}?q={f1.pk}")
        self.assertEqual([f.pk for f in r_uuid.context["folios"]], [f1.pk])

    def test_filtros_oficina_y_estado_combinados(self):
        crear_asignacion(actor=self.admin, operador_id=self.operador.pk, oficina_id=self.oficina_b.pk)
        f_a_fin = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Tesorería Finalizado",
            resultado=Folio.Estado.FINALIZADO,
        )
        f_b_den = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_b,
            tramite=self.tramite_b,
            nombre="Catastro Denegado",
            resultado=Folio.Estado.DENEGADO,
        )

        resp = self.client.get(
            f"{self.url_historial}?oficina={self.oficina_b.pk}&estado=DENEGADO"
        )
        self.assertEqual([f.pk for f in resp.context["folios"]], [f_b_den.pk])
        self.assertNotContains(resp, f_a_fin.nombre_completo)

    def test_filtros_fechas_desde_hasta_y_formato_invalido(self):
        f_reciente = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Cierre Hoy",
        )
        f_antiguo = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Cierre Hace 15 Días",
        )

        # Retroceder timestamps de f_antiguo 15 días atrás preservando coherencia
        hace_15 = timezone.now() - timedelta(days=15)
        f_antiguo.llegada_original = hace_15 - timedelta(minutes=20)
        f_antiguo.inicio_atencion = hace_15 - timedelta(minutes=10)
        models.Model.save(
            f_antiguo, force_update=True, update_fields=["llegada_original", "inicio_atencion"]
        )
        for ev in EventoFolio.objects.filter(folio=f_antiguo):
            ev.fecha = hace_15
            models.Model.save(ev, force_update=True, update_fields=["fecha"])

        # Por defecto (últimos 7 días) solo aparece f_reciente
        resp_default = self.client.get(self.url_historial)
        self.assertEqual([f.pk for f in resp_default.context["folios"]], [f_reciente.pk])

        # Ampliando desde a hace 20 días aparecen ambos
        hoy = timezone.localdate()
        desde_20 = (hoy - timedelta(days=20)).isoformat()
        resp_amplio = self.client.get(f"{self.url_historial}?desde={desde_20}&hasta={hoy.isoformat()}")
        self.assertEqual({f.pk for f in resp_amplio.context["folios"]}, {f_reciente.pk, f_antiguo.pk})

        # Fechas inválidas no generan error 500 y muestran aviso
        resp_inv = self.client.get(f"{self.url_historial}?desde=no-es-fecha&hasta=2026-99-99")
        self.assertEqual(resp_inv.status_code, 200)
        self.assertTrue(resp_inv.context["fecha_invalida"])
        self.assertContains(resp_inv, "formato válido")

    def test_paginacion_25_por_pagina_preserva_filtros_get(self):
        for idx in range(27):
            self._cerrar_resolucion(
                operador=self.operador,
                oficina=self.oficina_a,
                tramite=self.tramite_a,
                nombre=f"Ciudadano Pagina {idx:02d}",
                resultado=Folio.Estado.FINALIZADO,
            )

        resp_p1 = self.client.get(f"{self.url_historial}?alcance=mios&estado=FINALIZADO")
        self.assertEqual(resp_p1.status_code, 200)
        self.assertEqual(len(resp_p1.context["folios"]), 25)
        self.assertEqual(resp_p1.context["page_obj"].paginator.num_pages, 2)
        self.assertContains(resp_p1, "alcance=mios")
        self.assertContains(resp_p1, "estado=FINALIZADO")
        self.assertContains(resp_p1, "page=2")

        resp_p2 = self.client.get(f"{self.url_historial}?alcance=mios&estado=FINALIZADO&page=2")
        self.assertEqual(resp_p2.status_code, 200)
        self.assertEqual(len(resp_p2.context["folios"]), 2)
        self.assertContains(resp_p2, "page=1")

    def test_detalle_historial_solo_lectura_muestra_notas_resolucion_y_eventos_ordenados(self):
        folio = self._cerrar_resolucion(
            operador=self.operador,
            oficina=self.oficina_a,
            tramite=self.tramite_a,
            nombre="Sofía Detalle",
            resultado=Folio.Estado.FINALIZADO,
            nota_intermedia="Se verificó recibo de pago anterior.",
            notas="Trámite concluido y comprobante entregado.",
        )

        url_detalle = reverse("usuarios:operador_detalle_historial", args=[folio.pk])
        resp = self.client.get(url_detalle)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, codigo_folio(folio.pk))
        self.assertContains(resp, "Sofía Detalle")
        self.assertContains(resp, "Se verificó recibo de pago anterior.")
        self.assertContains(resp, "Trámite concluido y comprobante entregado.")
        self.assertContains(resp, "Nota de atención")
        self.assertContains(resp, "Resolución")

        # Eventos más recientes primero (RESOLUCION antes que CREACION)
        operaciones = [ev.operacion for ev in resp.context["eventos"]]
        self.assertEqual(operaciones[0], EventoFolio.Operacion.RESOLUCION)
        self.assertEqual(operaciones[-1], EventoFolio.Operacion.CREACION)

        # Solo lectura: no incluye acciones de mutación sobre folios
        self.assertNotContains(resp, 'action="/operacion/finalizar/"')
        self.assertNotContains(resp, 'action="/operacion/nota/"')
        self.assertNotContains(resp, 'action="/operacion/trasladar/"')
        self.assertNotContains(resp, 'action="/operacion/ausente/"')

    def test_detalle_folio_inexistente_devuelve_404(self):
        url = reverse("usuarios:operador_detalle_historial", args=[uuid4()])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_historial_sin_consultas_n_mas_1(self):
        for idx in range(2):
            self._cerrar_resolucion(
                operador=self.operador,
                oficina=self.oficina_a,
                tramite=self.tramite_a,
                nombre=f"Base {idx}",
            )
        with self.assertNumQueries(7):
            resp1 = self.client.get(self.url_historial)
            self.assertEqual(resp1.status_code, 200)
            self.assertEqual(len(resp1.context["folios"]), 2)

        for idx in range(10):
            self._cerrar_resolucion(
                operador=self.operador,
                oficina=self.oficina_a,
                tramite=self.tramite_a,
                nombre=f"Extra {idx}",
            )
        with self.assertNumQueries(7):
            resp2 = self.client.get(self.url_historial)
            self.assertEqual(resp2.status_code, 200)
            self.assertEqual(len(resp2.context["folios"]), 12)
