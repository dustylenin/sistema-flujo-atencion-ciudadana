"""Pruebas completas de las acciones operativas del Operador en Atención actual."""

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, models, transaction
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from oficinas.models import Oficina
from oficinas.services import crear_asignacion
from tramites.models import Tramite

from .models import EventoFolio, Folio, SolicitudOperador
from .services import registrar_folio
from .services_inicio import iniciar_atencion
from .services_llamado import EstadoLlamado, llamar_siguiente
from .services_operador import consultar_pendientes_operador
from .services_operador_acciones import (
    EstadoAccionOperador,
    agregar_nota_atencion,
    cerrar_por_ausencia_operador,
    trasladar_folio_operador,
)
from .services_resolucion import finalizar_atencion

Usuario = get_user_model()


class OperadorAccionesBaseTest(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            username="admin_op_acc",
            password="PasswordSeguro123!",
            first_name="Admin Acciones",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        self.recepcion = Usuario.objects.create_user(
            username="recepcion_op_acc",
            password="PasswordSeguro123!",
            first_name="Recepción Acciones",
            rol=Usuario.Rol.RECEPCION,
        )
        self.operador = Usuario.objects.create_user(
            username="operador_op_acc",
            password="PasswordSeguro123!",
            first_name="Sofía Operadora",
            rol=Usuario.Rol.OPERADOR,
        )
        self.otro_operador = Usuario.objects.create_user(
            username="operador_op_acc_2",
            password="PasswordSeguro123!",
            first_name="Carlos Destino",
            rol=Usuario.Rol.OPERADOR,
        )

        self.oficina_a = Oficina.objects.create(nombre="Tesorería", activo=True)
        self.oficina_b = Oficina.objects.create(nombre="Catastro", activo=True)
        self.oficina_inactiva = Oficina.objects.create(nombre="Oficina Inactiva", activo=False)

        self.tramite_a1 = Tramite.objects.create(
            oficina=self.oficina_a, nombre="Pago de predial", activo=True
        )
        self.tramite_a2 = Tramite.objects.create(
            oficina=self.oficina_a, nombre="Aclaración fiscal", activo=True
        )
        self.tramite_b1 = Tramite.objects.create(
            oficina=self.oficina_b, nombre="Constancia catastral", activo=True
        )
        self.tramite_b_inactivo = Tramite.objects.create(
            oficina=self.oficina_b, nombre="Deslinde inactivo", activo=False
        )
        self.tramite_inactivo_of = Tramite.objects.create(
            oficina=self.oficina_inactiva, nombre="Trámite en oficina inactiva", activo=True
        )

        crear_asignacion(
            actor=self.admin, operador_id=self.operador.pk, oficina_id=self.oficina_a.pk
        )
        crear_asignacion(
            actor=self.admin, operador_id=self.otro_operador.pk, oficina_id=self.oficina_b.pk
        )

        self.url_actual = reverse("usuarios:operador_actual")
        self.url_ausente = reverse("usuarios:operador_ausente")
        self.url_nota = reverse("usuarios:operador_nota")
        self.url_trasladar = reverse("usuarios:operador_trasladar")

        self.client = Client()
        self.client.force_login(self.operador)

    def registrar_folio_espera(self, *, oficina=None, tramite=None, nombre="Ciudadano Prueba"):
        oficina = oficina or self.oficina_a
        tramite = tramite or self.tramite_a1
        res = registrar_folio(
            actor=self.recepcion,
            nombre_completo=nombre,
            correo="ciudadano@example.com",
            telefono="6621000000",
            oficina_id=oficina.pk,
            tramite_id=tramite.pk,
        )
        return Folio.objects.get(pk=res.folio_id)

    def preparar_llamado(self, *, nombre="Ciudadano Llamado"):
        folio = self.registrar_folio_espera(nombre=nombre)
        llamado = llamar_siguiente(actor=self.operador, solicitud_id=uuid4())
        self.assertEqual(llamado.resultado, EstadoLlamado.LLAMADO)
        self.assertEqual(llamado.folio_id, folio.pk)
        folio.refresh_from_db()
        return folio

    def preparar_en_atencion(self, *, nombre="Ciudadano En Atención"):
        folio = self.preparar_llamado(nombre=nombre)
        iniciar_atencion(actor=self.operador, folio_id=folio.pk, solicitud_id=uuid4())
        folio.refresh_from_db()
        return folio


class ControlAccesoYMetodosOperadorAccionesTests(OperadorAccionesBaseTest):
    def test_anonimo_redirige_a_acceso_en_todas_las_acciones(self):
        anon = Client()
        for url in (self.url_ausente, self.url_nota, self.url_trasladar):
            resp = anon.post(url, {})
            self.assertRedirects(resp, reverse("usuarios:login"))

    def test_roles_no_operador_reciben_403_en_todas_las_acciones(self):
        for usuario in (self.recepcion, self.admin):
            c = Client()
            c.force_login(usuario)
            for url in (self.url_ausente, self.url_nota, self.url_trasladar):
                self.assertEqual(c.post(url, {}).status_code, 403)

    def test_get_devuelve_405_en_todas_las_acciones(self):
        for url in (self.url_ausente, self.url_nota, self.url_trasladar):
            self.assertEqual(self.client.get(url).status_code, 405)

    def test_operador_desactivado_rechazado_en_servicios_y_vistas(self):
        folio = self.preparar_en_atencion()
        self.operador.is_active = False
        self.operador.save(update_fields=["is_active"])

        with self.assertRaises(PermissionDenied):
            agregar_nota_atencion(
                actor=self.operador, folio_id=folio.pk, solicitud_id=uuid4(), nota="Nota bloqueada"
            )
        with self.assertRaises(PermissionDenied):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_b.pk,
                nuevo_tramite_id=self.tramite_b1.pk,
                motivo="Traslado bloqueado",
            )
        for url in (self.url_ausente, self.url_nota, self.url_trasladar):
            resp = self.client.post(url, {})
            self.assertEqual(resp.status_code, 302)

    def test_token_invalido_o_de_otra_operacion_se_rechaza_con_400(self):
        self.preparar_en_atencion()
        pagina = self.client.get(self.url_actual)
        token_nota = pagina.context["form_nota"]["token"].value()

        # Token firmado para NOTA_ATENCION enviado a TRASLADAR
        resp = self.client.post(
            self.url_trasladar,
            {
                "token": token_nota,
                "oficina": self.oficina_b.pk,
                "tramite": self.tramite_b1.pk,
                "motivo": "Intento cruzado",
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "El formulario no es válido", status_code=400)

        # Token alterado
        resp_alterado = self.client.post(
            self.url_nota,
            {"token": f"{token_nota}x", "nota": "Nota inválida"},
        )
        self.assertEqual(resp_alterado.status_code, 400)


class CerrarAusenciaOperadorTests(OperadorAccionesBaseTest):
    def test_cerrar_ausencia_desde_llamado_exitoso(self):
        folio = self.preparar_llamado()
        clave = uuid4()
        motivo = "Se llamó tres veces en sala y no se presentó."

        res = cerrar_por_ausencia_operador(
            actor=self.operador, folio_id=folio.pk, solicitud_id=clave, motivo=motivo
        )

        self.assertFalse(res.repetida)
        self.assertEqual(res.operacion, SolicitudOperador.Operacion.CERRAR_AUSENCIA)
        self.assertEqual(res.resultado, EstadoAccionOperador.AUSENTE)
        self.assertEqual(res.folio_id, folio.pk)

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.AUSENTE)
        self.assertIsNone(folio.operador_responsable)
        self.assertIsNone(folio.inicio_atencion)

        evento = EventoFolio.objects.get(pk=res.evento_id)
        self.assertEqual(evento.operacion, EventoFolio.Operacion.CIERRE_AUSENCIA)
        self.assertEqual(evento.estado_anterior, Folio.Estado.LLAMADO)
        self.assertEqual(evento.estado_nuevo, Folio.Estado.AUSENTE)
        self.assertEqual(evento.actor_id, self.operador.pk)
        self.assertEqual(evento.operador_responsable_id, self.operador.pk)
        self.assertEqual(evento.oficina_contexto_id, self.oficina_a.pk)
        self.assertEqual(evento.datos_iniciales["motivo"], motivo)

        solicitud = SolicitudOperador.objects.get(operador=self.operador, solicitud_id=clave)
        self.assertEqual(solicitud.operacion, SolicitudOperador.Operacion.CERRAR_AUSENCIA)
        self.assertEqual(solicitud.resultado, SolicitudOperador.Resultado.AUSENTE)
        self.assertEqual(solicitud.motivo_solicitado, motivo)
        self.assertEqual(solicitud.evento_folio_resultado_id, evento.pk)

    def test_cerrar_ausencia_idempotente_y_rechaza_motivo_diferente(self):
        folio = self.preparar_llamado()
        clave = uuid4()
        motivo = "Ciudadano ausente tras 5 minutos."

        r1 = cerrar_por_ausencia_operador(
            actor=self.operador, folio_id=folio.pk, solicitud_id=clave, motivo=motivo
        )
        r2 = cerrar_por_ausencia_operador(
            actor=self.operador, folio_id=folio.pk, solicitud_id=clave, motivo=motivo
        )
        self.assertFalse(r1.repetida)
        self.assertTrue(r2.repetida)
        self.assertEqual(r1.evento_id, r2.evento_id)
        self.assertEqual(
            EventoFolio.objects.filter(
                folio=folio, operacion=EventoFolio.Operacion.CIERRE_AUSENCIA
            ).count(),
            1,
        )

        with self.assertRaises(ValidationError):
            cerrar_por_ausencia_operador(
                actor=self.operador,
                folio_id=folio.pk,
                solicitud_id=clave,
                motivo="Motivo modificado",
            )

    def test_cerrar_ausencia_rechazado_en_atencion_ajeno_o_motivo_vacio(self):
        folio_en_atencion = self.preparar_en_atencion()
        with self.assertRaises(ValidationError):
            cerrar_por_ausencia_operador(
                actor=self.operador,
                folio_id=folio_en_atencion.pk,
                solicitud_id=uuid4(),
                motivo="No debería permitirse",
            )

        folio_espera = self.registrar_folio_espera(nombre="Otro en espera")
        with self.assertRaises(PermissionDenied):
            cerrar_por_ausencia_operador(
                actor=self.operador,
                folio_id=folio_espera.pk,
                solicitud_id=uuid4(),
                motivo="Sin responsabilidad",
            )

        with self.assertRaises(PermissionDenied):
            cerrar_por_ausencia_operador(
                actor=self.otro_operador,
                folio_id=folio_en_atencion.pk,
                solicitud_id=uuid4(),
                motivo="Folio ajeno",
            )

        for vacio in ("", "   ", None):
            with self.assertRaises(ValidationError):
                cerrar_por_ausencia_operador(
                    actor=self.operador,
                    folio_id=folio_en_atencion.pk,
                    solicitud_id=uuid4(),
                    motivo=vacio,
                )

    def test_vista_post_ausente_prg_idempotencia_y_liberacion(self):
        folio = self.preparar_llamado()
        siguiente = self.registrar_folio_espera(nombre="Segundo ciudadano")

        pagina = self.client.get(self.url_actual)
        self.assertIn("form_ausencia", pagina.context)
        self.assertContains(pagina, 'id="dialog-cerrar-ausencia"')
        self.assertNotContains(pagina, 'id="dialog-nota-atencion"')
        self.assertNotContains(pagina, 'id="dialog-trasladar-folio"')

        token = pagina.context["form_ausencia"]["token"].value()
        payload = {"token": token, "motivo": "No acudió a ventanilla."}

        resp = self.client.post(self.url_ausente, payload, follow=True)
        self.assertRedirects(resp, self.url_actual)
        self.assertContains(resp, "Se cerró el folio por ausencia")
        self.assertContains(resp, "Sin folio actual")

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.AUSENTE)

        # Reenvío idempotente del mismo formulario
        resp_rep = self.client.post(self.url_ausente, payload, follow=True)
        self.assertRedirects(resp_rep, self.url_actual)
        self.assertContains(resp_rep, "Solicitud ya procesada")
        self.assertEqual(
            EventoFolio.objects.filter(
                folio=folio, operacion=EventoFolio.Operacion.CIERRE_AUSENCIA
            ).count(),
            1,
        )

        # El operador quedó libre y puede llamar al siguiente folio
        llamado2 = llamar_siguiente(actor=self.operador, solicitud_id=uuid4())
        self.assertEqual(llamado2.resultado, EstadoLlamado.LLAMADO)
        self.assertEqual(llamado2.folio_id, siguiente.pk)

    def test_vista_post_ausente_rechaza_motivo_vacio_con_400(self):
        self.preparar_llamado()
        token = self.client.get(self.url_actual).context["form_ausencia"]["token"].value()
        resp = self.client.post(self.url_ausente, {"token": token, "motivo": "   "})
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "Revisar solicitud", status_code=400)


