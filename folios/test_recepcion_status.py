"""Pruebas del tablero Status de disponibilidad de oficinas para Recepción."""

from uuid import uuid4

from django.urls import reverse

from oficinas.models import Oficina
from oficinas.services import crear_asignacion, desactivar_asignacion
from oficinas.testing import CatalogosPostgreSQLTestCase
from tramites.models import Tramite
from usuarios.models import Usuario

from .models import Folio
from .services import registrar_folio
from .services_disponibilidad import pausar_operador, reanudar_operador
from .services_inicio import iniciar_atencion
from .services_llamado import llamar_siguiente
from .services_recepcion_acciones import cerrar_por_ausencia
from .services_resolucion import finalizar_atencion


class RecepcionStatusOficinasTests(CatalogosPostgreSQLTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_user(
            username="admin_status", first_name="Admin Status", rol=Usuario.Rol.ADMINISTRADOR
        )
        cls.recepcion = Usuario.objects.create_user(
            username="recepcion_status", first_name="Sofía Recepción", rol=Usuario.Rol.RECEPCION
        )
        cls.op1 = Usuario.objects.create_user(
            username="op_status_1", first_name="Operador Uno", rol=Usuario.Rol.OPERADOR
        )
        cls.op2 = Usuario.objects.create_user(
            username="op_status_2", first_name="Operador Dos", rol=Usuario.Rol.OPERADOR
        )
        cls.op3 = Usuario.objects.create_user(
            username="op_status_3", first_name="Operador Tres", rol=Usuario.Rol.OPERADOR
        )

        cls.oficina_catastro = Oficina.objects.create(nombre="Catastro", activo=True)
        cls.oficina_registro = Oficina.objects.create(nombre="Registro Civil", activo=True)
        cls.oficina_vialidad = Oficina.objects.create(nombre="Vialidad", activo=True)
        cls.oficina_inactiva = Oficina.objects.create(nombre="Oficina Inactiva", activo=False)

        cls.tramite_catastro = Tramite.objects.create(
            nombre="Avalúo", oficina=cls.oficina_catastro, activo=True
        )
        cls.tramite_registro = Tramite.objects.create(
            nombre="Acta", oficina=cls.oficina_registro, activo=True
        )
        cls.tramite_vialidad = Tramite.objects.create(
            nombre="Licencia", oficina=cls.oficina_vialidad, activo=True
        )

    def setUp(self):
        self.url = reverse("usuarios:recepcion_status")

    def _registrar(self, oficina, tramite, nombre="Ciudadano"):
        res = registrar_folio(
            actor=self.recepcion,
            nombre_completo=nombre,
            oficina_id=oficina.pk,
            tramite_id=tramite.pk,
        )
        return Folio.objects.get(pk=res.folio_id)

    def test_url_resolucion_y_menu_lateral_recepcion(self):
        self.assertEqual(self.url, "/recepcion/status/")
        self.client.force_login(self.recepcion)

        resp_nueva = self.client.get(reverse("usuarios:recepcion"))
        self.assertContains(resp_nueva, f'href="{self.url}"')

        resp_status = self.client.get(self.url)
        self.assertEqual(resp_status.status_code, 200)
        self.assertTemplateUsed(resp_status, "recepcion/status.html")
        self.assertContains(resp_status, 'aria-current="page">Status</a>')
        self.assertContains(resp_status, "Status de oficinas")

    def test_acceso_anonimo_redirige_a_login(self):
        self.assertRedirects(self.client.get(self.url), reverse("usuarios:login"))

    def test_acceso_roles_no_recepcion_prohibido(self):
        for usuario in (self.op1, self.admin):
            with self.subTest(rol=usuario.rol):
                self.client.force_login(usuario)
                self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_acceso_recepcion_inactiva_cierra_sesion_y_redirige(self):
        inactiva = Usuario.objects.create_user(
            username="recepcion_status_inactiva", rol=Usuario.Rol.RECEPCION
        )
        self.client.force_login(inactiva)
        Usuario.objects.filter(pk=inactiva.pk).update(is_active=False)
        self.assertRedirects(self.client.get(self.url), reverse("usuarios:login"))

    def test_post_rechazado_405_y_cabecera_no_store(self):
        self.client.force_login(self.recepcion)
        self.assertEqual(self.client.post(self.url).status_code, 405)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_excluye_oficinas_inactivas_y_ordena_alfabeticamente(self):
        self.client.force_login(self.recepcion)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        nombres = [item["oficina"].nombre for item in response.context["oficinas_status"]]
        self.assertEqual(nombres, ["Catastro", "Registro Civil", "Vialidad"])
        self.assertNotContains(response, "Oficina Inactiva")
        self.assertEqual(response.context["resumen"]["total_oficinas"], 3)

    def test_calculo_estados_disponible_en_pausa_y_sin_operadores(self):
        # Catastro: 1 operador activo sin pausa -> Disponible
        crear_asignacion(actor=self.admin, operador_id=self.op1.pk, oficina_id=self.oficina_catastro.pk)

        # Registro Civil: 1 operador activo pero en pausa -> En pausa
        crear_asignacion(actor=self.admin, operador_id=self.op2.pk, oficina_id=self.oficina_registro.pk)
        pausar_operador(actor=self.op2, motivo="Descanso reglamentario", solicitud_id=uuid4())

        # Vialidad: tuvo asignación desactivada y un operador inactivo -> Sin operadores
        crear_asignacion(actor=self.admin, operador_id=self.op3.pk, oficina_id=self.oficina_vialidad.pk)
        desactivar_asignacion(actor=self.admin, operador_id=self.op3.pk, oficina_id=self.oficina_vialidad.pk)
        op_inactivo = Usuario.objects.create_user(username="op_inactivo_vial", rol=Usuario.Rol.OPERADOR)
        crear_asignacion(actor=self.admin, operador_id=op_inactivo.pk, oficina_id=self.oficina_vialidad.pk)
        Usuario.objects.filter(pk=op_inactivo.pk).update(is_active=False)

        self.client.force_login(self.recepcion)
        response = self.client.get(self.url)
        por_nombre = {item["oficina"].nombre: item for item in response.context["oficinas_status"]}

        self.assertEqual(por_nombre["Catastro"]["disponibilidad"], "disponible")
        self.assertEqual(por_nombre["Catastro"]["disponibilidad_label"], "Disponible")
        self.assertEqual(por_nombre["Registro Civil"]["disponibilidad"], "en_pausa")
        self.assertEqual(por_nombre["Registro Civil"]["disponibilidad_label"], "En pausa")
        self.assertEqual(por_nombre["Vialidad"]["disponibilidad"], "sin_operadores")
        self.assertEqual(por_nombre["Vialidad"]["disponibilidad_label"], "Sin operadores")
        self.assertEqual(por_nombre["Vialidad"]["operadores_total"], 0)

        resumen = response.context["resumen"]
        self.assertEqual(resumen["total_oficinas"], 3)
        self.assertEqual(resumen["disponibles"], 1)
        self.assertEqual(resumen["en_pausa"], 1)
        self.assertEqual(resumen["sin_operadores"], 1)
        self.assertEqual(resumen["sin_disponibilidad"], 2)

    def test_oficina_con_un_operador_en_pausa_y_otro_activo_sigue_disponible(self):
        crear_asignacion(actor=self.admin, operador_id=self.op1.pk, oficina_id=self.oficina_catastro.pk)
        crear_asignacion(actor=self.admin, operador_id=self.op2.pk, oficina_id=self.oficina_catastro.pk)
        res_pausa = pausar_operador(actor=self.op2, motivo="Pausa breve", solicitud_id=uuid4())

        self.client.force_login(self.recepcion)
        resp = self.client.get(self.url)
        catastro = next(i for i in resp.context["oficinas_status"] if i["oficina"].pk == self.oficina_catastro.pk)
        self.assertEqual(catastro["disponibilidad"], "disponible")
        self.assertEqual(catastro["operadores_total"], 2)
        self.assertEqual(catastro["operadores_disponibles"], 1)
        self.assertEqual(catastro["operadores_en_pausa"], 1)

        # Al reanudar la pausa, ambos operadores quedan disponibles
        reanudar_operador(actor=self.op2, pausa_id=res_pausa.pausa_id, solicitud_id=uuid4())
        resp2 = self.client.get(self.url)
        catastro2 = next(i for i in resp2.context["oficinas_status"] if i["oficina"].pk == self.oficina_catastro.pk)
        self.assertEqual(catastro2["operadores_disponibles"], 2)
        self.assertEqual(catastro2["operadores_en_pausa"], 0)

    def test_conteo_operadores_disponibles_en_atencion_y_en_pausa(self):
        for op in (self.op1, self.op2, self.op3):
            crear_asignacion(actor=self.admin, operador_id=op.pk, oficina_id=self.oficina_catastro.pk)

        # op1 toma e inicia un folio (en atención), op2 pausa (en pausa), op3 queda libre (disponible)
        folio = self._registrar(self.oficina_catastro, self.tramite_catastro, "Ciudadano Activo")
        llamar_siguiente(actor=self.op1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.op1, folio_id=folio.pk, solicitud_id=uuid4())
        pausar_operador(actor=self.op2, motivo="Comida", solicitud_id=uuid4())

        self.client.force_login(self.recepcion)
        resp = self.client.get(self.url)
        catastro = next(i for i in resp.context["oficinas_status"] if i["oficina"].pk == self.oficina_catastro.pk)
        self.assertEqual(catastro["disponibilidad"], "disponible")
        self.assertEqual(catastro["operadores_total"], 3)
        self.assertEqual(catastro["operadores_disponibles"], 1)
        self.assertEqual(catastro["operadores_en_atencion"], 1)
        self.assertEqual(catastro["operadores_en_pausa"], 1)

    def test_conteo_folios_en_espera_y_en_atencion_excluye_cerrados(self):
        crear_asignacion(actor=self.admin, operador_id=self.op1.pk, oficina_id=self.oficina_catastro.pk)
        crear_asignacion(actor=self.admin, operador_id=self.op2.pk, oficina_id=self.oficina_catastro.pk)

        # 1 FINALIZADO (debe excluirse)
        f_fin = self._registrar(self.oficina_catastro, self.tramite_catastro, "Finalizado")
        llamar_siguiente(actor=self.op1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.op1, folio_id=f_fin.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.op1, folio_id=f_fin.pk, solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO, notas_resolucion="OK",
        )

        # 1 DENEGADO (debe excluirse)
        f_den = self._registrar(self.oficina_catastro, self.tramite_catastro, "Denegado")
        llamar_siguiente(actor=self.op1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.op1, folio_id=f_den.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.op1, folio_id=f_den.pk, solicitud_id=uuid4(),
            resultado=Folio.Estado.DENEGADO, notas_resolucion="Falta requisito",
        )

        # 1 AUSENTE (debe excluirse)
        f_aus = self._registrar(self.oficina_catastro, self.tramite_catastro, "Ausente")
        cerrar_por_ausencia(actor=self.recepcion, folio_id=f_aus.pk, motivo="Se retiró")

        # 1 EN_ATENCION (op1) + 1 LLAMADO (op2) -> 2 en atención
        f_atn = self._registrar(self.oficina_catastro, self.tramite_catastro, "En Atención")
        llamar_siguiente(actor=self.op1, solicitud_id=uuid4())
        iniciar_atencion(actor=self.op1, folio_id=f_atn.pk, solicitud_id=uuid4())
        self._registrar(self.oficina_catastro, self.tramite_catastro, "Llamado")
        llamar_siguiente(actor=self.op2, solicitud_id=uuid4())

        # 2 EN_ESPERA en Catastro + 1 EN_ESPERA en Registro Civil
        self._registrar(self.oficina_catastro, self.tramite_catastro, "Espera 1")
        self._registrar(self.oficina_catastro, self.tramite_catastro, "Espera 2")
        self._registrar(self.oficina_registro, self.tramite_registro, "Espera 3")

        self.client.force_login(self.recepcion)
        resp = self.client.get(self.url)
        por_nombre = {i["oficina"].nombre: i for i in resp.context["oficinas_status"]}
        self.assertEqual(por_nombre["Catastro"]["en_espera"], 2)
        self.assertEqual(por_nombre["Catastro"]["en_atencion"], 2)
        self.assertEqual(por_nombre["Registro Civil"]["en_espera"], 1)
        self.assertEqual(por_nombre["Registro Civil"]["en_atencion"], 0)
        self.assertEqual(resp.context["resumen"]["total_en_espera"], 3)

    def test_resumen_global_conserva_totales_al_aplicar_filtros(self):
        crear_asignacion(actor=self.admin, operador_id=self.op1.pk, oficina_id=self.oficina_catastro.pk)
        self._registrar(self.oficina_catastro, self.tramite_catastro, "Espera Catastro")
        self._registrar(self.oficina_registro, self.tramite_registro, "Espera Registro")

        self.client.force_login(self.recepcion)
        resp_filtrado = self.client.get(self.url, {"q": "catastro"})
        self.assertEqual(
            [i["oficina"].nombre for i in resp_filtrado.context["oficinas_status"]],
            ["Catastro"],
        )
        # Resumen sigue reflejando las 3 oficinas activas y los 2 folios en espera totales
        resumen = resp_filtrado.context["resumen"]
        self.assertEqual(resumen["total_oficinas"], 3)
        self.assertEqual(resumen["disponibles"], 1)
        self.assertEqual(resumen["sin_disponibilidad"], 2)
        self.assertEqual(resumen["total_en_espera"], 2)

    def test_filtros_get_q_disponibilidad_y_boton_actualizar(self):
        crear_asignacion(actor=self.admin, operador_id=self.op1.pk, oficina_id=self.oficina_catastro.pk)
        crear_asignacion(actor=self.admin, operador_id=self.op2.pk, oficina_id=self.oficina_registro.pk)
        pausar_operador(actor=self.op2, motivo="Pausa", solicitud_id=uuid4())

        self.client.force_login(self.recepcion)

        resp_q = self.client.get(self.url, {"q": "REGISTRO"})
        self.assertEqual([i["oficina"].nombre for i in resp_q.context["oficinas_status"]], ["Registro Civil"])
        self.assertContains(resp_q, "Limpiar filtros")
        self.assertContains(resp_q, f'href="{self.url}?q=REGISTRO"')

        resp_disp = self.client.get(self.url, {"disponibilidad": "disponible"})
        self.assertEqual([i["oficina"].nombre for i in resp_disp.context["oficinas_status"]], ["Catastro"])

        resp_pausa = self.client.get(self.url, {"disponibilidad": "en_pausa"})
        self.assertEqual([i["oficina"].nombre for i in resp_pausa.context["oficinas_status"]], ["Registro Civil"])

        resp_sin = self.client.get(self.url, {"disponibilidad": "sin_operadores"})
        self.assertEqual([i["oficina"].nombre for i in resp_sin.context["oficinas_status"]], ["Vialidad"])

        resp_vacio = self.client.get(self.url, {"q": "inexistente"})
        self.assertEqual(resp_vacio.context["oficinas_status"], [])
        self.assertContains(resp_vacio, "No se encontraron oficinas activas")

    def test_enlace_acceso_rapido_prefiltrado_hacia_atenciones_del_dia(self):
        f_cat = self._registrar(self.oficina_catastro, self.tramite_catastro, "Ciudadano Catastro")
        self._registrar(self.oficina_registro, self.tramite_registro, "Ciudadano Registro")

        self.client.force_login(self.recepcion)
        resp_status = self.client.get(self.url)
        url_atenciones_cat = f"{reverse('usuarios:recepcion_atenciones')}?oficina={self.oficina_catastro.pk}"
        self.assertContains(resp_status, f'href="{url_atenciones_cat}"')

        resp_atenciones = self.client.get(url_atenciones_cat)
        self.assertEqual(resp_atenciones.status_code, 200)
        self.assertEqual([f.pk for f in resp_atenciones.context["folios"]], [f_cat.pk])

    def test_sin_consultas_n_mas_1_al_crecer_oficinas(self):
        crear_asignacion(actor=self.admin, operador_id=self.op1.pk, oficina_id=self.oficina_catastro.pk)
        crear_asignacion(actor=self.admin, operador_id=self.op2.pk, oficina_id=self.oficina_registro.pk)
        crear_asignacion(actor=self.admin, operador_id=self.op3.pk, oficina_id=self.oficina_vialidad.pk)

        self.client.force_login(self.recepcion)
        with self.assertNumQueries(7):
            # 2 consultas de sesión/usuario (middleware auth) + 5 consultas fijas del tablero
            resp1 = self.client.get(self.url)
        self.assertEqual(resp1.status_code, 200)

        # Agregar 5 oficinas activas más no incrementa el número de consultas
        for idx in range(5):
            Oficina.objects.create(nombre=f"Oficina Extra {idx}", activo=True)
        with self.assertNumQueries(7):
            resp2 = self.client.get(self.url)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.context["resumen"]["total_oficinas"], 8)
