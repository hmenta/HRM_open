# HRM Open — Política de desarrollo y contribución

## 1. Organización del proyecto

HRM Open mantiene una separación entre el desarrollo del producto principal y sus diferentes modalidades de distribución.

El objetivo es conservar una versión estable del producto, permitiendo que las adaptaciones de instalación y despliegue evolucionen independientemente.

## 2. Flujo oficial de ramas

El flujo de desarrollo establecido es:

**DEVELOP → MAIN → RAMAS DE DISTRIBUCIÓN**

### `develop` — Desarrollo e integración

- Es la rama de integración de nuevas funcionalidades y correcciones.
- Las nuevas funcionalidades deben desarrollarse en ramas independientes.
- Las modificaciones se incorporan mediante Pull Requests.
- Aquí se integran y prueban los cambios antes de promoverlos a la versión estable.

### `main` — Versión estable

- Contiene la versión estable del producto HRM Open.
- Recibe cambios desde `develop` una vez revisados y validados.
- No se utiliza para desarrollar directamente.
- No debe incorporar modificaciones exclusivas de una modalidad de instalación.

### Ramas de distribución

Son ramas destinadas a adaptar y distribuir HRM Open en distintos entornos.

Ejemplos:

- `feature/docker-postgresql`: distribución basada en Docker, PostgreSQL y despliegue Linux.
- `feature/instalacion-portable`: instalacion en modo local en sistemas Windows.

Estas ramas:

- Reciben las actualizaciones funcionales provenientes de `main`.
- Mantienen sus configuraciones, instaladores y particularidades.
- No deben fusionarse íntegramente con `main`.
- No deben introducir dependencias de instalación específicas en el producto principal.

## 3. Desarrollo de nuevas funcionalidades

Toda funcionalidad que pertenezca al producto HRM Open debe desarrollarse tomando `develop` como punto de partida.

Una vez implementada y probada, se propone su incorporación a `develop` mediante un Pull Request.

Posteriormente, los cambios aprobados se promueven desde `develop` hacia `main`.

Finalmente, las ramas de distribución incorporan las actualizaciones de `main` mediante una integración controlada.

## 4. Correcciones específicas de distribución

Los cambios exclusivos de una modalidad de instalación deben permanecer en su correspondiente rama.

Por ejemplo:

- Configuración de Caddy: distribución Linux.
- Instaladores y servicios de Windows: distribución Windows.
- Funcionalidades de legajos, permisos, empleados y procesos de RR.HH.: producto principal.

Si una corrección detectada durante el trabajo sobre una distribución afecta al producto común, debe incorporarse primero a `develop`, promoverse a `main` y luego propagarse a las demás distribuciones.

## 5. Protección de la versión estable

No se deben incorporar directamente a `main` cambios experimentales, funcionalidades sin validar ni configuraciones exclusivas de una distribución.

Toda integración debe realizarse mediante Pull Requests y revisión de los cambios.

## 6. Principio general

**HRM Open es un único producto con múltiples modalidades de distribución.**

La lógica funcional del sistema debe mantenerse independiente de los mecanismos utilizados para instalarlo, ejecutarlo y administrarlo.

Esta política busca garantizar la evolución coordinada del producto principal y sus distribuciones para Linux, Windows y futuros entornos.
