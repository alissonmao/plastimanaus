#!/usr/bin/env bash
# Compressão (gzip) para estilos, scripts e dados num arquivo à parte em /etc/nginx/conf.d, e HTTP/2 no bloco HTTPS do ERP.
# Cada ajuste é testado com "nginx -t": o que o nginx recusar (por já existir na configuração principal) fica de fora.
# Se nada passar, o arquivo é removido e o nginx segue como estava.
set -uo pipefail
ARQ=/etc/nginx/conf.d/plastimanaus-desempenho.conf
command -v nginx >/dev/null || exit 0
DIRETIVAS=(
  "gzip on;"
  "gzip_vary on;"
  "gzip_proxied any;"
  "gzip_comp_level 5;"
  "gzip_min_length 1024;"
  "gzip_types text/css application/javascript text/javascript application/json image/svg+xml text/plain text/xml application/xml;"
)
echo "# Gerado por deploy/nginx-desempenho.sh (ERP Plasti Manaus): compressão e HTTP/2" > "$ARQ"
aceitas=0
for d in "${DIRETIVAS[@]}"; do
  echo "$d" >> "$ARQ"
  if nginx -t >/dev/null 2>&1; then
    aceitas=$((aceitas + 1))
  else
    sed -i '$d' "$ARQ"   # o nginx recusou: tira essa linha
  fi
done
if [ "$aceitas" -eq 0 ] || ! nginx -t >/dev/null 2>&1; then
  rm -f "$ARQ"
  aceitas=0
fi

# HTTP/2 só no bloco HTTPS do ERP (na porta 80 ele atrapalharia o redirecionamento para https)
h2=0
SITE=$(grep -lsE "server_name[^;]*erp\.alissonia\.cloud" /etc/nginx/sites-enabled/* 2>/dev/null | head -1)
if [ -n "$SITE" ]; then
  SITE=$(readlink -f "$SITE")
  if grep -qE "^\s*http2\s+on;|listen[^;]*443[^;]*http2" "$SITE"; then
    h2=1   # já estava ligado
  elif grep -qE "listen[^;]*443[^;]*ssl" "$SITE"; then
    BKP="/root/nginx-$(basename "$SITE").antes-http2"; cp "$SITE" "$BKP"
    sed -i -E '0,/listen[^;]*443[^;]*ssl.*$/s//&\n    http2 on;/' "$SITE"
    if nginx -t >/dev/null 2>&1; then
      h2=1
    else
      cp "$BKP" "$SITE"   # o nginx recusou: volta como estava
    fi
  fi
fi

if [ "$aceitas" -gt 0 ] || [ "$h2" -eq 1 ]; then
  nginx -t >/dev/null 2>&1 && systemctl reload nginx
fi
echo "nginx: compressão com $aceitas ajuste(s); HTTP/2 $([ $h2 -eq 1 ] && echo ligado || echo 'não aplicado')"
