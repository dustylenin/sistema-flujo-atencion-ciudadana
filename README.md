# Sistema de Flujo de Atención Ciudadana

Sistema web institucional para gestionar, supervisar y auditar de extremo a extremo el flujo de atención presencial a ciudadanos en una red de oficinas de una dependencia pública, desde la recepción hasta la resolución o intervención administrativa.

Construido con **Django 5.2 LTS** y **PostgreSQL 16**, el proyecto aplica una arquitectura estricta orientada a servicios transaccionales, barreras en el ORM, invariantes declarativos en base de datos (`CheckConstraint` y `UniqueConstraint` parciales), idempotencia mediante intenciones firmadas y consultas agregadas verificadas contra problemas `N+1`.

---

## Estado actual del proyecto

**Versión 1 completada y verificada.** Todos los módulos funcionales para los tres roles del sistema (**Administrador**, **Recepción** y **Operador**) se encuentran implementados, integrados y cubiertos por pruebas automatizadas sobre PostgreSQL real:

- **Suite automatizada Django + PostgreSQL:** **614 pruebas** pasando con `0` errores (`config.settings_test_migrations`, aplicando las migraciones reales).
- **Pruebas unitarias de interfaz progresiva (JavaScript):** **8 pruebas** (`static/js/recepcion.test.cjs` y `static/js/operador.test.cjs`).
- **Migraciones aplicadas:** **29 migraciones en total** (15 de infraestructura de Django y 14 del dominio: hasta `usuarios.0002`, `oficinas.0003`, `tramites.0001` y `folios.0008_intervenciones_admin`), con `0` migraciones o cambios de modelo pendientes (`manage.py check` y `makemigrations --check --dry-run` limpios).

---

## Arquitectura y garantías técnicas

- **Zona horaria e internacionalización:** `America/Hermosillo` (`LANGUAGE_CODE = "es-mx"`, `USE_TZ = True`), garantizando cortes diarios locales exactos en tableros, historiales y métricas operativas.
- **Patrón estricto de Servicios y barreras en el ORM:**
  - `RegistroFolioServicio` (`Folio`, `EventoFolio`, `PausaOperador`, `EventoDisponibilidad`, `SolicitudOperador`) y `RegistroServicio` (`AsignacionOperadorOficina`, `EventoAsignacion`) bloquean `.save()`, `.delete()` y escrituras masivas directas fuera de los servicios autorizados.
  - `CatalogoBase` (`Oficina`, `Tramite`) prohíbe el borrado físico, exige nombres con contenido visible, preserva unicidad normalizada (`Lower(Trim("nombre"))`) e impide cambiar la oficina responsable de un trámite una vez creado.
  - `Usuario` exige `rol` explícito (`ADMINISTRADOR`, `RECEPCION`, `OPERADOR`), desacopla `is_staff`/`is_superuser` de los permisos funcionales e impide cambiar el rol de una cuenta `OPERADOR` existente.
- **Concurrencia determinista y transacciones atómicas:** Todos los servicios de escritura operan con `router.db_for_write(...)`, `transaction.atomic(using=using)` y bloqueos por fila `select_for_update()` adquiridos en orden canónico (`Usuario → Oficina → Tramite → Asignacion → Pausa → Folio`) para evitar condiciones de carrera y interbloqueos (*deadlocks*).
- **Integridad declarativa en PostgreSQL:**
  - `folios_folio_estado_responsable`: garantiza en motor SQL la correspondencia exacta entre `estado`, `operador_responsable` e `inicio_atencion`.
  - `folios_folio_actual_unico`: `UniqueConstraint` parcial que impide que un operador tenga más de un folio activo (`LLAMADO` o `EN_ATENCION`) simultáneamente en toda la red de oficinas.
  - `folios_pausa_abierta_unica`: garantiza a lo sumo una pausa abierta (`fin IS NULL`) por operador.
  - `folios_evento_campos_coherentes` y `folios_solicitud_campos_coherentes`: validan transiciones de estado, actores, asignaciones autorizantes y carga JSON obligatoria en cada operación auditable.
