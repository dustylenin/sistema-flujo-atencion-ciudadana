from django.urls import path

from . import views

app_name = "oficinas"

urlpatterns = [
    path("", views.gestion_oficinas, name="gestion_oficinas"),
    path("<int:oficina_id>/editar/", views.editar_oficina, name="editar_oficina"),
    path("<int:oficina_id>/estado/", views.cambiar_estado_oficina, name="cambiar_estado_oficina"),
]
