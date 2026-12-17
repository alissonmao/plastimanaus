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
NOVO=$(git rev-parse origin/main)
# Testes antes de publicar: roda os testes da versão nova numa cópia à parte (banco de teste SQLite, sem tocar no banco real).
# Se algum falhar, não publica e não tenta de novo a mesma versão (só quando chegar outra).
FALHOU=/var/lib/plastimanaus-teste-falhou
[ -f "$FALHOU" ] && [ "$(cat "$FALHOU")" = "$NOVO" ] && exit 0
TESTE=$(mktemp -d /tmp/plastimanaus-teste.XXXXXX)
trap 'git worktree remove --force "$TESTE" >/dev/null 2>&1 || rm -rf "$TESTE"' EXIT
git worktree add -q --detach "$TESTE" "$NOVO"
.venv/bin/pip install -q -r "$TESTE/requirements.txt"
if ! (cd "$TESTE" && env -u DATABASE_URL DJANGO_DEBUG=1 DJANGO_SECRET_KEY=teste-publicacao \
      timeout 900 /opt/plastimanaus/.venv/bin/python manage.py test --noinput -v1 > "$TESTE.log" 2>&1); then
  echo "$NOVO" > "$FALHOU"
  echo "Testes FALHARAM na versão $(git log -1 --format='%h %s' "$NOVO"); publicação cancelada. Resumo:"
  grep -E "^(FAIL|ERROR):|^Ran |^FAILED" "$TESTE.log" | head -20 || tail -20 "$TESTE.log"
  exit 1
fi
rm -f "$TESTE.log"
echo "Nova versão no GitHub: $(git log -1 --format='%h %s' origin/main) — testes ok, publicando"
bash deploy/atualizar.sh
echo "Publicado: $(git log -1 --format='%h %s')"