- **Idempotencia con intenciones firmadas:** Todas las mutaciones del operador combinan tokens firmados (`django.core.signing`) vinculados a `(actor_id, operacion, solicitud_id, destino, pausa_id/folio_id)` con comprobantes durables en `SolicitudOperador`, evitando transiciones duplicadas ante reenvíos o dobles clics.
- **Prevención de consultas `N+1` y seguridad HTTP:** Las listas, tableros KPI y bitácoras utilizan `select_related`, `Exists`, `Subquery` y agregaciones nativas en PostgreSQL (`Count(..., filter=...)`, `Avg(DurationField)`), verificadas explícitamente con `assertNumQueries`. Todas las vistas autenticadas revalidan cuenta activa y rol en tiempo real mediante `@requiere_rol(...)` e incluyen `Cache-Control: no-store`.

---

## Ciclo de vida del folio

```text
[Recepción] ──► EN_ESPERA ──(Traslado en espera / Cierre por ausencia)
                    │
             (Llamar siguiente)
                    ▼
                 LLAMADO ───(Cerrar por ausencia en llamado ──► AUSENTE)
                    │
            (Iniciar atención)
                    ▼
               EN_ATENCION ─┬─► (Notas de atención intermedias: conserva EN_ATENCION)
                    │       └─► (Traslado por incidencia ──► EN_ESPERA conservando llegada_original)
         (Finalizar atención)
              ┌─────┴─────┐
              ▼           ▼
         FINALIZADO    DENEGADO
```

- **Intervenciones exclusivas del Administrador:**
  - **Reasignar folio** (`REASIGNACION_ADMIN`): sobre folios en `LLAMADO` o `EN_ATENCION`, permite devolverlos a `EN_ESPERA` o transferirlos a otro operador activo, libre y con asignación activa en la oficina.
  - **Restaurar a espera** (`RESTAURACION_ADMIN`): sobre folios cerrados (`FINALIZADO`, `DENEGADO`, `AUSENTE`), los devuelve a `EN_ESPERA` validando que su oficina y trámite sigan activos y conservando intacta su `llegada_original`.

---

## Mapa completo de rutas y capacidades por rol

### Acceso común

| Ruta | Método | Descripción |
| --- | --- | --- |
| `/` | `GET` | Redirección automática al panel correspondiente al rol autenticado. |
| `/acceso/` | `GET`, `POST` | Inicio de sesión institucional (ignora parámetros `next` externos o cruzados). |
| `/salir/` | `POST` | Cierre seguro de sesión con protección CSRF. |

### Rol Administrador (`/administracion/`)

