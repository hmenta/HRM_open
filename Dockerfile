# Módulo de Recursos Humanos del Portal de Servicio (Django + gunicorn)
# Imagen de una sola etapa: se instalan las dependencias, se copia el código, se juntan los estáticos y se
# arranca con entrypoint.sh (que espera a PostgreSQL si hace falta, migra y levanta gunicorn).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

WORKDIR /app

# Primero solo requirements.txt: así Docker reutiliza la capa de pip mientras no cambien las dependencias.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# Por si el proyecto se copió desde Windows: un script de shell con fin de línea CRLF no corre en el contenedor.
RUN sed -i 's/\r$//' entrypoint.sh

# Los archivos estáticos (CSS, fuentes, logo) se juntan al construir la imagen.
# La clave de este paso es solo para que Django arranque; no se usa en producción.
RUN SECRET_KEY=solo-para-construir-la-imagen python manage.py collectstatic --noinput

# El servicio corre sin permisos de administrador; la base y los archivos subidos viven en el volumen /data.
RUN useradd --system --uid 10001 --create-home --home-dir /home/app app && mkdir -p /data && chown app:app /data
USER app

# El puerto 8000 no se publica hacia afuera: docker-compose.yml lo expone solo en el propio servidor.
EXPOSE 8000
# Chequeo de salud: pide la pantalla de ingreso y espera un 200. Las migraciones corren antes de levantar
# gunicorn, por eso el start-period es generoso.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/accounts/login/', timeout=4).status == 200 else 1)"

CMD ["sh", "entrypoint.sh"]
