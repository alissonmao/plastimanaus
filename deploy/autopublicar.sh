#!/usr/bin/env bash
# Publicação automática: a cada poucos minutos confere o GitHub; se houver versão nova em main, roda o atualizar.sh.
set -euo pipefail
# O systemd não define HOME para serviços do root, e o git precisa dele
export HOME="${HOME:-/root}"
cd /opt/plastimanaus
exec 9>/run/plastimanaus-autopublicar.lock
flock -n 9 || exit 0
git config --global --get-all safe.directory | grep -qx /opt/plastimanaus || git config --global --add safe.directory /opt/plastimanaus
git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && exit 0
# Não reinicia o sistema no meio de uma sincronização com o Omie: tenta de novo daqui a 5 minutos
if runuser -u plastimanaus -- .venv/bin/python manage.py shell -c "from erp import omie; print('SINC-RODANDO' if omie.em_andamento() else '')" 2>/dev/null | grep -q SINC-RODANDO; then
  echo "Sincronização com o Omie em andamento; publicação adiada"; exit 0
fi
echo "Nova versão no GitHub: $(git log -1 --format='%h %s' origin/main) — publicando"
bash deploy/atualizar.sh
echo "Publicado: $(git log -1 --format='%h %s')"
