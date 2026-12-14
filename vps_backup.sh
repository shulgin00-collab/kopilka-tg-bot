#!/usr/bin/env bash
# Ежедневный бэкап Копилки: консистентная копия SQLite (online backup API) + все файлы storage/
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKUP_DIR="${BACKUP_DIR:-/opt/kopilka-backups}"
KEEP="${KEEP:-14}"
STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP_DIR"
cd "$APP_DIR"

# 1. Горячая копия базы без остановки бота
docker exec kopilka-bot python -c "
import sqlite3
from config import load_config
p = load_config().db_path
src = sqlite3.connect(str(p)); dst = sqlite3.connect(str(p.parent / 'collector.backup.db'))
src.backup(dst); dst.close(); src.close()
print('db snapshot ok:', p)
"

# 2. Архив (без временных файлов и живой базы с WAL)
tar -czf "$BACKUP_DIR/kopilka-$STAMP.tgz" \
    --exclude='storage/.tmp' \
    --exclude='storage/collector.db' --exclude='storage/collector.db-wal' --exclude='storage/collector.db-shm' \
    storage .env
rm -f storage/collector.backup.db

# 3. Ротация
ls -1t "$BACKUP_DIR"/kopilka-*.tgz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f
echo "[$(date '+%F %T')] backup ok: $BACKUP_DIR/kopilka-$STAMP.tgz ($(du -h "$BACKUP_DIR/kopilka-$STAMP.tgz" | cut -f1))"
