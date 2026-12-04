# HRM Open - Instalación en Linux

## 1. Objetivo

Este documento explica cómo instalar HRM Open en un servidor Ubuntu utilizando Docker Compose, PostgreSQL, Gunicorn y Caddy.

La instalación está diseñada para dos escenarios:

- **Red interna o corporativa:** acceso mediante DNS interno y certificados TLS generados por Caddy.
- **VPS o servidor público:** acceso mediante dominio público y certificados HTTPS automáticos de Caddy.

La instalación conserva los datos en volúmenes Docker persistentes.

> Estado del paquete: preparado para revisión técnica. La instalación integral en Ubuntu Server todavía está pendiente de validación.

## 2. Arquitectura

Los servicios se ejecutan mediante contenedores Docker:

| Componente | Función |
|---|---|
| Django + Gunicorn | Aplicación HRM Open |
| PostgreSQL 16 | Base de datos |
| Caddy | Proxy inverso y HTTPS |
| Volúmenes Docker | Persistencia de base de datos, archivos y certificados |

Caddy recibe las conexiones HTTPS y las deriva internamente a Django. PostgreSQL no se publica directamente en la red.

Los archivos multimedia se conservan en un volumen Docker y se administran a través de Django.

## 3. Requisitos previos

### Hardware orientativo

Los recursos necesarios dependen de la cantidad de usuarios, documentos y procesos concurrentes.

Como punto de partida para una instalación pequeña:

- CPU: 2 núcleos.
- RAM: 4 GB como referencia inicial.
- Disco: espacio suficiente para sistema, base de datos, documentos y respaldos.
- Conectividad de red estable.

Estos valores son orientativos y deben ajustarse según la carga real.

### Software

- Ubuntu Server LTS de 64 bits.
- Docker Engine.
- Docker Compose Plugin versión 2.24.0 o superior.
- OpenSSL.
- Git, si se obtiene el proyecto desde un repositorio.

El usuario que ejecute el instalador debe poder utilizar Docker. Si no pertenece al grupo `docker`, deberá ejecutar los comandos con los permisos adecuados. El acceso al grupo `docker` equivale prácticamente a privilegios de administrador.

### Comprobar Docker

```bash
docker --version
docker compose version
docker info
```

Si falta Docker, instalarlo siguiendo la documentación oficial de Docker para Ubuntu:

https://docs.docker.com/engine/install/ubuntu/

No se recomienda mezclar instalaciones de Docker provenientes de distintos métodos o repositorios.

## 4. Obtener el proyecto

Obtener la versión o rama autorizada de HRM Open desde el repositorio oficial.

Ejemplo:

```bash
git clone --branch feature/docker-postgresql --single-branch https://github.com/hmenta/HRM_open.git
cd HRM_open
```

Si se utiliza un paquete de instalación descargado, descomprimirlo y acceder al directorio raíz del proyecto.

Verificar que existan, como mínimo:

```text
Dockerfile
docker-compose.yml
docker-compose.linux.yml
.env.example
installer/linux/instalar.sh
installer/linux/actualizar.sh
installer/linux/respaldar.sh
installer/linux/desinstalar.sh
deploy/caddy/Caddyfile.internal
deploy/caddy/Caddyfile.vps
```

## 5. Configurar DNS y red

Antes de instalar, definir el nombre DNS que utilizarán los usuarios.

Ejemplos:

- Red interna: `hrm.empresa.local`
- Dominio público: `rrhh.empresa.com`

### Red interna

Solicitar al administrador de red que cree un registro DNS que apunte el nombre elegido a la IP del servidor.

La IP puede ser fija o asignada mediante una reserva DHCP. Si cambia la IP, deberá actualizarse el registro DNS.

Comprobar la resolución:

```bash
getent hosts hrm.empresa.local
```

Los equipos clientes también deben poder resolver ese nombre.

### VPS o servidor público

El dominio debe resolver públicamente hacia la IP del VPS.

Comprobar:

```bash
getent hosts rrhh.empresa.com
```

Los puertos TCP 80 y 443 deben estar habilitados en el firewall del servidor y en el proveedor de infraestructura. Caddy necesita acceso a ellos para obtener y renovar certificados públicos.

No publicar PostgreSQL ni el puerto interno 8000 de Django.

## 6. Ejecutar el instalador

Desde el directorio raíz del proyecto:

```bash
chmod +x installer/linux/*.sh
./installer/linux/instalar.sh
```

El instalador:

1. Comprueba que el sistema sea Ubuntu.
2. Verifica Docker, Docker Compose y OpenSSL.
3. Solicita el nombre DNS.
4. Solicita la modalidad de instalación.
5. Genera una contraseña segura para PostgreSQL.
6. Genera una clave secreta de Django.
7. Crea el archivo `.env` con permisos restringidos.
8. Valida la configuración de Docker Compose y Caddy.
9. Construye las imágenes y levanta los servicios.