class NotaAtencionOperadorTests(OperadorAccionesBaseTest):
    def test_agregar_nota_en_atencion_no_cambia_estado_ni_libera(self):
        folio = self.preparar_en_atencion()
        inicio_original = folio.inicio_atencion
        clave = uuid4()
        texto = "Ciudadano entrega comprobante de domicilio actualizado."

        res = agregar_nota_atencion(
            actor=self.operador, folio_id=folio.pk, solicitud_id=clave, nota=texto
        )
        self.assertFalse(res.repetida)
        self.assertEqual(res.operacion, SolicitudOperador.Operacion.NOTA_ATENCION)
        self.assertEqual(res.resultado, EstadoAccionOperador.NOTA_REGISTRADA)

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ATENCION)
        self.assertEqual(folio.operador_responsable_id, self.operador.pk)
        self.assertEqual(folio.inicio_atencion, inicio_original)

        evento = EventoFolio.objects.get(pk=res.evento_id)
        self.assertEqual(evento.operacion, EventoFolio.Operacion.NOTA_ATENCION)
        self.assertEqual(evento.estado_anterior, Folio.Estado.EN_ATENCION)
        self.assertEqual(evento.estado_nuevo, Folio.Estado.EN_ATENCION)
        self.assertEqual(evento.datos_iniciales, {"nota": texto})

    def test_multiples_notas_visibles_en_actual_y_en_detalle_recepcion(self):
        folio = self.preparar_en_atencion(nombre="María Notas")
        nota1 = "Primera verificación de identidad."
        nota2 = "Se solicitó copia de identificación adicional."

        agregar_nota_atencion(actor=self.operador, folio_id=folio.pk, solicitud_id=uuid4(), nota=nota1)
        agregar_nota_atencion(actor=self.operador, folio_id=folio.pk, solicitud_id=uuid4(), nota=nota2)

        resp_op = self.client.get(self.url_actual)
        self.assertEqual(resp_op.status_code, 200)
        self.assertContains(resp_op, nota1)
        self.assertContains(resp_op, nota2)
        self.assertEqual(len(resp_op.context["notas_atencion"]), 2)
        self.assertEqual(resp_op.context["notas_atencion"][0]["texto"], nota2)
        self.assertEqual(resp_op.context["notas_atencion"][1]["texto"], nota1)

        # Verificar visibilidad en Detalle de atención de Recepción
        client_rec = Client()
        client_rec.force_login(self.recepcion)
        url_detalle = reverse("usuarios:recepcion_detalle_atencion", args=[folio.pk])
        resp_rec = client_rec.get(url_detalle)
        self.assertEqual(resp_rec.status_code, 200)
        self.assertContains(resp_rec, nota1)
        self.assertContains(resp_rec, nota2)
        self.assertContains(resp_rec, "Nota de atención")
        self.assertEqual(len(resp_rec.context["notas_atencion"]), 2)

    def test_agregar_nota_idempotente_y_rechaza_texto_distinto(self):
        folio = self.preparar_en_atencion()
        clave = uuid4()
        texto = "Nota única verificada."

        r1 = agregar_nota_atencion(
            actor=self.operador, folio_id=folio.pk, solicitud_id=clave, nota=texto
        )
        r2 = agregar_nota_atencion(
            actor=self.operador, folio_id=folio.pk, solicitud_id=clave, nota=texto
        )
        self.assertFalse(r1.repetida)
        self.assertTrue(r2.repetida)
        self.assertEqual(r1.evento_id, r2.evento_id)
        self.assertEqual(
            EventoFolio.objects.filter(
                folio=folio, operacion=EventoFolio.Operacion.NOTA_ATENCION
            ).count(),
            1,
        )

        with self.assertRaises(ValidationError):
            agregar_nota_atencion(
                actor=self.operador,
                folio_id=folio.pk,
                solicitud_id=clave,
                nota="Otro contenido distinto",
            )

    def test_agregar_nota_rechazado_en_llamado_cerrado_ajeno_o_vacio(self):
        folio_llamado = self.preparar_llamado()
        with self.assertRaises(ValidationError):
            agregar_nota_atencion(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nota="Aún no inicia",
            )

        iniciar_atencion(actor=self.operador, folio_id=folio_llamado.pk, solicitud_id=uuid4())
        with self.assertRaises(PermissionDenied):
            agregar_nota_atencion(
                actor=self.otro_operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nota="Operador ajeno",
            )

        for vacio in ("", "   ", None):
            with self.assertRaises(ValidationError):
                agregar_nota_atencion(
                    actor=self.operador,
                    folio_id=folio_llamado.pk,
                    solicitud_id=uuid4(),
                    nota=vacio,
                )

        finalizar_atencion(
            actor=self.operador,
            folio_id=folio_llamado.pk,
            solicitud_id=uuid4(),
            resultado=Folio.Estado.FINALIZADO,
            notas_resolucion="Resuelto.",
        )
        with self.assertRaises(PermissionDenied):
            agregar_nota_atencion(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nota="Ya finalizado",
            )

    def test_vista_post_nota_prg_idempotencia_y_vacio_400(self):
        self.preparar_en_atencion()
        pagina = self.client.get(self.url_actual)
        self.assertIn("form_nota", pagina.context)
        self.assertContains(pagina, 'id="dialog-nota-atencion"')
        self.assertNotContains(pagina, 'id="dialog-cerrar-ausencia"')

        token = pagina.context["form_nota"]["token"].value()
        resp_err = self.client.post(self.url_nota, {"token": token, "nota": "  "})
        self.assertEqual(resp_err.status_code, 400)

        payload = {"token": token, "nota": "Documento cotejado con original."}
        resp = self.client.post(self.url_nota, payload, follow=True)
        self.assertRedirects(resp, self.url_actual)
        self.assertContains(resp, "Se registró la nota de atención.")
        self.assertContains(resp, "Documento cotejado con original.")

        resp_rep = self.client.post(self.url_nota, payload, follow=True)
        self.assertRedirects(resp_rep, self.url_actual)
        self.assertContains(resp_rep, "Solicitud ya procesada")


