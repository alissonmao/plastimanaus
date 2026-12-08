#!/usr/bin/env bash
# Publicação automática: a cada poucos minutos confere o GitHub; se houver versão nova em main, roda o atualizar.sh.
set -euo pipefail
cd /opt/plastimanaus
exec 9>/run/plastimanaus-autopublicar.lock
flock -n 9 || exit 0
git config --global --get-all safe.directory | grep -qx /opt/plastimanaus || git config --global --add safe.directory /opt/plastimanaus
git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && exit 0
echo "Nova versão no GitHub: $(git log -1 --format='%h %s' origin/main) — publicando"
bash deploy/atualizar.sh
echo "Publicado: $(git log -1 --format='%h %s')"
