# Бэкапы базы и восстановление

Вся ценность бота — резюме, профили, подписки и платежи — в одном файле SQLite
`/var/lib/job-spy-bot/jobspy.sqlite3`.

## Как делаются копии

- Раз в сутки в `BACKUP_HOUR_UTC`:00 (по умолчанию 03:00 UTC) и сразу при запуске, если
  свежей копии нет.
- Снимок через SQLite backup API включает зафиксированные изменения WAL.
  Файловая база копируется в рабочем потоке. Перед сжатием выполняется `PRAGMA quick_check`.
- Файл `jobspy-ГГГГ-ММ-ДД_ЧЧММСС.sqlite3.gz` в `/var/lib/job-spy-bot/backups`, хранятся
  `BACKUP_KEEP` последних (по умолчанию 7).
- При `BACKUP_TO_TELEGRAM=1` копия до 49 МБ передаётся каждому администратору потоком.
  В архиве есть персональные данные. Gzip сжимает данные без шифрования.
- На Linux для новых архивов и временных файлов используются права `0600`, для нового
  каталога копий — `0700`. У существующих файлов права сохраняются. В штатном unit
  задано `UMask=0077`. Два запуска в одну секунду получают отдельные имена.
- Сделать копию вручную: `POST /api/backup` (через туннель к админке).
- Сбой бэкапа — ошибка в логе, она приходит админу в Telegram.

## Восстановление

Все команды выполняются на сервере от root. Сначала проверьте нужную копию в отдельном
каталоге. Замените имя архива на фактическое. Для сверки требуются утилиты gzip и sqlite3.

```bash
set -euo pipefail
umask 077
cd /var/lib/job-spy-bot
checked=$(mktemp -d .restore-XXXXXXXX)
gunzip -c backups/jobspy-2026-11-20_030000.sqlite3.gz > "$checked/jobspy.sqlite3"
test "$(sqlite3 "$checked/jobspy.sqlite3" 'PRAGMA integrity_check;')" = ok
sqlite3 "$checked/jobspy.sqlite3" 'SELECT COUNT(*) FROM users;'
```

Сверьте число пользователей. Восстановление вернёт базу к дате архива, включая подписки
и платежи. Продолжайте в той же сессии, только если это действительно требуется.

1. Остановить бота:
   ```bash
   systemctl stop job-spy-bot
   ```
2. Сохраните текущую базу вместе с файлами WAL и SHM для отката.
   ```bash
   previous=$(mktemp -d .previous-XXXXXXXX)
   for file in jobspy.sqlite3 jobspy.sqlite3-wal jobspy.sqlite3-shm; do
       if test -f "$file"; then mv -- "$file" "$previous/"; fi
   done
   ```
3. Установите проверенный файл с доступом только для владельца.
   ```bash
   install -o jobspy -g jobspy -m 600 "$checked/jobspy.sqlite3" jobspy.sqlite3
   ```
   Проверить: `sqlite3 jobspy.sqlite3 "PRAGMA integrity_check; SELECT COUNT(*) FROM users;"`
   (должно быть `ok` и число пользователей).
4. Запустить:
   ```bash
   systemctl start job-spy-bot
   ```

Файл из Telegram скопировать на сервер — **в PowerShell на компьютере**:
```powershell
scp .\jobspy-2026-11-20_030000.sqlite3.gz root@ВАШ_СЕРВЕР:/var/lib/job-spy-bot/backups/
```
