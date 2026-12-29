"""Pruebas de acciones operativas de Recepción: edición, traslado y cierre por ausencia."""

from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, models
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
from .services_llamado import EstadoLlamado, llamar_siguiente
from .services_operador import consultar_pendientes_operador
from .services_recepcion_acciones import (
    cerrar_por_ausencia,
    editar_datos_ciudadano,
    trasladar_folio_en_espera,
)
from .services_resolucion import finalizar_atencion


class RecepcionAccionesTests(CatalogosPostgreSQLTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_user(
            username="admin_acc", first_name="Admin Acciones", rol=Usuario.Rol.ADMINISTRADOR
        )
        cls.recepcion = Usuario.objects.create_user(
            username="recepcion_acc", first_name="Marta Recepción", rol=Usuario.Rol.RECEPCION
        )
        cls.operador_norte = Usuario.objects.create_user(
            username="op_norte_acc", first_name="Luis Operador", rol=Usuario.Rol.OPERADOR
        )
        cls.operador_sur = Usuario.objects.create_user(
            username="op_sur_acc", first_name="Clara Operadora", rol=Usuario.Rol.OPERADOR
        )

        cls.oficina_norte = Oficina.objects.create(nombre="Oficina Norte", activo=True)
        cls.oficina_sur = Oficina.objects.create(nombre="Oficina Sur", activo=True)
        cls.oficina_inactiva = Oficina.objects.create(nombre="Oficina Inactiva", activo=False)

        cls.tramite_norte_1 = Tramite.objects.create(
            nombre="Licencia Nueva", oficina=cls.oficina_norte, activo=True
        )
        cls.tramite_norte_2 = Tramite.objects.create(
            nombre="Renovación Licencia", oficina=cls.oficina_norte, activo=True
        )
        cls.tramite_norte_inactivo = Tramite.objects.create(
            nombre="Trámite Desactivado", oficina=cls.oficina_norte, activo=False
        )
        cls.tramite_sur_1 = Tramite.objects.create(
            nombre="Acta de Nacimiento", oficina=cls.oficina_sur, activo=True
        )
        cls.tramite_oficina_inactiva = Tramite.objects.create(
            nombre="Trámite Inactivo Oficina", oficina=cls.oficina_inactiva, activo=True
        )

        crear_asignacion(
            actor=cls.admin, operador_id=cls.operador_norte.pk, oficina_id=cls.oficina_norte.pk
        )
        crear_asignacion(
            actor=cls.admin, operador_id=cls.operador_sur.pk, oficina_id=cls.oficina_sur.pk
        )

    def _crear_folio(
        self,
        *,
        nombre="Juan Pérez",
        correo="juan@example.test",
        telefono="6621112233",
        oficina=None,
        tramite=None,
        instante=None,
    ):
        oficina = oficina or self.oficina_norte
        tramite = tramite or self.tramite_norte_1
        kwargs = dict(
            actor=self.recepcion,
            nombre_completo=nombre,
            correo=correo,
            telefono=telefono,
            oficina_id=oficina.pk,
            tramite_id=tramite.pk,
        )
        if instante is not None:
            with patch("folios.services.timezone.now", return_value=instante):
                res = registrar_folio(**kwargs)
        else:
            res = registrar_folio(**kwargs)
        return Folio.objects.get(pk=res.folio_id)

    def _urls(self, folio_id):
        return {
            "detalle": reverse("usuarios:recepcion_detalle_atencion", args=[folio_id]),
            "editar": reverse("usuarios:recepcion_editar_ciudadano", args=[folio_id]),
            "trasladar": reverse("usuarios:recepcion_trasladar_folio", args=[folio_id]),
            "ausencia": reverse("usuarios:recepcion_cerrar_ausencia", args=[folio_id]),
        }

    def test_acceso_anonimo_y_roles_no_recepcion_prohibido_en_acciones(self):
        folio = self._crear_folio()
        urls = self._urls(folio.pk)

        for key in ("editar", "trasladar", "ausencia"):
            self.assertRedirects(self.client.post(urls[key]), reverse("usuarios:login"))

        for usuario in (self.operador_norte, self.admin):
            self.client.force_login(usuario)
            for key in ("editar", "trasladar", "ausencia"):
                self.assertEqual(self.client.post(urls[key]).status_code, 403)

    def test_metodos_get_rechazados_405_y_folio_inexistente_404(self):
        folio = self._crear_folio()
        urls = self._urls(folio.pk)
        urls_inexistente = self._urls(uuid4())

        self.client.force_login(self.recepcion)
        for key in ("editar", "trasladar", "ausencia"):
            self.assertEqual(self.client.get(urls[key]).status_code, 405)
            self.assertEqual(self.client.post(urls_inexistente[key]).status_code, 404)

    def test_visibilidad_botones_y_modales_segun_estado_del_folio(self):
        folio = self._crear_folio()
        urls = self._urls(folio.pk)
        self.client.force_login(self.recepcion)

        # EN_ESPERA: los 3 botones y modales disponibles
        resp_espera = self.client.get(urls["detalle"])
        self.assertContains(resp_espera, 'id="btn-editar-ciudadano"')
        self.assertContains(resp_espera, 'id="btn-trasladar-folio"')
        self.assertContains(resp_espera, 'id="btn-cerrar-ausencia"')
        self.assertContains(resp_espera, 'id="dialog-editar-ciudadano"')
        self.assertContains(resp_espera, 'id="dialog-trasladar-folio"')
        self.assertContains(resp_espera, 'id="dialog-cerrar-ausencia"')

        # LLAMADO: solo Editar datos
        llamar_siguiente(actor=self.operador_norte, solicitud_id=uuid4())
        resp_llamado = self.client.get(urls["detalle"])
        self.assertContains(resp_llamado, 'id="btn-editar-ciudadano"')
        self.assertNotContains(resp_llamado, 'id="btn-trasladar-folio"')
        self.assertNotContains(resp_llamado, 'id="btn-cerrar-ausencia"')

        # EN_ATENCION: solo Editar datos
        iniciar_atencion(actor=self.operador_norte, folio_id=folio.pk, solicitud_id=uuid4())
        resp_atencion = self.client.get(urls["detalle"])
        self.assertContains(resp_atencion, 'id="btn-editar-ciudadano"')
        self.assertNotContains(resp_atencion, 'id="btn-trasladar-folio"')
        self.assertNotContains(resp_atencion, 'id="btn-cerrar-ausencia"')

        # FINALIZADO: ningún botón operativo
        finalizar_atencion(
            actor=self.operador_norte,
            folio_id=folio.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Concluido correctamente.",
        )
        resp_finalizado = self.client.get(urls["detalle"])
        self.assertNotContains(resp_finalizado, 'id="btn-editar-ciudadano"')
        self.assertNotContains(resp_finalizado, 'id="btn-trasladar-folio"')
        self.assertNotContains(resp_finalizado, 'id="btn-cerrar-ausencia"')

    def test_editar_datos_ciudadano_exitoso_en_espera_y_auditoria(self):
        folio = self._crear_folio(
            nombre="Juan Pérez", correo="juan@example.test", telefono="6621112233"
        )
        llegada_antes = folio.llegada_original
        urls = self._urls(folio.pk)

        self.client.force_login(self.recepcion)
        response = self.client.post(
            urls["editar"],
            {
                "nombre_completo": "Juan Carlos Pérez López",
                "correo": "juancarlos@example.test",
                "telefono": "6629998877",
            },
        )
        self.assertRedirects(response, urls["detalle"])

        folio.refresh_from_db()
        self.assertEqual(folio.nombre_completo, "Juan Carlos Pérez López")
        self.assertEqual(folio.correo, "juancarlos@example.test")
        self.assertEqual(folio.telefono, "6629998877")
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
        self.assertEqual(folio.llegada_original, llegada_antes)

        evento = folio.eventos.filter(operacion=EventoFolio.Operacion.EDICION_CIUDADANO).get()
        self.assertEqual(evento.actor_id, self.recepcion.pk)
        self.assertEqual(evento.estado_anterior, Folio.Estado.EN_ESPERA)
        self.assertEqual(evento.estado_nuevo, Folio.Estado.EN_ESPERA)
        self.assertEqual(evento.oficina_contexto_id, self.oficina_norte.pk)
        self.assertEqual(
            evento.datos_iniciales,
            {
                "anteriores": {
                    "nombre_completo": "Juan Pérez",
                    "correo": "juan@example.test",
                    "telefono": "6621112233",
                },
                "nuevos": {
                    "nombre_completo": "Juan Carlos Pérez López",
                    "correo": "juancarlos@example.test",
                    "telefono": "6629998877",
                },
            },
        )

        mensajes = list(get_messages(response.wsgi_request))
        self.assertTrue(any(m.level == message_constants.SUCCESS for m in mensajes))

        detalle = self.client.get(urls["detalle"])
        self.assertContains(detalle, "Edición de datos del ciudadano")
        self.assertContains(detalle, "Juan Carlos Pérez López")

    def test_editar_datos_ciudadano_permitido_en_llamado_y_en_atencion(self):
        folio = self._crear_folio(nombre="Rosa Morales", correo="", telefono="")
        urls = self._urls(folio.pk)
        llamar_siguiente(actor=self.operador_norte, solicitud_id=uuid4())

        self.client.force_login(self.recepcion)
        resp_llamado = self.client.post(
            urls["editar"],
            {"nombre_completo": "Rosa María Morales", "correo": "rosa@example.test", "telefono": ""},
        )
        self.assertRedirects(resp_llamado, urls["detalle"])
        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.LLAMADO)
        self.assertEqual(folio.operador_responsable_id, self.operador_norte.pk)
        self.assertEqual(folio.nombre_completo, "Rosa María Morales")

        iniciar_atencion(actor=self.operador_norte, folio_id=folio.pk, solicitud_id=uuid4())
        resp_atencion = self.client.post(
            urls["editar"],
            {"nombre_completo": "Rosa María Morales", "correo": "rosa@example.test", "telefono": "6620001122"},
        )
        self.assertRedirects(resp_atencion, urls["detalle"])
        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ATENCION)
        self.assertEqual(folio.telefono, "6620001122")
        self.assertEqual(
            folio.eventos.filter(operacion=EventoFolio.Operacion.EDICION_CIUDADANO).count(), 2
        )

    def test_editar_datos_ciudadano_rechaza_nombre_vacio_correo_invalido_o_sin_cambios(self):
        folio = self._crear_folio(nombre="Pedro Díaz", correo="pedro@example.test", telefono="6621002000")
        urls = self._urls(folio.pk)
        self.client.force_login(self.recepcion)

        for payload in (
            {"nombre_completo": "   ", "correo": "", "telefono": ""},
            {"nombre_completo": "Pedro Díaz", "correo": "correo-invalido", "telefono": ""},
            {"nombre_completo": "Pedro Díaz", "correo": "pedro@example.test", "telefono": "6621002000"},
        ):
            with self.subTest(payload=payload):
                resp = self.client.post(urls["editar"], payload)
                self.assertEqual(resp.status_code, 200)
                self.assertFalse(
                    folio.eventos.filter(operacion=EventoFolio.Operacion.EDICION_CIUDADANO).exists()
                )
                mensajes = list(resp.context["messages"])
                self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_editar_datos_ciudadano_rechaza_folios_cerrados(self):
        # Caso FINALIZADO
        f_fin = self._crear_folio(nombre="Cerrado Fin")
        llamar_siguiente(actor=self.operador_norte, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_norte, folio_id=f_fin.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador_norte,
            folio_id=f_fin.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Resuelto.",
        )

        # Caso DENEGADO
        f_den = self._crear_folio(nombre="Cerrado Den")
        llamar_siguiente(actor=self.operador_norte, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_norte, folio_id=f_den.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador_norte,
            folio_id=f_den.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.DENEGADO,
            notas_resolucion="Denegado.",
        )

        # Caso AUSENTE
        f_aus = self._crear_folio(nombre="Cerrado Aus")
        cerrar_por_ausencia(actor=self.recepcion, folio_id=f_aus.pk, motivo="Se retiró antes de pasar.")

        self.client.force_login(self.recepcion)
        for folio in (f_fin, f_den, f_aus):
            with self.subTest(estado=folio.estado):
                urls = self._urls(folio.pk)
                resp = self.client.post(
                    urls["editar"],
                    {"nombre_completo": "Nuevo Nombre", "correo": "", "telefono": ""},
                )
                self.assertEqual(resp.status_code, 200)
                folio.refresh_from_db()
                self.assertNotEqual(folio.nombre_completo, "Nuevo Nombre")
                self.assertFalse(
                    folio.eventos.filter(operacion=EventoFolio.Operacion.EDICION_CIUDADANO).exists()
                )

    def test_trasladar_folio_otra_oficina_preserva_llegada_original_y_auditoria(self):
        llegada_fija = timezone.now() - timedelta(minutes=25)
        folio = self._crear_folio(
            nombre="Elena Castro",
            oficina=self.oficina_norte,
            tramite=self.tramite_norte_1,
            instante=llegada_fija,
        )
        urls = self._urls(folio.pk)
        motivo = "El ciudadano requiere acta del Registro Civil en Oficina Sur."

        self.client.force_login(self.recepcion)
        response = self.client.post(
            urls["trasladar"],
            {
                "oficina": self.oficina_sur.pk,
                "tramite": self.tramite_sur_1.pk,
                "motivo": motivo,
            },
        )
        self.assertRedirects(response, urls["detalle"])

        folio.refresh_from_db()
        self.assertEqual(folio.oficina_id, self.oficina_sur.pk)
        self.assertEqual(folio.tramite_id, self.tramite_sur_1.pk)
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
        self.assertIsNone(folio.operador_responsable_id)
        self.assertEqual(folio.llegada_original, llegada_fija)

        evento = folio.eventos.filter(operacion=EventoFolio.Operacion.TRASLADO).get()
        self.assertEqual(evento.actor_id, self.recepcion.pk)
        self.assertEqual(evento.estado_anterior, Folio.Estado.EN_ESPERA)
        self.assertEqual(evento.estado_nuevo, Folio.Estado.EN_ESPERA)
        self.assertEqual(evento.oficina_contexto_id, self.oficina_sur.pk)
        self.assertEqual(evento.datos_iniciales["oficina_origen_id"], self.oficina_norte.pk)
        self.assertEqual(evento.datos_iniciales["tramite_origen_id"], self.tramite_norte_1.pk)
        self.assertEqual(evento.datos_iniciales["oficina_destino_id"], self.oficina_sur.pk)
        self.assertEqual(evento.datos_iniciales["tramite_destino_id"], self.tramite_sur_1.pk)
        self.assertEqual(evento.datos_iniciales["motivo"], motivo)

        detalle = self.client.get(urls["detalle"])
        self.assertContains(detalle, "Traslado de oficina/trámite")
        self.assertContains(detalle, motivo)
        self.assertContains(detalle, "Oficina Norte")
        self.assertContains(detalle, "Oficina Sur")

    def test_trasladar_folio_misma_oficina_distinto_tramite_exitoso(self):
        folio = self._crear_folio(
            oficina=self.oficina_norte, tramite=self.tramite_norte_1
        )
        urls = self._urls(folio.pk)
        self.client.force_login(self.recepcion)

        response = self.client.post(
            urls["trasladar"],
            {
                "oficina": self.oficina_norte.pk,
                "tramite": self.tramite_norte_2.pk,
                "motivo": "Corrección a renovación en lugar de licencia nueva.",
            },
        )
        self.assertRedirects(response, urls["detalle"])
        folio.refresh_from_db()
        self.assertEqual(folio.oficina_id, self.oficina_norte.pk)
        self.assertEqual(folio.tramite_id, self.tramite_norte_2.pk)

    def test_trasladar_folio_rechaza_sin_cambio_real_o_motivo_vacio(self):
        folio = self._crear_folio(oficina=self.oficina_norte, tramite=self.tramite_norte_1)
        urls = self._urls(folio.pk)
        self.client.force_login(self.recepcion)

        # Misma oficina y mismo trámite
        resp_igual = self.client.post(
            urls["trasladar"],
            {
                "oficina": self.oficina_norte.pk,
                "tramite": self.tramite_norte_1.pk,
                "motivo": "Intento sin cambio",
            },
        )
        self.assertEqual(resp_igual.status_code, 200)
        self.assertContains(resp_igual, "distinto al actual")

        # Motivo vacío
        resp_motivo = self.client.post(
            urls["trasladar"],
            {
                "oficina": self.oficina_sur.pk,
                "tramite": self.tramite_sur_1.pk,
                "motivo": "   ",
            },
        )
        self.assertEqual(resp_motivo.status_code, 200)
        self.assertFalse(folio.eventos.filter(operacion=EventoFolio.Operacion.TRASLADO).exists())
        folio.refresh_from_db()
        self.assertEqual(folio.oficina_id, self.oficina_norte.pk)

    def test_trasladar_folio_rechaza_catalogos_inactivos_o_tramite_de_otra_oficina(self):
        folio = self._crear_folio(oficina=self.oficina_norte, tramite=self.tramite_norte_1)
        urls = self._urls(folio.pk)
        self.client.force_login(self.recepcion)

        casos = (
            (self.oficina_inactiva.pk, self.tramite_oficina_inactiva.pk),
            (self.oficina_norte.pk, self.tramite_norte_inactivo.pk),
            (self.oficina_sur.pk, self.tramite_norte_2.pk),
        )
        for oficina_id, tramite_id in casos:
            with self.subTest(oficina_id=oficina_id, tramite_id=tramite_id):
                resp = self.client.post(
                    urls["trasladar"],
                    {
                        "oficina": oficina_id,
                        "tramite": tramite_id,
                        "motivo": "Motivo válido",
                    },
                )
                self.assertEqual(resp.status_code, 200)
                self.assertFalse(
                    folio.eventos.filter(operacion=EventoFolio.Operacion.TRASLADO).exists()
                )
                folio.refresh_from_db()
                self.assertEqual(folio.oficina_id, self.oficina_norte.pk)
                self.assertEqual(folio.tramite_id, self.tramite_norte_1.pk)

    def test_trasladar_folio_rechaza_si_no_esta_en_espera(self):
        # LLAMADO
        f_llamado = self._crear_folio(nombre="Folio Llamado")
        llamar_siguiente(actor=self.operador_norte, solicitud_id=uuid4())

        # EN_ATENCION
        f_atencion = self._crear_folio(nombre="Folio Atención", oficina=self.oficina_sur, tramite=self.tramite_sur_1)
        llamar_siguiente(actor=self.operador_sur, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_sur, folio_id=f_atencion.pk, solicitud_id=uuid4())

        # FINALIZADO (reutilizamos operador_sur tras finalizar)
        finalizar_atencion(
            actor=self.operador_sur,
            folio_id=f_atencion.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Listo.",
        )

        # Nuevo EN_ATENCION en sur
        f_atencion_activo = self._crear_folio(nombre="Folio En Atención Real", oficina=self.oficina_sur, tramite=self.tramite_sur_1)
        llamar_siguiente(actor=self.operador_sur, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_sur, folio_id=f_atencion_activo.pk, solicitud_id=uuid4())

        # AUSENTE
        f_ausente = self._crear_folio(nombre="Folio Ausente")
        cerrar_por_ausencia(actor=self.recepcion, folio_id=f_ausente.pk, motivo="No acudió.")

        self.client.force_login(self.recepcion)
        for folio, dest_of, dest_tr in (
            (f_llamado, self.oficina_sur.pk, self.tramite_sur_1.pk),
            (f_atencion_activo, self.oficina_norte.pk, self.tramite_norte_1.pk),
            (f_atencion, self.oficina_norte.pk, self.tramite_norte_1.pk),
            (f_ausente, self.oficina_sur.pk, self.tramite_sur_1.pk),
        ):
            with self.subTest(estado=folio.estado):
                oficina_antes = folio.oficina_id
                resp = self.client.post(
                    self._urls(folio.pk)["trasladar"],
                    {"oficina": dest_of, "tramite": dest_tr, "motivo": "Intento inválido"},
                )
                self.assertEqual(resp.status_code, 200)
                folio.refresh_from_db()
                self.assertEqual(folio.oficina_id, oficina_antes)
                self.assertFalse(
                    folio.eventos.filter(operacion=EventoFolio.Operacion.TRASLADO).exists()
                )

    def test_traslado_mantiene_prioridad_en_cola_de_oficina_destino(self):
        ahora = timezone.now()
        f_antiguo = self._crear_folio(
            nombre="Ciudadano Primero",
            oficina=self.oficina_norte,
            tramite=self.tramite_norte_1,
            instante=ahora - timedelta(minutes=20),
        )
        f_reciente_sur = self._crear_folio(
            nombre="Ciudadano Segundo",
            oficina=self.oficina_sur,
            tramite=self.tramite_sur_1,
            instante=ahora - timedelta(minutes=5),
        )

        trasladar_folio_en_espera(
            actor=self.recepcion,
            folio_id=f_antiguo.pk,
            nueva_oficina_id=self.oficina_sur.pk,
            nuevo_tramite_id=self.tramite_sur_1.pk,
            motivo="Corresponde a Oficina Sur.",
        )

        # Cola de Norte quedó vacía; en Sur el folio trasladado aparece PRIMERO por llegada_original
        cola_norte = consultar_pendientes_operador(actor=self.operador_norte)
        cola_sur = consultar_pendientes_operador(actor=self.operador_sur)
        self.assertEqual(len(cola_norte.pendientes), 0)
        self.assertEqual(
            [item.folio_id for item in cola_sur.pendientes],
            [f_antiguo.pk, f_reciente_sur.pk],
        )

    def test_cerrar_por_ausencia_exitoso_y_auditoria(self):
        folio = self._crear_folio(nombre="Raúl Vargas")
        urls = self._urls(folio.pk)
        motivo = "El ciudadano no respondió tras 3 llamados en sala."

        self.client.force_login(self.recepcion)
        response = self.client.post(urls["ausencia"], {"motivo": motivo})
        self.assertRedirects(response, urls["detalle"])

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.AUSENTE)
        self.assertIsNone(folio.operador_responsable_id)
        self.assertIsNone(folio.inicio_atencion)

        evento = folio.eventos.filter(operacion=EventoFolio.Operacion.CIERRE_AUSENCIA).get()
        self.assertEqual(evento.actor_id, self.recepcion.pk)
        self.assertEqual(evento.estado_anterior, Folio.Estado.EN_ESPERA)
        self.assertEqual(evento.estado_nuevo, Folio.Estado.AUSENTE)
        self.assertEqual(evento.oficina_contexto_id, self.oficina_norte.pk)
        self.assertEqual(evento.datos_iniciales, {"motivo": motivo})

        mensajes = list(get_messages(response.wsgi_request))
        self.assertTrue(any(m.level == message_constants.SUCCESS for m in mensajes))

        detalle = self.client.get(urls["detalle"])
        self.assertContains(detalle, "Ausente")
        self.assertContains(detalle, "Cierre por ausencia")
        self.assertContains(detalle, motivo)

    def test_cerrar_por_ausencia_rechaza_motivo_vacio(self):
        folio = self._crear_folio(nombre="Sin Motivo")
        urls = self._urls(folio.pk)
        self.client.force_login(self.recepcion)

        resp = self.client.post(urls["ausencia"], {"motivo": "   \t  "})
        self.assertEqual(resp.status_code, 200)
        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
        self.assertFalse(
            folio.eventos.filter(operacion=EventoFolio.Operacion.CIERRE_AUSENCIA).exists()
        )
        mensajes = list(resp.context["messages"])
        self.assertTrue(any(m.level == message_constants.ERROR for m in mensajes))

    def test_cerrar_por_ausencia_rechaza_estados_no_permitidos(self):
        # LLAMADO
        f_llamado = self._crear_folio(nombre="Llamado Ausencia")
        llamar_siguiente(actor=self.operador_norte, solicitud_id=uuid4())

        # EN_ATENCION y luego FINALIZADO
        f_fin = self._crear_folio(nombre="Finalizado Ausencia", oficina=self.oficina_sur, tramite=self.tramite_sur_1)
        llamar_siguiente(actor=self.operador_sur, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_sur, folio_id=f_fin.pk, solicitud_id=uuid4())
        finalizar_atencion(
            actor=self.operador_sur,
            folio_id=f_fin.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Resuelto.",
        )

        # EN_ATENCION activo
        f_en_atencion = self._crear_folio(nombre="En Atención Ausencia", oficina=self.oficina_sur, tramite=self.tramite_sur_1)
        llamar_siguiente(actor=self.operador_sur, solicitud_id=uuid4())
        iniciar_atencion(actor=self.operador_sur, folio_id=f_en_atencion.pk, solicitud_id=uuid4())

        # Ya AUSENTE
        f_ausente = self._crear_folio(nombre="Ya Ausente")
        cerrar_por_ausencia(actor=self.recepcion, folio_id=f_ausente.pk, motivo="Motivo inicial")

        self.client.force_login(self.recepcion)
        for folio in (f_llamado, f_en_atencion, f_fin, f_ausente):
            folio.refresh_from_db()
            with self.subTest(estado=folio.estado):
                estado_antes = folio.estado
                eventos_antes = folio.eventos.count()
                resp = self.client.post(
                    self._urls(folio.pk)["ausencia"],
                    {"motivo": "Intento de cierre indebido"},
                )
                self.assertEqual(resp.status_code, 200)
                folio.refresh_from_db()
                self.assertEqual(folio.estado, estado_antes)
                self.assertEqual(folio.eventos.count(), eventos_antes)

    def test_folio_ausente_excluido_de_cola_y_contabilizado_en_atenciones_dia(self):
        folio = self._crear_folio(nombre="Ausente Contado")
        cerrar_por_ausencia(actor=self.recepcion, folio_id=folio.pk, motivo="Se retiró.")

        # El operador de esa oficina no ve ni puede llamar un folio AUSENTE
        res_llamado = llamar_siguiente(actor=self.operador_norte, solicitud_id=uuid4())
        self.assertEqual(res_llamado.resultado, EstadoLlamado.SIN_PENDIENTES)

        # Atenciones del día lo cuenta en ausente y cerrados, y permite filtrarlo por estado=AUSENTE
        self.client.force_login(self.recepcion)
        url_lista = reverse("usuarios:recepcion_atenciones")
        resp = self.client.get(url_lista)
        conteos = resp.context["conteos"]
        self.assertEqual(conteos["ausente"], 1)
        self.assertEqual(conteos["cerrados"], 1)
        self.assertEqual(conteos["en_espera"], 0)

        resp_filtro = self.client.get(url_lista, {"estado": Folio.Estado.AUSENTE})
        self.assertEqual([f.pk for f in resp_filtro.context["folios"]], [folio.pk])
        self.assertContains(resp_filtro, "Ausente")

    def test_servicios_rechazan_actor_invalido_o_inactivo(self):
        folio = self._crear_folio()
        inactiva = Usuario.objects.create_user(
            username="recepcion_inactiva_svc", rol=Usuario.Rol.RECEPCION, is_active=False
        )
        actores_invalidos = (
            AnonymousUser(),
            None,
            self.operador_norte,
            self.admin,
            inactiva,
            Usuario(pk=self.recepcion.pk, rol=Usuario.Rol.RECEPCION),
        )
        for actor in actores_invalidos:
            with self.subTest(actor=actor):
                with self.assertRaises(PermissionDenied):
                    editar_datos_ciudadano(
                        actor=actor, folio_id=folio.pk, nombre_completo="Cambio"
                    )
                with self.assertRaises(PermissionDenied):
                    trasladar_folio_en_espera(
                        actor=actor,
                        folio_id=folio.pk,
                        nueva_oficina_id=self.oficina_sur.pk,
                        nuevo_tramite_id=self.tramite_sur_1.pk,
                        motivo="Motivo",
                    )
                with self.assertRaises(PermissionDenied):
                    cerrar_por_ausencia(actor=actor, folio_id=folio.pk, motivo="Motivo")

    def test_check_constraint_postgresql_folio_ausente(self):
        folio = self._crear_folio()
        cerrar_por_ausencia(actor=self.recepcion, folio_id=folio.pk, motivo="Se ausentó.")

        # AUSENTE no puede tener operador_responsable
        def poner_operador():
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE folios_folio SET operador_responsable_id = %s WHERE id = %s",
                    [self.operador_norte.pk, folio.pk],
                )

        self.assert_rechazo_postgresql(poner_operador, "23514", "folios_folio_estado_responsable")

        # AUSENTE no puede tener inicio_atencion
        def poner_inicio():
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE folios_folio SET inicio_atencion = %s WHERE id = %s",
                    [timezone.now(), folio.pk],
                )

        self.assert_rechazo_postgresql(poner_inicio, "23514", "folios_folio_estado_responsable")

    def test_check_constraint_postgresql_eventos_recepcion(self):
        folio = self._crear_folio()
        ahora = timezone.now()

        eventos_invalidos = (
            # EDICION_CIUDADANO no puede cambiar estado_nuevo != estado_anterior
            EventoFolio(
                folio=folio,
                actor=self.recepcion,
                fecha=ahora,
                operacion=EventoFolio.Operacion.EDICION_CIUDADANO,
                estado_anterior=Folio.Estado.EN_ESPERA,
                estado_nuevo=Folio.Estado.LLAMADO,
                oficina_contexto=self.oficina_norte,
                datos_iniciales={"anteriores": {}, "nuevos": {}},
            ),
            # EDICION_CIUDADANO no permitida en estado terminal
            EventoFolio(
                folio=folio,
                actor=self.recepcion,
                fecha=ahora,
                operacion=EventoFolio.Operacion.EDICION_CIUDADANO,
                estado_anterior=Folio.Estado.FINALIZADO,
                estado_nuevo=Folio.Estado.FINALIZADO,
                oficina_contexto=self.oficina_norte,
                datos_iniciales={"anteriores": {}, "nuevos": {}},
            ),
            # TRASLADO no puede transicionar desde LLAMADO
            EventoFolio(
                folio=folio,
                actor=self.recepcion,
                fecha=ahora,
                operacion=EventoFolio.Operacion.TRASLADO,
                estado_anterior=Folio.Estado.LLAMADO,
                estado_nuevo=Folio.Estado.LLAMADO,
                oficina_contexto=self.oficina_sur,
                datos_iniciales={"motivo": "x"},
            ),
            # TRASLADO exige datos_iniciales y oficina_contexto
            EventoFolio(
                folio=folio,
                actor=self.recepcion,
                fecha=ahora,
                operacion=EventoFolio.Operacion.TRASLADO,
                estado_anterior=Folio.Estado.EN_ESPERA,
                estado_nuevo=Folio.Estado.EN_ESPERA,
                oficina_contexto=None,
                datos_iniciales={"motivo": "x"},
            ),
            # CIERRE_AUSENCIA solo puede ir de EN_ESPERA -> AUSENTE
            EventoFolio(
                folio=folio,
                actor=self.recepcion,
                fecha=ahora,
                operacion=EventoFolio.Operacion.CIERRE_AUSENCIA,
                estado_anterior=Folio.Estado.LLAMADO,
                estado_nuevo=Folio.Estado.AUSENTE,
                oficina_contexto=self.oficina_norte,
                datos_iniciales={"motivo": "x"},
            ),
            # CIERRE_AUSENCIA no puede dejar datos_iniciales en NULL
            EventoFolio(
                folio=folio,
                actor=self.recepcion,
                fecha=ahora,
                operacion=EventoFolio.Operacion.CIERRE_AUSENCIA,
                estado_anterior=Folio.Estado.EN_ESPERA,
                estado_nuevo=Folio.Estado.AUSENTE,
                oficina_contexto=self.oficina_norte,
                datos_iniciales=None,
            ),
        )
        for idx, evento in enumerate(eventos_invalidos):
            with self.subTest(caso=idx, operacion=evento.operacion):
                self.assert_rechazo_postgresql(
                    lambda e=evento: models.Model.save(e, force_insert=True),
                    "23514",
                    "folios_evento_campos_coherentes",
                )