class TrasladarOperadorTests(OperadorAccionesBaseTest):
    def test_trasladar_desde_en_atencion_libera_y_conserva_llegada_original(self):
        folio = self.preparar_en_atencion(nombre="Ciudadano Trasladado")
        llegada_inicial = folio.llegada_original
        inicio_previo = folio.inicio_atencion
        clave = uuid4()
        motivo = "Corresponde a Catastro por constancia de clave catastral."

        res = trasladar_folio_operador(
            actor=self.operador,
            folio_id=folio.pk,
            solicitud_id=clave,
            nueva_oficina_id=self.oficina_b.pk,
            nuevo_tramite_id=self.tramite_b1.pk,
            motivo=motivo,
        )

        self.assertFalse(res.repetida)
        self.assertEqual(res.operacion, SolicitudOperador.Operacion.TRASLADAR)
        self.assertEqual(res.resultado, EstadoAccionOperador.TRASLADADO)
        self.assertEqual(res.oficina_destino_id, self.oficina_b.pk)
        self.assertEqual(res.tramite_destino_id, self.tramite_b1.pk)

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
        self.assertIsNone(folio.operador_responsable)
        self.assertIsNone(folio.inicio_atencion)
        self.assertEqual(folio.oficina_id, self.oficina_b.pk)
        self.assertEqual(folio.tramite_id, self.tramite_b1.pk)
        self.assertEqual(folio.llegada_original, llegada_inicial)

        evento = EventoFolio.objects.get(pk=res.evento_id)
        self.assertEqual(evento.operacion, EventoFolio.Operacion.TRASLADO)
        self.assertEqual(evento.estado_anterior, Folio.Estado.EN_ATENCION)
        self.assertEqual(evento.estado_nuevo, Folio.Estado.EN_ESPERA)
        self.assertEqual(evento.operador_responsable_id, self.operador.pk)
        self.assertEqual(evento.oficina_contexto_id, self.oficina_b.pk)
        self.assertEqual(evento.datos_iniciales["oficina_origen_id"], self.oficina_a.pk)
        self.assertEqual(evento.datos_iniciales["oficina_destino_id"], self.oficina_b.pk)
        self.assertEqual(evento.datos_iniciales["tramite_origen_id"], self.tramite_a1.pk)
        self.assertEqual(evento.datos_iniciales["tramite_destino_id"], self.tramite_b1.pk)
        self.assertEqual(evento.datos_iniciales["motivo"], motivo)
        self.assertEqual(evento.datos_iniciales["inicio_atencion_previo"], inicio_previo.isoformat())

    def test_folio_trasladado_entra_en_cola_destino_con_prioridad_y_puede_reanudar_flujo(self):
        folio_antiguo = self.preparar_en_atencion(nombre="Primero en llegar")
        # Registrar otro folio más reciente directamente en Catastro
        folio_reciente = self.registrar_folio_espera(
            oficina=self.oficina_b, tramite=self.tramite_b1, nombre="Segundo en llegar"
        )
        self.assertLess(folio_antiguo.llegada_original, folio_reciente.llegada_original)

        trasladar_folio_operador(
            actor=self.operador,
            folio_id=folio_antiguo.pk,
            solicitud_id=uuid4(),
            nueva_oficina_id=self.oficina_b.pk,
            nuevo_tramite_id=self.tramite_b1.pk,
            motivo="Se requiere trámite catastral.",
        )

        # Aparece primero en la cola del operador de oficina B por su llegada_original
        pendientes_b = consultar_pendientes_operador(actor=self.otro_operador)
        self.assertEqual([item.folio_id for item in pendientes_b.pendientes], [folio_antiguo.pk, folio_reciente.pk])

        # El operador de Catastro puede llamarlo e iniciar atención sin conflicto
        llamado = llamar_siguiente(actor=self.otro_operador, solicitud_id=uuid4())
        self.assertEqual(llamado.folio_id, folio_antiguo.pk)
        iniciar_atencion(actor=self.otro_operador, folio_id=folio_antiguo.pk, solicitud_id=uuid4())
        folio_antiguo.refresh_from_db()
        self.assertEqual(folio_antiguo.estado, Folio.Estado.EN_ATENCION)
        self.assertEqual(folio_antiguo.operador_responsable_id, self.otro_operador.pk)
        self.assertIsNotNone(folio_antiguo.inicio_atencion)

    def test_trasladar_idempotente_y_rechaza_destino_o_motivo_distinto(self):
        folio = self.preparar_en_atencion()
        clave = uuid4()
        motivo = "Reasignación por incidencia."

        r1 = trasladar_folio_operador(
            actor=self.operador,
            folio_id=folio.pk,
            solicitud_id=clave,
            nueva_oficina_id=self.oficina_b.pk,
            nuevo_tramite_id=self.tramite_b1.pk,
            motivo=motivo,
        )
        r2 = trasladar_folio_operador(
            actor=self.operador,
            folio_id=folio.pk,
            solicitud_id=clave,
            nueva_oficina_id=self.oficina_b.pk,
            nuevo_tramite_id=self.tramite_b1.pk,
            motivo=motivo,
        )
        self.assertFalse(r1.repetida)
        self.assertTrue(r2.repetida)
        self.assertEqual(r1.evento_id, r2.evento_id)
        self.assertEqual(
            EventoFolio.objects.filter(
                folio=folio, operacion=EventoFolio.Operacion.TRASLADO
            ).count(),
            1,
        )

        # Misma clave con destino distinto
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio.pk,
                solicitud_id=clave,
                nueva_oficina_id=self.oficina_a.pk,
                nuevo_tramite_id=self.tramite_a2.pk,
                motivo=motivo,
            )

        # Misma clave con motivo distinto
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio.pk,
                solicitud_id=clave,
                nueva_oficina_id=self.oficina_b.pk,
                nuevo_tramite_id=self.tramite_b1.pk,
                motivo="Otro motivo",
            )

    def test_trasladar_rechaza_estado_llamado_incompatibles_inactivos_y_sin_cambio(self):
        folio_llamado = self.preparar_llamado()
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_b.pk,
                nuevo_tramite_id=self.tramite_b1.pk,
                motivo="Aún en llamado",
            )

        iniciar_atencion(actor=self.operador, folio_id=folio_llamado.pk, solicitud_id=uuid4())

        # Operador ajeno
        with self.assertRaises(PermissionDenied):
            trasladar_folio_operador(
                actor=self.otro_operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_b.pk,
                nuevo_tramite_id=self.tramite_b1.pk,
                motivo="Ajeno",
            )

        # Trámite incompatible con oficina destino
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_b.pk,
                nuevo_tramite_id=self.tramite_a2.pk,
                motivo="Incompatible",
            )

        # Oficina inactiva
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_inactiva.pk,
                nuevo_tramite_id=self.tramite_inactivo_of.pk,
                motivo="Oficina inactiva",
            )

        # Trámite inactivo
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_b.pk,
                nuevo_tramite_id=self.tramite_b_inactivo.pk,
                motivo="Trámite inactivo",
            )

        # Misma oficina y mismo trámite
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_a.pk,
                nuevo_tramite_id=self.tramite_a1.pk,
                motivo="Sin cambio real",
            )

        # Motivo vacío
        with self.assertRaises(ValidationError):
            trasladar_folio_operador(
                actor=self.operador,
                folio_id=folio_llamado.pk,
                solicitud_id=uuid4(),
                nueva_oficina_id=self.oficina_b.pk,
                nuevo_tramite_id=self.tramite_b1.pk,
                motivo="   ",
            )

    def test_vista_post_trasladar_prg_idempotencia_y_errores_400(self):
        folio = self.preparar_en_atencion()
        pagina = self.client.get(self.url_actual)
        self.assertIn("form_trasladar", pagina.context)
        self.assertContains(pagina, 'id="dialog-trasladar-folio"')
        token = pagina.context["form_trasladar"]["token"].value()

        # Trámite de oficina A enviado con oficina B -> 400
        resp_incomp = self.client.post(
            self.url_trasladar,
            {
                "token": token,
                "oficina": self.oficina_b.pk,
                "tramite": self.tramite_a1.pk,
                "motivo": "Intento incompatible",
            },
        )
        self.assertEqual(resp_incomp.status_code, 400)
        self.assertContains(resp_incomp, "Revisar solicitud", status_code=400)

        payload = {
            "token": token,
            "oficina": self.oficina_b.pk,
            "tramite": self.tramite_b1.pk,
            "motivo": "Trámite corresponde a Catastro.",
        }
        resp = self.client.post(self.url_trasladar, payload, follow=True)
        self.assertRedirects(resp, self.url_actual)
        self.assertContains(resp, "Se trasladó el folio a la oficina destino")
        self.assertContains(resp, "Sin folio actual")

        folio.refresh_from_db()
        self.assertEqual(folio.estado, Folio.Estado.EN_ESPERA)
        self.assertEqual(folio.oficina_id, self.oficina_b.pk)
        self.assertEqual(folio.tramite_id, self.tramite_b1.pk)

        # Reenvío idempotente
        resp_rep = self.client.post(self.url_trasladar, payload, follow=True)
        self.assertRedirects(resp_rep, self.url_actual)
        self.assertContains(resp_rep, "Solicitud ya procesada")


