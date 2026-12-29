"""Pruebas de seguimiento en modo consulta para Recepción: Atenciones del día y Detalle."""

from datetime import datetime, time, timedelta
from unittest.mock import patch
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from oficinas.models import Oficina
from oficinas.services import crear_asignacion
from oficinas.testing import CatalogosPostgreSQLTestCase
from tramites.models import Tramite
from usuarios.models import Usuario

from .models import EventoFolio, Folio
from .services import registrar_folio
from .services_inicio import iniciar_atencion
from .services_llamado import llamar_siguiente
from .services_resolucion import finalizar_atencion
from .views_recepcion import codigo_folio


class RecepcionSeguimientoTests(CatalogosPostgreSQLTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_user(
            username="admin_seg", first_name="Admin Seguimiento", rol=Usuario.Rol.ADMINISTRADOR
        )
        cls.recepcion = Usuario.objects.create_user(
            username="recepcion_seg", first_name="María Recepción", rol=Usuario.Rol.RECEPCION
        )
        cls.otra_recepcion = Usuario.objects.create_user(
            username="recepcion_dos", first_name="Elena Recepción", rol=Usuario.Rol.RECEPCION
        )
        cls.operador1 = Usuario.objects.create_user(
            username="operador_uno", first_name="Carlos Operador", rol=Usuario.Rol.OPERADOR
        )
        cls.operador2 = Usuario.objects.create_user(
            username="operador_dos", first_name="Lucía Operadora", rol=Usuario.Rol.OPERADOR
        )

        cls.oficina_norte = Oficina.objects.create(nombre="Oficina Norte", activo=True)
        cls.oficina_sur = Oficina.objects.create(nombre="Oficina Sur", activo=True)
        cls.tramite_licencia = Tramite.objects.create(
            nombre="Licencia Nueva", oficina=cls.oficina_norte, activo=True
        )
        cls.tramite_acta = Tramite.objects.create(
            nombre="Acta de Nacimiento", oficina=cls.oficina_sur, activo=True
        )

        crear_asignacion(actor=cls.admin, operador_id=cls.operador1.pk, oficina_id=cls.oficina_norte.pk)
        crear_asignacion(actor=cls.admin, operador_id=cls.operador2.pk, oficina_id=cls.oficina_sur.pk)

    def setUp(self):
        self.url_lista = reverse("usuarios:recepcion_atenciones")

    def _registrar_en(self, instante, *, nombre="Ciudadano", oficina=None, tramite=None, correo="", telefono=""):
        oficina = oficina or self.oficina_norte
        tramite = tramite or self.tramite_licencia
        with patch("folios.services.timezone.now", return_value=instante):
            res = registrar_folio(
                actor=self.recepcion,
                nombre_completo=nombre,
                correo=correo,
                telefono=telefono,
                oficina_id=oficina.pk,
                tramite_id=tramite.pk,
            )
        return Folio.objects.get(pk=res.folio_id)

    def test_url_resolucion_y_menu_lateral_recepcion(self):
        self.assertEqual(self.url_lista, "/recepcion/atenciones/")
        self.client.force_login(self.recepcion)

        resp_nueva = self.client.get(reverse("usuarios:recepcion"))
        self.assertContains(resp_nueva, f'href="{self.url_lista}"')
        self.assertContains(resp_nueva, "Atenciones del día")

        resp_lista = self.client.get(self.url_lista)
        self.assertEqual(resp_lista.status_code, 200)
        self.assertTemplateUsed(resp_lista, "recepcion/atenciones_dia.html")
        self.assertContains(resp_lista, 'aria-current="page">Atenciones del día</a>')

    def test_acceso_anonimo_redirige_a_login(self):
        folio = self._registrar_en(timezone.now(), nombre="Anonimo Test")
        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])

        self.assertRedirects(self.client.get(self.url_lista), reverse("usuarios:login"))
        self.assertRedirects(self.client.get(detalle_url), reverse("usuarios:login"))

    def test_acceso_roles_no_recepcion_prohibido(self):
        folio = self._registrar_en(timezone.now(), nombre="Rol Test")
        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])

        for usuario in (self.operador1, self.admin):
            with self.subTest(rol=usuario.rol):
                self.client.force_login(usuario)
                self.assertEqual(self.client.get(self.url_lista).status_code, 403)
                self.assertEqual(self.client.get(detalle_url).status_code, 403)

    def test_acceso_recepcion_inactiva_cierra_sesion_y_redirige(self):
        folio = self._registrar_en(timezone.now(), nombre="Inactiva Test")
        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])

        inactiva = Usuario.objects.create_user(
            username="recepcion_desactivada", rol=Usuario.Rol.RECEPCION
        )
        self.client.force_login(inactiva)
        Usuario.objects.filter(pk=inactiva.pk).update(is_active=False)

        self.assertRedirects(self.client.get(self.url_lista), reverse("usuarios:login"))
        self.assertRedirects(self.client.get(detalle_url), reverse("usuarios:login"))

    def test_metodos_post_rechazados_405_y_sin_cache(self):
        folio = self._registrar_en(timezone.now(), nombre="Solo Lectura")
        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])

        self.client.force_login(self.recepcion)
        for url in (self.url_lista, detalle_url):
            self.assertEqual(self.client.post(url).status_code, 405)
            self.assertIn("no-store", self.client.get(url).headers["Cache-Control"])

    def test_filtra_exactamente_por_dia_local_america_hermosillo(self):
        tz_local = timezone.get_current_timezone()
        hoy_local = timezone.localdate()
        ayer_local = hoy_local - timedelta(days=1)

        # Ayer 23:59 hora local Hermosillo (= hoy 06:59 UTC): DEBE EXCLUIRSE
        instante_ayer_tarde = timezone.make_aware(datetime.combine(ayer_local, time(23, 59)), tz_local)
        # Hoy 00:05 hora local Hermosillo: DEBE INCLUIRSE
        instante_hoy_temprano = timezone.make_aware(datetime.combine(hoy_local, time(0, 5)), tz_local)
        # Hoy 19:30 hora local Hermosillo (= mañana 02:30 UTC): DEBE INCLUIRSE
        instante_hoy_noche = timezone.make_aware(datetime.combine(hoy_local, time(19, 30)), tz_local)

        folio_ayer = self._registrar_en(instante_ayer_tarde, nombre="Ciudadano de Ayer")
        folio_hoy_1 = self._registrar_en(instante_hoy_temprano, nombre="Ciudadano Temprano")
        folio_hoy_2 = self._registrar_en(instante_hoy_noche, nombre="Ciudadano Noche")

        self.client.force_login(self.recepcion)
        response = self.client.get(self.url_lista)
        self.assertEqual(response.status_code, 200)

        # Ordenados del más reciente al más antiguo y sin folio de ayer
        folios_ctx = list(response.context["folios"])
        self.assertEqual([f.pk for f in folios_ctx], [folio_hoy_2.pk, folio_hoy_1.pk])
        self.assertNotIn(folio_ayer, folios_ctx)
        self.assertEqual(response.context["conteos"]["total"], 2)
        self.assertNotContains(response, "Ciudadano de Ayer")

    def test_contadores_del_dia_por_estado_y_preservacion_con_filtros(self):
        tz_local = timezone.get_current_timezone()
        hoy = timezone.localdate()
        base = timezone.make_aware(datetime.combine(hoy, time(9, 0)), tz_local)

        # 1. Folio FINALIZADO (oficina Norte, operador 1)
        f_fin = self._registrar_en(base, nombre="Ciudadano Finalizado", oficina=self.oficina_norte, tramite=self.tramite_licencia)
        llamar_siguiente(actor=self.operador1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador1, folio_id=f_fin.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador1, folio_id=f_fin.pk, solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO, notas_resolucion="Trámite concluido satisfactoriamente.",
        )

        # 2. Folio DENEGADO (oficina Norte, operador 1)
        f_den = self._registrar_en(base + timedelta(minutes=1), nombre="Ciudadano Denegado", oficina=self.oficina_norte, tramite=self.tramite_licencia)
        llamar_siguiente(actor=self.operador1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador1, folio_id=f_den.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador1, folio_id=f_den.pk, solicitud_id=uuid4(),
            resultado=Folio.Estado.DENEGADO, notas_resolucion="Documentación incompleta.",
        )

        # 3. Folio EN_ATENCION (oficina Norte, operador 1)
        f_atn = self._registrar_en(base + timedelta(minutes=2), nombre="Ciudadano En Atención", oficina=self.oficina_norte, tramite=self.tramite_licencia)
        llamar_siguiente(actor=self.operador1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador1, folio_id=f_atn.pk, solicitud_id=uuid4())

        # 4. Folio LLAMADO (oficina Sur, operador 2)
        self._registrar_en(base + timedelta(minutes=3), nombre="Ciudadano Llamado", oficina=self.oficina_sur, tramite=self.tramite_acta)
        llamar_siguiente(actor=self.operador2, solicitud_id=uuid4())

        # 5. Folio EN_ESPERA (oficina Sur)
        self._registrar_en(base + timedelta(minutes=4), nombre="Ciudadano En Espera", oficina=self.oficina_sur, tramite=self.tramite_acta)

        self.client.force_login(self.recepcion)

        # Sin filtros: 5 folios y contadores exactos
        resp = self.client.get(self.url_lista)
        conteos = resp.context["conteos"]
        self.assertEqual(conteos["total"], 5)
        self.assertEqual(conteos["en_espera"], 1)
        self.assertEqual(conteos["llamado"], 1)
        self.assertEqual(conteos["en_atencion"], 1)
        self.assertEqual(conteos["finalizado"], 1)
        self.assertEqual(conteos["denegado"], 1)
        self.assertEqual(conteos["cerrados"], 2)

        # Con filtro por estado: la tabla muestra 1 fila, pero los contadores del día conservan el universo total
        resp_filtrado = self.client.get(self.url_lista, {"estado": Folio.Estado.DENEGADO})
        self.assertEqual([f.pk for f in resp_filtrado.context["folios"]], [f_den.pk])
        self.assertEqual(resp_filtrado.context["conteos"], conteos)

    def test_filtros_get_por_nombre_y_codigo_folio(self):
        ahora = timezone.now()
        f1 = self._registrar_en(ahora - timedelta(minutes=2), nombre="Roberto Gómez")
        f2 = self._registrar_en(ahora - timedelta(minutes=1), nombre="Patricia Salazar")

        self.client.force_login(self.recepcion)

        resp_nombre = self.client.get(self.url_lista, {"q": "patricia"})
        self.assertEqual([f.pk for f in resp_nombre.context["folios"]], [f2.pk])
        self.assertContains(resp_nombre, "Limpiar filtros")

        # Búsqueda por código FOL-XXXXXXXX
        resp_codigo = self.client.get(self.url_lista, {"q": codigo_folio(f1.pk)})
        self.assertEqual([f.pk for f in resp_codigo.context["folios"]], [f1.pk])

        # Búsqueda por prefijo UUID en minúsculas
        resp_uuid = self.client.get(self.url_lista, {"q": str(f1.pk)[:8].lower()})
        self.assertEqual([f.pk for f in resp_uuid.context["folios"]], [f1.pk])

    def test_filtros_get_por_oficina_tramite_estado_y_combinados(self):
        ahora = timezone.now()
        f_norte = self._registrar_en(
            ahora - timedelta(minutes=3), nombre="Persona Norte",
            oficina=self.oficina_norte, tramite=self.tramite_licencia,
        )
        f_sur = self._registrar_en(
            ahora - timedelta(minutes=2), nombre="Persona Sur",
            oficina=self.oficina_sur, tramite=self.tramite_acta,
        )
        llamar_siguiente(actor=self.operador2, solicitud_id=uuid4())

        self.client.force_login(self.recepcion)

        resp_oficina = self.client.get(self.url_lista, {"oficina": self.oficina_norte.pk})
        self.assertEqual([f.pk for f in resp_oficina.context["folios"]], [f_norte.pk])

        resp_tramite = self.client.get(self.url_lista, {"tramite": self.tramite_acta.pk})
        self.assertEqual([f.pk for f in resp_tramite.context["folios"]], [f_sur.pk])

        resp_estado = self.client.get(self.url_lista, {"estado": Folio.Estado.LLAMADO})
        self.assertEqual([f.pk for f in resp_estado.context["folios"]], [f_sur.pk])

        resp_combinado = self.client.get(
            self.url_lista,
            {
                "q": "persona",
                "oficina": self.oficina_sur.pk,
                "tramite": self.tramite_acta.pk,
                "estado": Folio.Estado.LLAMADO,
            },
        )
        self.assertEqual([f.pk for f in resp_combinado.context["folios"]], [f_sur.pk])

        resp_sin_resultados = self.client.get(
            self.url_lista,
            {"oficina": self.oficina_norte.pk, "estado": Folio.Estado.FINALIZADO},
        )
        self.assertEqual(list(resp_sin_resultados.context["folios"]), [])
        self.assertContains(resp_sin_resultados, "No se encontraron atenciones del día")

    def test_detalle_atencion_en_espera_sin_contacto_ni_notas(self):
        folio = self._registrar_en(
            timezone.now(), nombre="Sofía Herrera", correo="", telefono=""
        )
        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])

        self.client.force_login(self.recepcion)
        response = self.client.get(detalle_url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "recepcion/detalle_atencion.html")

        self.assertContains(response, "← Volver a Atenciones del día")
        self.assertContains(response, self.url_lista)
        self.assertContains(response, codigo_folio(folio.pk))
        self.assertContains(response, "Sofía Herrera")
        self.assertContains(response, "No proporcionado")
        self.assertContains(response, "María Recepción")
        self.assertContains(response, self.oficina_norte.nombre)
        self.assertContains(response, self.tramite_licencia.nombre)
        self.assertContains(response, "Sin asignar")
        self.assertContains(response, "Pendiente de iniciar")
        self.assertContains(response, "Todavía no hay notas de atención.")
        self.assertEqual(len(response.context["eventos"]), 1)
        self.assertEqual(response.context["eventos"][0].operacion, EventoFolio.Operacion.CREACION)

    def test_detalle_atencion_en_atencion_muestra_operador_inicio_e_historial_ordenado(self):
        folio = self._registrar_en(
            timezone.now() - timedelta(minutes=10),
            nombre="Miguel Torres",
            correo="miguel@example.test",
            telefono="6621234567",
        )
        llamar_siguiente(actor=self.operador1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador1, folio_id=folio.pk, solicitud_id=uuid4())

        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])
        self.client.force_login(self.recepcion)
        response = self.client.get(detalle_url)
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Miguel Torres")
        self.assertContains(response, "miguel@example.test")
        self.assertContains(response, "6621234567")
        self.assertContains(response, "Carlos Operador")
        self.assertContains(response, "En atención")
        self.assertContains(response, "Todavía no hay notas de atención.")

        operaciones = [e.operacion for e in response.context["eventos"]]
        self.assertEqual(
            operaciones,
            [
                EventoFolio.Operacion.INICIO,
                EventoFolio.Operacion.LLAMADO,
                EventoFolio.Operacion.CREACION,
            ],
        )

    def test_detalle_atencion_resuelto_muestra_notas_resolucion_e_historial_completo(self):
        folio = self._registrar_en(
            timezone.now() - timedelta(minutes=15),
            nombre="Valeria Mendoza",
            correo="valeria@example.test",
            telefono="6629876543",
        )
        llamar_siguiente(actor=self.operador1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador1, folio_id=folio.pk, solicitud_id=uuid4())
        nota = "Se entregó licencia renovada y comprobante sellado."
        finalizar_atencion(
            actor=self.operador1,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion=nota,
        )

        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])
        self.client.force_login(self.recepcion)
        response = self.client.get(detalle_url)
        self.assertEqual(response.status_code, 200)

        self.assertContains(response, "Finalizado")
        self.assertContains(response, nota)
        self.assertNotContains(response, "Todavía no hay notas de atención.")
        self.assertContains(response, "Carlos Operador")

        eventos = response.context["eventos"]
        self.assertEqual(
            [e.operacion for e in eventos],
            [
                EventoFolio.Operacion.RESOLUCION,
                EventoFolio.Operacion.INICIO,
                EventoFolio.Operacion.LLAMADO,
                EventoFolio.Operacion.CREACION,
            ],
        )
        # Cada evento tiene su oficina mostrada
        for evento in eventos:
            self.assertEqual(evento.oficina_mostrada.pk, self.oficina_norte.pk)

    def test_detalle_atencion_denegado_y_consulta_por_otra_cuenta_recepcion(self):
        folio = self._registrar_en(
            timezone.now() - timedelta(minutes=5),
            nombre="Andrés Ramírez",
            oficina=self.oficina_sur,
            tramite=self.tramite_acta,
        )
        llamar_siguiente(actor=self.operador2, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador2, folio_id=folio.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador2,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.DENEGADO,
            notas_resolucion="Falta identificación oficial vigente.",
        )

        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])
        self.client.force_login(self.otra_recepcion)
        response = self.client.get(detalle_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Denegado")
        self.assertContains(response, "Falta identificación oficial vigente.")
        self.assertContains(response, "Lucía Operadora")

    def test_detalle_folio_inexistente_404_y_enlace_desde_confirmacion(self):
        self.client.force_login(self.recepcion)

        # Folio inexistente devuelve 404
        self.assertEqual(
            self.client.get(reverse("usuarios:recepcion_detalle_atencion", args=[uuid4()])).status_code,
            404,
        )

        # Confirmación de nueva atención enlaza al detalle del folio recién creado
        folio = self._registrar_en(timezone.now(), nombre="Fernanda Ruiz")
        confirmacion_url = reverse("usuarios:recepcion_confirmacion", args=[folio.pk])
        detalle_url = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])
        resp_confirmacion = self.client.get(confirmacion_url)
        self.assertEqual(resp_confirmacion.status_code, 200)
        self.assertContains(resp_confirmacion, detalle_url)
        self.assertContains(resp_confirmacion, "Ver detalle de la atención")
