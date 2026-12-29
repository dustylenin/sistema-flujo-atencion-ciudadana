from django.urls import path

from folios import views as recepcion_views
from folios import views_actividad as admin_actividad_views
from folios import views_admin as admin_folios_views
from folios import views_operador as operador_views
from folios import views_recepcion as recepcion_seguimiento_views
from oficinas import views as oficinas_views
from oficinas import views_asignaciones as asignaciones_views
from tramites import views as tramites_views

from . import views, views_admin


app_name = "usuarios"
urlpatterns = [
    path("", views.inicio, name="inicio"),
    path("acceso/", views.AccesoView.as_view(), name="login"),
    path("salir/", views.SalirView.as_view(), name="logout"),
    path("recepcion/", recepcion_views.nueva_atencion, name="recepcion"),
    path("recepcion/tramites/", recepcion_views.tramites, name="recepcion_tramites"),
    path("recepcion/confirmacion/<uuid:folio_id>/", recepcion_views.confirmacion, name="recepcion_confirmacion"),
    path("recepcion/atenciones/", recepcion_seguimiento_views.atenciones_dia, name="recepcion_atenciones"),
    path("recepcion/atenciones/<uuid:folio_id>/", recepcion_seguimiento_views.detalle_atencion, name="recepcion_detalle_atencion"),
    path("recepcion/atenciones/<uuid:folio_id>/editar-ciudadano/", recepcion_seguimiento_views.editar_ciudadano, name="recepcion_editar_ciudadano"),
    path("recepcion/atenciones/<uuid:folio_id>/trasladar/", recepcion_seguimiento_views.trasladar_folio, name="recepcion_trasladar_folio"),
    path("recepcion/atenciones/<uuid:folio_id>/cerrar-ausencia/", recepcion_seguimiento_views.cerrar_ausencia, name="recepcion_cerrar_ausencia"),
    path("recepcion/status/", recepcion_seguimiento_views.status_oficinas, name="recepcion_status"),
    path("operacion/", operador_views.cola, name="operacion"),
    path("operacion/actual/", operador_views.actual, name="operador_actual"),
    path("operacion/llamar/", operador_views.llamar, name="operador_llamar"),
    path("operacion/pausar/", operador_views.pausar, name="operador_pausar"),
    path("operacion/reanudar/", operador_views.reanudar, name="operador_reanudar"),
    path("operacion/iniciar/", operador_views.iniciar, name="operador_iniciar"),
    path("operacion/finalizar/", operador_views.finalizar, name="operador_finalizar"),
    path("operacion/ausente/", operador_views.cerrar_ausencia, name="operador_ausente"),
    path("operacion/nota/", operador_views.registrar_nota, name="operador_nota"),
    path("operacion/trasladar/", operador_views.trasladar, name="operador_trasladar"),
    path("operacion/historial/", operador_views.historial_operador, name="operador_historial"),
    path("operacion/historial/<uuid:folio_id>/", operador_views.detalle_historial_operador, name="operador_detalle_historial"),
    path("administracion/", views.administracion, name="administracion"),
    path("administracion/usuarios/", views_admin.gestion_usuarios, name="gestion_usuarios"),
    path("administracion/usuarios/<int:usuario_id>/editar/", views_admin.editar_usuario, name="editar_usuario"),
    path("administracion/usuarios/<int:usuario_id>/password/", views_admin.cambiar_password_usuario, name="cambiar_password_usuario"),
    path("administracion/usuarios/<int:usuario_id>/estado/", views_admin.cambiar_estado_usuario, name="cambiar_estado_usuario"),
    path("administracion/oficinas/", oficinas_views.gestion_oficinas, name="admin_oficinas"),
    path("administracion/tramites/", tramites_views.gestion_tramites, name="admin_tramites"),
    path("administracion/asignaciones/", asignaciones_views.gestion_asignaciones, name="gestion_asignaciones"),
    path("administracion/historial/", admin_folios_views.historial_admin, name="admin_historial"),
    path("administracion/historial/<uuid:folio_id>/", admin_folios_views.detalle_historial_admin, name="admin_detalle_historial"),
    path("administracion/historial/<uuid:folio_id>/reasignar/", admin_folios_views.reasignar_folio_admin_view, name="admin_reasignar_folio"),
    path("administracion/historial/<uuid:folio_id>/restaurar/", admin_folios_views.restaurar_folio_admin_view, name="admin_restaurar_folio"),
    path("administracion/registro-actividad/", admin_actividad_views.registro_actividad, name="admin_registro_actividad"),
]
