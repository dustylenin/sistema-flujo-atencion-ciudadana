from django.urls import path

from . import views

app_name = "tramites"

urlpatterns = [
    path("", views.gestion_tramites, name="gestion_tramites"),
    path("<int:tramite_id>/editar/", views.editar_tramite, name="editar_tramite"),
    path("<int:tramite_id>/estado/", views.cambiar_estado_tramite, name="cambiar_estado_tramite"),
]
