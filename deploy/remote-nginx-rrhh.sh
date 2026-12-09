#!/bin/bash
# Publica el módulo de RRHH en http://portal.cronon.local/rrhh/ agregando UN bloque «location» al vhost del portal.
# No toca el vhost de la IA (crononia). Hace copia del archivo, prueba la configuración (nginx -t) y solo recarga
# (recarga graciosa, sin cortar conexiones) si la prueba sale bien; si no, deja todo como estaba.
set -uo pipefail
CONF=/etc/nginx/sites-available/portal
[ -f "$CONF" ] || { echo "No existe $CONF"; exit 1; }

if grep -q 'location /rrhh/' "$CONF"; then
  echo "El vhost ya tiene el bloque /rrhh/: no se cambia nada."
else
  [ "$(tail -n 1 "$CONF" | tr -d '[:space:]')" = "}" ] || { echo "El vhost no termina en '}' como se esperaba; no se toca."; exit 1; }
  COPIA="$CONF.bak-$(date +%Y%m%d-%H%M%S)"
  sudo cp -a "$CONF" "$COPIA" && echo "copia del vhost: $COPIA"
  cat > /tmp/rrhh-location.conf <<'EOF'

    # Módulo de Recursos Humanos (contenedor portal-rrhh en 127.0.0.1:8001). nginx quita el prefijo /rrhh/ antes de
    # pasarlo a Django, que arma los enlaces con ese prefijo (URL_PREFIX=rrhh).
    location = /rrhh { return 301 /rrhh/; }
    location /rrhh/ {
        proxy_pass http://127.0.0.1:8001/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        client_max_body_size 12m;
        proxy_read_timeout 120s;
    }
EOF
  sudo sh -c "head -n -1 '$CONF' > '$CONF.new' && cat /tmp/rrhh-location.conf >> '$CONF.new' && echo '}' >> '$CONF.new' && cp '$CONF.new' '$CONF' && rm -f '$CONF.new'"
  rm -f /tmp/rrhh-location.conf
fi

if sudo nginx -t 2>&1; then
  sudo systemctl reload nginx && echo "nginx recargado (recarga graciosa)"
else
  echo "nginx -t FALLÓ: se restaura el vhost anterior y no se recarga"
  [ -n "${COPIA:-}" ] && sudo cp -a "$COPIA" "$CONF"
  exit 1
fi

echo "=== verificación local por nombre ==="
for h in portal.cronon.local crononia.cronon.local; do
  t=$(curl -s -H "Host: $h" http://127.0.0.1/ | grep -o '<title>[^<]*</title>' | head -1)
  echo "Host $h -> $t"
done
echo -n "portal.cronon.local/rrhh/accounts/login/ -> "
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: portal.cronon.local' http://127.0.0.1/rrhh/accounts/login/