El archivo `.env` no debe compartirse ni publicarse en Git.

**Importante:** si ya existe un archivo `.env`, el instalador se detiene para evitar sobrescribir la configuración de una instalación anterior.

## 7. Configuración HTTPS en red interna

En modalidad interna, Caddy utiliza su propia autoridad certificadora local.

Los equipos clientes deben confiar en el certificado raíz de esa autoridad para evitar advertencias de seguridad del navegador.

Una vez iniciado Caddy, obtener el certificado raíz en el servidor:

```bash
docker cp hrm_caddy:/data/caddy/pki/authorities/local/root.crt ./hrm-open-root.crt
```

Distribuir el certificado raíz por un canal seguro y verificar su huella digital por un medio independiente antes de instalarlo en los clientes.

En Ubuntu cliente, instalarlo en el almacén de certificados del sistema:

```bash
sudo cp hrm-open-root.crt /usr/local/share/ca-certificates/hrm-open-root.crt
sudo update-ca-certificates
```

En Windows, importar el certificado en el almacén **Entidades de certificación raíz de confianza** del equipo o usuario, según la política de la organización.

Algunos navegadores mantienen almacenes de certificados propios. Verificar también su configuración.

No distribuir la clave privada de la autoridad certificadora.

Si la organización dispone de una autoridad certificadora propia, se puede evaluar su utilización en lugar de la CA interna de Caddy.

## 8. Configuración HTTPS en VPS

En modalidad pública:

- El dominio debe apuntar al VPS.
- Los puertos 80 y 443 deben ser accesibles desde Internet.
- Caddy obtiene y renueva automáticamente los certificados públicos.
- La conectividad saliente del servidor debe permitir la validación y renovación de certificados.

No es necesario distribuir certificados raíz a los usuarios cuando se utiliza una autoridad certificadora pública reconocida por los navegadores.

## 9. Verificar la instalación

Consultar los contenedores:

```bash
docker compose \
  --env-file .env \
  -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  ps
```

Consultar los registros:

```bash
docker compose \
  --env-file .env \
  -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  logs -f
```

Acceder desde un navegador:

```text
https://NOMBRE_DNS_CONFIGURADO
```

La primera cuenta administrativa debe crearse mediante el procedimiento de gestión de usuarios de Django definido para la versión instalada.

Si se necesita crear un superusuario desde el servidor:

```bash
docker compose \
  --env-file .env \
  -p hrm_open \
  -f docker-compose.yml \
  -f docker-compose.linux.yml \
  exec web python manage.py createsuperuser
```

## 10. Inteligencia artificial y Ollama

Ollama es opcional.

HRM Open puede funcionar sin un servicio Ollama disponible. En ese caso, la extracción inteligente de datos de CV no podrá completarse, pero el código conserva el texto extraído del documento para la búsqueda textual.

Si se desea utilizar Ollama, deberá instalarse y configurarse por separado.

La URL configurada en `.env` debe ser accesible desde el contenedor web. Si Ollama está en otro servidor, utilizar su nombre DNS o dirección accesible desde la red Docker.

No se instala Ollama automáticamente.

## 11. Persistencia de datos

HRM Open utiliza volúmenes Docker para conservar:

- Base de datos PostgreSQL.
- Archivos multimedia.
- Archivos estáticos.
- Datos y certificados de Caddy.

No utilizar:

```bash
docker compose down -v
```

Ese comando puede eliminar volúmenes y provocar pérdida de información.

Los respaldos deben realizarse regularmente y conservarse fuera del servidor.

## 12. Seguridad operativa

- Mantener `.env` privado y con permisos restringidos.
- No publicar contraseñas, claves ni certificados privados.
- Mantener actualizado Ubuntu y Docker.
- Restringir el acceso administrativo al servidor.
- No exponer PostgreSQL directamente a Internet.
- No compartir la CA privada de Caddy.
- Respaldar base de datos y archivos multimedia.
- Proteger los respaldos fuera del servidor.
- Definir una política de actualizaciones y recuperación.

## 13. Limitaciones y estado de validación

Esta documentación describe el diseño previsto del despliegue Linux.

Antes de utilizarlo en producción deben realizarse pruebas integrales en Ubuntu Server que incluyan:

- Instalación limpia.
- Acceso HTTPS desde clientes.
- Confianza de certificados en modalidad interna.
- Obtención y renovación de certificados en VPS.
- Creación y acceso de usuarios.
- Carga y descarga de documentos.
- Persistencia después de reiniciar.
- Respaldo y restauración de PostgreSQL y archivos multimedia.
- Actualización de versión.
- Desinstalación conservando los datos.

Hasta completar esas pruebas, el paquete debe considerarse una versión preparada para revisión técnica y no una instalación Linux certificada.
