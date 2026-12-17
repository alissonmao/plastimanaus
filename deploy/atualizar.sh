#!/usr/bin/env bash
# Atualiza o código a partir do GitHub e reinicia. Rodar como root em /opt/plastimanaus.
set -euo pipefail
cd /opt/plastimanaus
git config --global --get-all safe.directory | grep -qx /opt/plastimanaus || git config --global --add safe.directory /opt/plastimanaus
git pull --ff-only
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
# Chave que criptografa as senhas da Secretaria: gerada uma única vez, fica só no .env
grep -q '^SECRETARIA_CHAVE=.\+' .env || echo "SECRETARIA_CHAVE=$(.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')" >> .env
# Senha interna entre o ERP e o serviço do WhatsApp dos vendedores: gerada uma única vez
grep -q '^WA_TOKEN=.\{20,\}' .env || echo "WA_TOKEN=$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput -v0
chown -R plastimanaus:www-data /opt/plastimanaus
cp deploy/omie-sync.service deploy/omie-sync.timer deploy/secretaria-rotinas.service deploy/secretaria-rotinas.timer deploy/omie-auditoria.service deploy/omie-auditoria.timer deploy/plastimanaus-autopublicar.service deploy/plastimanaus-autopublicar.timer deploy/plastimanaus-whats.service deploy/whats-avisos.service deploy/whats-avisos.timer deploy/plastimanaus-backup.service deploy/plastimanaus-backup.timer /etc/systemd/system/
systemctl daemon-reload
# Compressão e HTTP/2 no nginx (testado antes de aplicar; se o nginx recusar, nada muda)
bash deploy/nginx-desempenho.sh || true
# Rotinas da Secretaria (lembretes, agenda, triagem, briefing): sempre ligadas; sem WhatsApp os avisos só ficam registrados
systemctl enable --now secretaria-rotinas.timer >/dev/null 2>&1 || true
# Auditoria Omie: lê só Entradas e Saídas de hora em hora (7h–19h)
systemctl enable --now omie-auditoria.timer >/dev/null 2>&1 || true
# Sincronização completa (inclui o Faturamento) às 6h, 12h30 e 18h30
systemctl enable --now omie-sync.timer >/dev/null 2>&1 || true
# Publicação automática: o servidor confere o GitHub a cada 5 minutos e publica sozinho o que for enviado para main
systemctl enable --now plastimanaus-autopublicar.timer >/dev/null 2>&1 || true
# Cópia de segurança diária às 2h (banco, anexos e .env em /var/backups/plastimanaus; veja deploy/backup.sh)
systemctl enable --now plastimanaus-backup.timer >/dev/null 2>&1 || true
# Avisos do sistema pela Z-API (resumo do dia e críticos; só manda se ligado em WhatsApp → Configuração)
systemctl enable --now whats-avisos.timer >/dev/null 2>&1 || true
# WhatsApp dos vendedores (QR code): precisa do Node 20 ou mais novo
if command -v node >/dev/null 2>&1 && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 20 ]; then
  if [ ! -d whats/node_modules ] || [ whats/package.json -nt whats/node_modules ]; then
    (cd whats && npm install --omit=dev --no-audit --no-fund -q && touch node_modules) || true
    chown -R plastimanaus:www-data whats
  fi
  systemctl enable plastimanaus-whats >/dev/null 2>&1 || true
  systemctl restart plastimanaus-whats 2>/dev/null || true
else
  echo "AVISO: WhatsApp dos vendedores precisa do Node 20+ (veja deploy/instalar.sh)."
fi
# Angel instalado? Reinstala a habilidade e a configuração a cada publicação
if id plastimanaus >/dev/null 2>&1 && sudo -u plastimanaus bash -lc 'command -v openclaw' >/dev/null 2>&1; then
  install -m 755 deploy/angel/angel-erp /usr/local/bin/angel-erp
  sudo -u plastimanaus HOME=/home/plastimanaus .venv/bin/python manage.py angel_config || true
  sudo -u plastimanaus XDG_RUNTIME_DIR=/run/user/$(id -u plastimanaus) systemctl --user restart openclaw-gateway >/dev/null 2>&1 || true
fi
# Sincronização diária só quando OMIE_SYNC_AUTO=1 no .env
if grep -q '^OMIE_SYNC_AUTO=1' .env; then systemctl enable --now omie-sync.timer >/dev/null 2>&1 || true
else systemctl disable --now omie-sync.timer >/dev/null 2>&1 || true; fi
systemctl restart plastimanaus 2>/dev/null || true