| Ruta | Método | Capacidad |
| --- | --- | --- |
| `/administracion/` | `GET` | **Resumen operativo:** KPIs agregados por periodo y oficina (registrados, estados, tasa de finalización, espera promedio en PostgreSQL, traslados, ausencias, pausas del periodo y abiertas), desglose por oficina y estado operativo en vivo. |
| `/administracion/usuarios/` | `GET`, `POST` | **Gestión de usuarios:** listado con filtros (`q`, `rol`, `estado`) y alta mediante `Usuario.objects.create_user(...)`. |
| `/administracion/usuarios/<int:usuario_id>/editar/` | `POST` | Edición de nombre, cuenta, rol (bloqueado si es `OPERADOR`) y estado (impide auto-desactivación del administrador en sesión). |
| `/administracion/usuarios/<int:usuario_id>/password/` | `POST` | Cambio administrativo de contraseña con validadores de Django y preservación de sesión propia (`update_session_auth_hash`). |
| `/administracion/usuarios/<int:usuario_id>/estado/` | `POST` | Activación / desactivación transaccional de cuentas (sin borrado físico). |
| `/administracion/oficinas/` | `GET`, `POST` | **Gestión de oficinas:** catálogo con filtros (`q`, `estado`), conteo de trámites/operadores y alta en modal. |
| `/administracion/oficinas/<int:oficina_id>/editar/` | `POST` | Edición de nombre y estado con validación de unicidad global normalizada. |
| `/administracion/oficinas/<int:oficina_id>/estado/` | `POST` | Alternancia de estado activo/inactivo respetando `CatalogoBase`. |
| `/administracion/tramites/` | `GET`, `POST` | **Gestión de trámites:** catálogo filtrable por texto, estado y oficina responsable, con alta en modal. |
| `/administracion/tramites/<int:tramite_id>/editar/` | `POST` | Edición de trámite manteniendo inmutable su oficina responsable. |
| `/administracion/tramites/<int:tramite_id>/estado/` | `POST` | Activación / desactivación lógica del trámite. |
| `/administracion/asignaciones/` | `GET`, `POST` | **Asignaciones:** sincronización atómica de oficinas por operador (`crear_asignacion`, `reactivar_asignacion`, `desactivar_asignacion`) con trazabilidad en `EventoAsignacion`. |
| `/administracion/historial/` | `GET` | **Historial e incidencias:** consulta global paginada con pestañas `todos` e `incidencias` (detecta traslados, ausencias, denegaciones, intervenciones y folios activos con operador desactivado). |
| `/administracion/historial/<uuid:folio_id>/` | `GET` | Detalle administrativo completo con alertas operativas, notas e historial auditable. |
| `/administracion/historial/<uuid:folio_id>/reasignar/` | `POST` | Reasignación administrativa a cola en espera o a otro operador elegible. |
| `/administracion/historial/<uuid:folio_id>/restaurar/` | `POST` | Restauración administrativa de folios cerrados a `EN_ESPERA`. |
| `/administracion/registro-actividad/` | `GET` | **Registro de actividad:** bitácora centralizada que consolida `EventoFolio`, `EventoAsignacion` y `EventoDisponibilidad`/`PausaOperador` (integrando `consultar_pausas`), con filtros combinables y modal de detalle. |

### Rol Recepción (`/recepcion/`)

| Ruta | Método | Capacidad |
| --- | --- | --- |
| `/recepcion/` | `GET`, `POST` | **Nueva atención:** registro de ciudadano con oficina y trámite activos mediante `registrar_folio`. |
| `/recepcion/tramites/` | `GET` | Endpoint auxiliar JSON de trámites activos por oficina para carga progresiva (funciona también sin JS). |
| `/recepcion/confirmacion/<uuid:folio_id>/` | `GET` | Comprobante del folio registrado restringido al autor de recepción, con enlace directo al detalle. |
| `/recepcion/atenciones/` | `GET` | **Atenciones del día:** contadores en vivo del día local y listado filtrable por `q`, `oficina`, `tramite` y `estado`. |
| `/recepcion/atenciones/<uuid:folio_id>/` | `GET` | **Detalle de atención:** datos del ciudadano, asignación actual, tiempos, notas e historial completo. |
| `/recepcion/atenciones/<uuid:folio_id>/editar-ciudadano/` | `POST` | Corrección auditada (`EDICION_CIUDADANO`) de nombre, correo y teléfono en folios no terminales. |
| `/recepcion/atenciones/<uuid:folio_id>/trasladar/` | `POST` | Traslado de oficina/trámite para folios en `EN_ESPERA` conservando `llegada_original`. |
| `/recepcion/atenciones/<uuid:folio_id>/cerrar-ausencia/` | `POST` | Cierre terminal por ausencia (`AUSENTE`) con motivo obligatorio para folios en `EN_ESPERA`. |
| `/recepcion/status/` | `GET` | **Status de oficinas:** tablero en tiempo real de disponibilidad (`Disponible`, `En pausa`, `Sin operadores`), operadores y colas por oficina activa. |

