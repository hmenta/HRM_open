# HRM Open

### Sistema modular de Gestión de Recursos Humanos

HRM Open es un sistema de gestión de Recursos Humanos desarrollado con Django y Python, diseñado para facilitar la administración integral del capital humano mediante una arquitectura modular, escalable y adaptable a diferentes organizaciones.

El proyecto busca ofrecer una solución flexible, con un núcleo funcional de acceso libre y la posibilidad de incorporar módulos adicionales según las necesidades de cada empresa.

> [!IMPORTANT]
> **Política de desarrollo y distribución**
>
> HRM Open mantiene un flujo de desarrollo separado de sus modalidades
> de instalación:
>
> `develop` → `main` → ramas de distribución (Linux / Windows).
>
> `main` contiene la versión estable del producto. Las ramas de
> distribución reciben sus actualizaciones, pero mantienen sus propias
> configuraciones e instaladores.
>
> Antes de contribuir, consultar [CONTRIBUTING.md](CONTRIBUTING.md).

## Objetivos del proyecto

- Digitalizar y centralizar los procesos de Recursos Humanos.
- Facilitar la administración de empleados y sus legajos.
- Mejorar el seguimiento de ausentismo, permisos y licencias.
- Incorporar herramientas de selección y reclutamiento.
- Facilitar el análisis de información y la toma de decisiones.
- Incorporar progresivamente herramientas de inteligencia artificial.
- Permitir la evolución del sistema mediante módulos independientes.

## Funcionalidades

El sistema se desarrolla bajo una arquitectura modular. Entre sus principales componentes se encuentran:

| Módulo | Funcionalidad |
|---|---|
| Accesos y usuarios | Administración de usuarios y permisos |
| Legajos | Gestión de información de empleados |
| Ausentismo | Administración y seguimiento de novedades |
| Permisos y licencias | Registro y gestión de certificados de ausencias |
| Reclutamiento | Gestión de candidatos y procesos de selección |
| Recibos de sueldo | Administración de documentación salarial |
| Inteligencia artificial | Integración de herramientas de IA para procesos de RR. HH. |

Los módulos se encuentran en diferentes etapas de desarrollo y evolución.

## Tecnologías utilizadas

- **Python:** lenguaje principal de desarrollo.
- **Django:** framework web.
- **SQLite:** base de datos predeterminada para instalaciones locales.
- **PostgreSQL:** alternativa prevista para instalaciones empresariales.
- **HTML, CSS y JavaScript:** interfaz de usuario.
- **Bootstrap:** herramientas de diseño responsive.
- **WhiteNoise:** gestión de archivos estáticos.
- **Ollama:** integración opcional con modelos de inteligencia artificial.

## Arquitectura y despliegue

HRM Open está diseñado para evolucionar hacia diferentes modalidades de implementación:

- Instalación local en Windows.
- Instalación en servidores.
- Despliegue mediante Docker.
- Acceso desde diferentes dispositivos.
- Arquitectura modular para facilitar la incorporación de funcionalidades.

La instalación local utiliza SQLite por defecto. Las instalaciones empresariales podrán utilizar PostgreSQL y una infraestructura de servidor apropiada.

## Instalación

Para instalar HRM Open en una computadora con Windows, consultar:

**[Guía de instalación paso a paso](README_INSTALACION.md)**

La guía explica los requisitos previos, la instalación de Python, la descarga del proyecto y la puesta en marcha del sistema.

## Modelo de desarrollo

HRM Open busca desarrollar un modelo de software modular que permita:

- Disponer de funcionalidades básicas de acceso libre.
- Incorporar módulos adicionales.
- Adaptar el sistema a diferentes tamaños y necesidades organizacionales.
- Facilitar implementaciones personalizadas.
- Evolucionar progresivamente hacia una solución integral de HRM.

## Estado del proyecto

HRM Open se encuentra en desarrollo activo.

Las funcionalidades, los módulos y la arquitectura se amplían progresivamente.

Las contribuciones, sugerencias y reportes de errores son bienvenidos.

## Repositorio

Código fuente:

https://github.com/hmenta/HRM_open

## Licencia

Consultar el archivo `LICENSE` incluido en este repositorio para conocer las condiciones de uso, modificación y distribución del software.

---

**HRM Open – Gestión de Recursos Humanos, tecnología y datos.**