class CheckConstraintsPostgresOperadorAccionesTests(OperadorAccionesBaseTest):
    def test_check_constraints_postgres_rechazan_eventos_y_solicitudes_incoherentes(self):
        folio = self.preparar_en_atencion()
        ahora = timezone.now() + timedelta(seconds=1)

        # 1. NOTA_ATENCION fuera de EN_ATENCION
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ev = EventoFolio(
                    folio=folio,
                    actor=self.operador,
                    fecha=ahora,
                    operacion=EventoFolio.Operacion.NOTA_ATENCION,
                    estado_anterior=Folio.Estado.LLAMADO,
                    estado_nuevo=Folio.Estado.LLAMADO,
                    operador_responsable=self.operador,
                    oficina_contexto=self.oficina_a,
                    datos_iniciales={"nota": "Inválida"},
                )
                models.Model.save(ev, force_insert=True)

        # 2. CIERRE_AUSENCIA desde LLAMADO sin operador_responsable
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ev = EventoFolio(
                    folio=folio,
                    actor=self.operador,
                    fecha=ahora,
                    operacion=EventoFolio.Operacion.CIERRE_AUSENCIA,
                    estado_anterior=Folio.Estado.LLAMADO,
                    estado_nuevo=Folio.Estado.AUSENTE,
                    operador_responsable=None,
                    oficina_contexto=self.oficina_a,
                    datos_iniciales={"motivo": "Sin responsable"},
                )
                models.Model.save(ev, force_insert=True)

        # 3. TRASLADO desde EN_ATENCION sin operador_responsable
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ev = EventoFolio(
                    folio=folio,
                    actor=self.operador,
                    fecha=ahora,
                    operacion=EventoFolio.Operacion.TRASLADO,
                    estado_anterior=Folio.Estado.EN_ATENCION,
                    estado_nuevo=Folio.Estado.EN_ESPERA,
                    operador_responsable=None,
                    oficina_contexto=self.oficina_b,
                    datos_iniciales={"motivo": "Sin responsable"},
                )
                models.Model.save(ev, force_insert=True)

        # 4. Folio EN_ESPERA conservando inicio_atencion viola folios_folio_estado_responsable
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                folio.estado = Folio.Estado.EN_ESPERA
                folio.operador_responsable = None
                models.Model.save(folio, force_update=True, update_fields=["estado", "operador_responsable"])

        # 5. SolicitudOperador NOTA_ATENCION sin motivo_solicitado viola folios_solicitud_campos_coherentes
        res_nota = agregar_nota_atencion(
            actor=self.operador, folio_id=folio.pk, solicitud_id=uuid4(), nota="Nota válida."
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                sol = SolicitudOperador(
                    operador=self.operador,
                    solicitud_id=uuid4(),
                    operacion=SolicitudOperador.Operacion.NOTA_ATENCION,
                    folio_objetivo=folio,
                    folio_resultado=folio,
                    evento_folio_resultado_id=res_nota.evento_id,
                    motivo_solicitado="   ",
                    resultado=SolicitudOperador.Resultado.NOTA_REGISTRADA,
                    confirmada_en=ahora,
                )
                models.Model.save(sol, force_insert=True)