### Rol Operador (`/operacion/`)

| Ruta | Método | Capacidad |
| --- | --- | --- |
| `/operacion/` | `GET` | **Cola de atención:** pendientes unificados de sus oficinas asignadas ordenados por `llegada_original` (paginación por cursor firmado de 50 registros) y barra de disponibilidad. |
| `/operacion/llamar/` | `POST` | Llamado idempotente del ciudadano con mayor antigüedad disponible (`EN_ESPERA → LLAMADO`). |
| `/operacion/pausar/` | `POST` | Apertura idempotente de pausa con motivo obligatorio (conserva el folio actual si existe). |
| `/operacion/reanudar/` | `POST` | Cierre idempotente de la pausa abierta del operador. |
| `/operacion/actual/` | `GET` | **Atención actual:** panel de trabajo sobre el folio propio en `LLAMADO` o `EN_ATENCION`, con notas previas y modales operativos. |
| `/operacion/iniciar/` | `POST` | Inicio idempotente de atención (`LLAMADO → EN_ATENCION`, requiere no estar en pausa). |
| `/operacion/ausente/` | `POST` | Cierre idempotente por ausencia desde `LLAMADO` (`LLAMADO → AUSENTE`), liberando al operador. |
| `/operacion/nota/` | `POST` | Registro idempotente de notas intermedias (`NOTA_ATENCION`) durante `EN_ATENCION`. |
| `/operacion/trasladar/` | `POST` | Traslado idempotente por incidencia desde `EN_ATENCION` a otra oficina/trámite activos (`EN_ATENCION → EN_ESPERA`), conservando `llegada_original`. |
| `/operacion/finalizar/` | `POST` | Resolución idempotente (`FINALIZADO` o `DENEGADO`) con notas de resolución obligatorias. |
| `/operacion/historial/` | `GET` | **Historial de atenciones:** consulta paginada con filtros (`q`, `alcance`, `oficina`, `estado`, `desde`, `hasta`) restringida estrictamente al alcance del operador. |
| `/operacion/historial/<uuid:folio_id>/` | `GET` | Detalle histórico en solo lectura (devuelve `404` ante cualquier folio ajeno sin participación del operador). |

---

## Tecnologías y estructura del repositorio

- **Backend:** Python 3.12+ (compatible con Python 3.14), Django **5.2.17 LTS**, Psycopg **3.3.6**, `python-dotenv` **1.2.4**.
- **Base de datos:** PostgreSQL **16+** (sin *fallback* a SQLite).
- **Frontend:** Plantillas semánticas de Django, CSS institucional responsivo propio (`static/css/recepcion.css`, `static/css/operador.css`), modales nativos `<dialog>` HTML5 y mejoras progresivas en JavaScript sin dependencias externas.

```text
config/          Configuración principal, entornos aislados de prueba, URLs raíz y WSGI/ASGI
usuarios/        Modelo Usuario personalizado, autenticación, vistas de gestión/resumen y pruebas
oficinas/        Catálogo de oficinas, asignaciones operador-oficina, eventos, servicios y pruebas
tramites/        Catálogo de trámites con oficina responsable inmutable, vistas y pruebas
folios/          Ciclo completo del folio, pausas, intenciones firmadas, auditoría, vistas y pruebas
templates/       Plantillas base y pantallas de Acceso, Administración, Recepción y Operador
static/          Hojas de estilo institucionales (css/) y scripts progresivos con sus tests (js/)
docs/            Acuerdos funcionales, decisiones de arquitectura (ADR) y registros de pruebas
```

### Estado de migraciones del dominio

- `usuarios`: `0001_initial`, `0002_alter_usuario_options`
- `oficinas`: `0001_initial`, `0002_asignacionoperadoroficina_eventoasignacion_and_more`, `0003_eventoasignacion_desactivacion`
- `tramites`: `0001_initial`
- `folios`: `0001_initial`, `0002_pausaoperador_eventodisponibilidad_solicitudoperador_and_more`, `0003_llamado_y_reserva`, `0004_inicio_de_atencion`, `0005_resolucion_de_atencion`, `0006_acciones_recepcion`, `0007_acciones_operador`, `0008_intervenciones_admin`

