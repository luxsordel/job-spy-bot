# Поиск и диагностика площадок

## Новые источники в 1.1.0

| Код в `ENABLED_SOURCES` | Содержимое | Кэш в процессе |
|---|---|---|
| `findgamejobs` | [FindGameJobs](https://findgamejobs.com/alerts), Animation, Art, Entry-level и Engineering | 6 ч |
| `workwithindies` | [Work With Indies](https://www.workwithindies.com/careers/rss.xml), вакансии независимых студий | 2 ч |
| `gamescareer` | [Games-Career](https://www.games-career.com/FeedsRss/), общая RSS-лента | 6 ч |
| `realworkfromanywhere` | [Real Work From Anywhere](https://www.realworkfromanywhere.com/rss-feeds), общая лента | 6 ч |
| `jobicy` | [Jobicy Jobs API](https://jobicy.com/jobs-rss-feed), общая выборка и дизайн | 1 ч |
| `greenhouse` | [Greenhouse Job Board API](https://developers.greenhouse.io/job-board.html), семь компаний | 1 ч |
| `lever` | [Lever Postings API](https://github.com/lever/postings-api), пять компаний | 1 ч |
| `ashby` | [Ashby Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api), семь компаний | 1 ч |

Одна лента загружается один раз для всех пользователей. Источник обновляется при первом
поиске после истечения кэша. Число запросов зависит от количества лент и работодателей.
Если сервер прислал ETag или Last-Modified, при обновлении бот отправит соответствующий
условный заголовок. После HTTP 304 используется предыдущая успешно разобранная версия.
Кэш находится в оперативной памяти и сбрасывается при перезапуске.

Бот сохраняет название источника и ссылку на объявление. У Jobicy ссылка ведёт
на страницу Jobicy, а вакансии с прошедшей датой окончания исключаются при загрузке.
У Greenhouse полное описание запрашивается после предварительного отбора.
Для дат берутся `first_published`, `createdAt` у Lever и `publishedAt` у Ashby.
У Ashby рассматриваются только записи с `isListed=true`. Если дата не указана,
ручная подборка за 45 дней объявление не показывает.

### Список работодателей

- Greenhouse — Tripledot Studios, Dynamite Games, Riot Games, Betsson Group,
  Atomic Cartoons, Sony Pictures Animation и Socialpoint.
- Lever — Easybrain, Jam City, Spyke Games, Grand Games и IDT.
- Ashby — Playson, Voodoo, ArenaNet, Pave Bank, Sensor Tower, ElevenLabs и Bigger Games.

Это выборка работодателей. При добавлении новой компании проверьте её публичную доску,
затем добавьте идентификатор и название в `sources/studios.py`. Пустые доски допустимы.
Ошибка одной компании показывается отдельно, результаты остальных сохраняются.

## Управление

При пустом `ENABLED_SOURCES` используются доступные площадки, включая новые. Если на
сервере задан явный список, новые идентификаторы нужно добавить в него. Пользователь
с персональным списком управляет выбором в «Фильтры → Площадки». Явный выбор
недоступных площадок не включает остальные автоматически.

Hirify исключён из сбора согласно [условиям сервиса](https://hirify.me/terms-of-service).
Публичные каналы доступны по ссылкам в «Площадки → Открыть вручную».
`TG_CHANNELS` задаёт имена через запятую, пустая строка выбирает встроенный каталог,
`-` скрывает ссылки на каналы. Содержимое каналов и DOU бот не загружает.
См. [правила Telegram](https://telegram.org/tos/content-licensing) и
[пункт 2.5 условий DOU](https://dou.ua/legal/).

На 17 декабря 2026 года jobs.ge возвращал HTTP 410. Адаптер сохранён для явной
проверки через `ENABLED_SOURCES=jobs_ge` после восстановления сервиса.

## Проверка без Telegram и ИИ

В чистом окружении PowerShell из корня проекта с установленными зависимостями выполните

```powershell
$env:ENABLED_SOURCES = 'findgamejobs,workwithindies,gamescareer,realworkfromanywhere,jobicy,greenhouse,lever,ashby'
python -X utf8 -m jobspybot --env NUL check-sources --strict "2d animator"
```

Команда использует переменные текущего процесса. Чтобы ограничение списка не влияло
на последующий запуск бота, выполняйте проверку в отдельном терминале.
На Linux можно запустить отдельный процесс с переменной окружения

```bash
ENABLED_SOURCES=findgamejobs,workwithindies,gamescareer,realworkfromanywhere,jobicy,greenhouse,lever,ashby \
  python -m jobspybot --env /dev/null check-sources --strict "2d animator"
```

Для RSS и карьерных API проверяется число исходных записей, поскольку узкий запрос
может не совпасть ни с одной вакансией. В строгом режиме пустой набор активных площадок,
пустая лента или частичный сбой приводят к ненулевому коду выхода. У площадок с
серверным поиском строгий режим по-прежнему проверяет число найденных объявлений.

В админке и `GET /api/status` поля `feed_size`, `last_count` и `not_modified` показывают
число исходных объявлений, сумму совпадений по запросам и число ответов 304 при
последнем обновлении. Совпадения могут пересекаться. Код 429 и Retry-After останавливают
запросы к хосту. Пауза площадки сохраняется в SQLite. При 410 она составляет как минимум
сутки. При 401, 403 или капче проверьте условия и доступность источника.

## Проверка релиза и откат

Перед установкой сохраните текущий коммит, рабочее окружение, unit-файл и отдельную
согласованную копию SQLite. Проверьте копию по [инструкции восстановления](backup.md).
После обновления проверьте версию, состояние службы, окончание цикла и ошибки отдельных
источников. Версия 1.1.0 добавляет таблицу повторных оценок без удаления существующих
столбцов. При возврате к предыдущей версии сначала восстановите код, окружение и unit,
оставив текущую базу. Восстановление самой базы из архива отменит последующие изменения
пользователей, включая платежи, и требует отдельного решения.
