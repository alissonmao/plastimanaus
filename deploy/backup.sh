#!/usr/bin/env bash
# Cópia de segurança diária do ERP Plasti Manaus (roda como root pelo plastimanaus-backup.timer, às 2h).
#
# Guarda em /var/backups/plastimanaus/AAAA-MM-DD/ (só o root lê):
#   banco.dump    banco PostgreSQL inteiro (pg_dump -Fc)
#   arquivos.tgz  boletos e comprovantes anexados (pasta arquivos/)
#   env           o .env (tem a SECRETARIA_CHAVE: sem ela as senhas guardadas na Secretaria não abrem)
# Mantém os últimos BACKUP_DIAS dias (padrão 14).
#
# Cópia fora do servidor (recomendado): instale o rclone, configure um destino (Google Drive, S3...) com
# "rclone config" e coloque no .env, por exemplo:  BACKUP_RCLONE_DESTINO=gdrive-cripto:plastimanaus
# Use um destino criptografado do rclone ("crypt"), porque a cópia leva o banco e o .env.
#
# Restaurar (exemplo):
#   systemctl stop plastimanaus
#   sudo -u postgres pg_restore --clean --if-exists -d plastimanaus /var/backups/plastimanaus/AAAA-MM-DD/banco.dump
#   tar -xzf /var/backups/plastimanaus/AAAA-MM-DD/arquivos.tgz -C /opt/plastimanaus
#   systemctl start plastimanaus
set -euo pipefail
APP=${BACKUP_APP:-/opt/plastimanaus}
PASTA=${BACKUP_PASTA:-/var/backups/plastimanaus}
DIAS=${BACKUP_DIAS:-14}
DIA=$(TZ=America/Manaus date +%F)
DESTINO="$PASTA/$DIA"

lerenv() { grep -E "^$1=" "$APP/.env" 2>/dev/null | tail -1 | cut -d= -f2- || true; }
DATABASE_URL=$(lerenv DATABASE_URL)
RCLONE_DESTINO=$(lerenv BACKUP_RCLONE_DESTINO)
DIAS_ENV=$(lerenv BACKUP_DIAS); DIAS=${DIAS_ENV:-$DIAS}

umask 077
mkdir -p "$DESTINO.tmp"
chmod 700 "$PASTA"

if [ -n "$DATABASE_URL" ]; then
  pg_dump --format=custom --no-owner --file="$DESTINO.tmp/banco.dump" "$DATABASE_URL"
else
  echo "ERRO: DATABASE_URL não está no $APP/.env" >&2
  exit 1
fi
ARQ_DIR=$(lerenv ARQUIVOS_DIR); ARQ_DIR=${ARQ_DIR:-$APP/arquivos}
if [ -d "$ARQ_DIR" ]; then
  tar -czf "$DESTINO.tmp/arquivos.tgz" -C "$(dirname "$ARQ_DIR")" "$(basename "$ARQ_DIR")"
fi
cp "$APP/.env" "$DESTINO.tmp/env"
( cd "$DESTINO.tmp" && sha256sum ./* > conferencia.sha256 )

rm -rf "$DESTINO"
mv "$DESTINO.tmp" "$DESTINO"
echo "Cópia feita: $DESTINO ($(du -sh "$DESTINO" | cut -f1))"

# Apaga as cópias mais antigas que BACKUP_DIAS dias
find "$PASTA" -mindepth 1 -maxdepth 1 -type d -name '20??-??-??' -mtime +"$DIAS" -exec rm -rf {} +

if [ -n "$RCLONE_DESTINO" ]; then
  if command -v rclone >/dev/null 2>&1; then
    rclone copy "$DESTINO" "$RCLONE_DESTINO/$DIA" --quiet
    rclone delete "$RCLONE_DESTINO" --min-age "${DIAS}d" --quiet || true
    echo "Cópia enviada para $RCLONE_DESTINO/$DIA"
  else
    echo "AVISO: BACKUP_RCLONE_DESTINO está no .env, mas o rclone não está instalado." >&2
    exit 2
  fi
else
  echo "AVISO: sem cópia fora do servidor (defina BACKUP_RCLONE_DESTINO no .env)." >&2
fi