---

## Instalación y arranque local

### 1. Entorno virtual y dependencias

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
```

### 2. Base de datos PostgreSQL y variables de entorno

Crear el rol y la base de datos local en PostgreSQL (si aún no existen):

```sql
CREATE ROLE atencion_app LOGIN;
\password atencion_app
CREATE DATABASE atencion_ciudadana OWNER atencion_app;
```

Copiar `.env.example` a `.env` (ignorado por Git) y configurar credenciales reales:

```bash
cp -n .env.example .env
chmod 600 .env
```

Variables requeridas en `.env`:

```dotenv
DJANGO_SECRET_KEY=REEMPLAZAR_CON_CLAVE_ALEATORIA_SEGURA
DJANGO_DEBUG=true
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
POSTGRES_DB=atencion_ciudadana
POSTGRES_USER=atencion_app
POSTGRES_PASSWORD=REEMPLAZAR_CON_CONTRASENA
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
```

### 3. Migraciones, cuenta inicial de Administrador y servidor

`Usuario` exige especificar explícitamente el rol al crear cuentas por línea de comandos (`--rol ADMINISTRADOR`):

```bash
./.venv/bin/python manage.py check
./.venv/bin/python manage.py migrate
./.venv/bin/python manage.py createsuperuser --username admin --rol ADMINISTRADOR
./.venv/bin/python manage.py runserver 127.0.0.1:8000
```

Abrir `http://127.0.0.1:8000/acceso/` en el navegador. Desde el panel de **Administrador** (`/administracion/`) se dan de alta las oficinas, trámites, cuentas de `RECEPCION` y `OPERADOR`, y sus asignaciones.

---

## Verificación de salud y ejecución de pruebas

### Comprobaciones estructurales de Django

```bash
./.venv/bin/python manage.py check
./.venv/bin/python manage.py makemigrations --check --dry-run
```

### Suite completa en PostgreSQL (`614` pruebas)

La configuración `config.settings_test_migrations` ejecuta la suite completa sobre la base aislada de pruebas (`test_atencion_catalogos_migraciones` con el rol sin privilegios `atencion_test` configurado mediante `TEST_POSTGRES_*` en `.env`), aplicando todas las migraciones reales:

```bash
# Si el rol atencion_test tiene CREATEDB:
./.venv/bin/python manage.py test --settings=config.settings_test_migrations

# En entornos donde atencion_test no tiene CREATEDB y la base aislada ya fue pre-creada:
./.venv/bin/python manage.py test --settings=config.settings_test_migrations --keepdb --parallel 1
```

### Pruebas de mejoras progresivas en JavaScript (`8` pruebas)

```bash
node --test static/js/recepcion.test.cjs static/js/operador.test.cjs
```

---

## Documentación adicional del proyecto

La carpeta [`docs/`](docs/) conserva los documentos de análisis funcional, decisiones de arquitectura (ADR) y bitácoras históricas de validación por etapa:

- **Producto y reglas de negocio:** [Acuerdos vigentes](docs/acuerdos-vigentes.md), [Visión](docs/vision.md), [Requisitos](docs/requirements.md) y [Flujos de usuario](docs/user-flow.md).
- **Decisiones de arquitectura (ADR):** [`docs/decisiones/`](docs/decisiones/) (`001` a `013`: modelo de usuarios y roles, catálogos y asignaciones, cola conjunta, registro inicial, pausas y disponibilidad, llamado y reserva, acceso por rol, nueva atención, lecturas e integración de pantallas de operador e inicio de atención).
- **Registros históricos de validación en PostgreSQL:** [`docs/pruebas/`](docs/pruebas/) (`001` a `019`).
