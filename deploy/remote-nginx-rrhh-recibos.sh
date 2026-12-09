#!/bin/bash
# Permite subir el ZIP con todos los recibos del mes (hoy ~19 MB; la aplicación admite hasta 40 MB) en «Cargar recibos».
# Agrega UN bloque «location» solo para la dirección que recibe la subida (/rrhh/recibos/cargar/subir/): el resto de /rrhh/
# (incluido el portal público de postulantes) sigue con el límite de 12 MB. No toca el vhost de la IA (crononia).
# Hace copia del vhost, prueba la configuración (nginx -t) y solo recarga (graciosa) si la prueba sale bien; si no, restaura.
set -uo pipefail
CONF=/etc/nginx/sites-available/portal
[ -f "$CONF" ] || { echo "No existe $CONF"; exit 1; }
grep -q 'location /rrhh/' "$CONF" || { echo "El vhost no tiene el bloque /rrhh/: correr antes remote-nginx-rrhh.sh"; exit 1; }

if grep -q 'location /rrhh/recibos/cargar/subir/' "$CONF"; then
  echo "El vhost ya tiene el bloque de carga de recibos: no se cambia nada."
  exit 0
fi
[ "$(tail -n 1 "$CONF" | tr -d '[:space:]')" = "}" ] || { echo "El vhost no termina en '}' como se esperaba; no se toca."; exit 1; }

COPIA="$CONF.bak-$(date +%Y%m%d-%H%M%S)"
sudo cp -a "$CONF" "$COPIA" && echo "copia del vhost: $COPIA"
cat > /tmp/rrhh-recibos.conf <<'EOF'

    # RRHH · Cargar recibos: única dirección que admite subidas grandes (PDF de todos los recibos o ZIP).
    # La aplicación limita cada PDF a RECIBOS_MAX_MB (10) y el ZIP a RECIBOS_ZIP_MAX_MB (40); 48m deja margen al formulario.
    location /rrhh/recibos/cargar/subir/ {
        proxy_pass http://127.0.0.1:8001/recibos/cargar/subir/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        client_max_body_size 48m;
        client_body_timeout 120s;
        proxy_read_timeout 120s;
    }
EOF
sudo sh -c "head -n -1 '$CONF' > '$CONF.new' && cat /tmp/rrhh-recibos.conf >> '$CONF.new' && echo '}' >> '$CONF.new' && cp '$CONF.new' '$CONF' && rm -f '$CONF.new'"
rm -f /tmp/rrhh-recibos.conf

if sudo nginx -t 2>&1; then
  sudo systemctl reload nginx && echo "nginx recargado (recarga graciosa)"
else
  echo "nginx -t FALLÓ: se restaura el vhost anterior y no se recarga"
  sudo cp -a "$COPIA" "$CONF"
  exit 1
fi

echo "=== verificación local por nombre ==="
for h in portal.cronon.local crononia.cronon.local; do
  echo -n "Host $h -> "; curl -s -o /dev/null -w '%{http_code}\n' -H "Host: $h" http://127.0.0.1/
done
echo -n "portal.cronon.local/rrhh/accounts/login/ -> "
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: portal.cronon.local' http://127.0.0.1/rrhh/accounts/login/
echo -n "portal.cronon.local/rrhh/recibos/cargar/subir/ (GET sin sesión, se espera 302 al login) -> "
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: portal.cronon.local' http://127.0.0.1/rrhh/recibos/cargar/subir/
