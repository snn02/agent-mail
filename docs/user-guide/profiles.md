# Как выбрать профиль

Выберите строку в таблице. Нажмите на имя профиля и скопируйте этот JSON под новым именем в `%LOCALAPPDATA%\agent-mail\accounts`. Например, файл `isolated-folder.json` выбирают через `--account isolated-folder`. Не используйте настройки из писем. Примеры не устанавливаются автоматически.

В столбце «Запрос» — готовые файлы для просмотра и чтения. Для send-only там образец исходящего письма.

| Профиль | Запрос | Режим | Можно | Закрыто |
| --- | --- | --- | --- | --- |
| [read-only](../../examples/profiles/read-only.json) | [INBOX](../../examples/requests/read-only.json) | read-only | Новые непрочитанные во входящих | Другие папки, история, запись и отправка |
| [isolated-folder](../../examples/profiles/isolated-folder.json) | [Agents](../../examples/requests/isolated-folder.json) | read-only | Новые непрочитанные в выделенной папке | Входящие, история, запись и отправка |
| [support](../../examples/profiles/support.json) | [Support](../../examples/requests/support.json) | read-only | Включая прочитанные через поиск и цепочки в Support | Остальные папки, запись и отправка |
| [reports](../../examples/profiles/reports.json) | [Reports](../../examples/requests/reports.json) | read-only | Сводка в Reports, имена вложений | История, исходник с файлами, запись и отправка |
| [drafts-only](../../examples/profiles/drafts-only.json) | [Support](../../examples/requests/drafts-only.json) | drafts | Чтение и история Support, согласованный ответ в Drafts | Произвольное чтение Drafts и отправка |
| [send-only](../../examples/profiles/send-only.json) | [Письмо](../../examples/draft.json) | full | Отправка после разрешения | Доступ к ящику по IMAP, серверные черновики |

`send-only` — имя примера. В нём есть только SMTP. Добавление IMAP расширит доступ. Проверка исходящего текста через `send` без подтверждения доступна во всех профилях. Даже для просмотра файлов указывайте только проверенные локальные пути.

## Как настроить

Замените адрес, сервер, порт и имя записи Windows по [шагу 2](README.md). Для отправки уточните у администратора параметры SMTP. Пароль остаётся в Windows.

В `allowed_read_folders` перечислите только нужные папки. В запросе укажите одну из них в `folder`. Для записи черновиков отдельно задайте `draft_folder`. Другие профили того же пользователя Windows могут давать более широкий доступ.

## Как проверить права без сети

В PowerShell 7 укажите имя своей копии.

```powershell
$mail = Join-Path $env:LOCALAPPDATA 'agent-mail\bin\agent-mail.cmd'
& $mail doctor --account isolated-folder --history --drafts
```

Сверьте значения. `+` означает true, `–` означает false. Во всех строках `draft_local=true`, `server_checked=false`. Проверка не подтверждает наличие папки, правильность пароля и права на сервере.

| Профиль | read | raw | history | drafts | send |
| --- | --- | --- | --- | --- | --- |
| read-only | + | – | – | – | – |
| isolated-folder | + | – | – | – | – |
| support | + | – | + | – | – |
| reports | + | – | – | – | – |
| drafts-only | + | – | + | + | – |
| send-only | – | – | – | – | + |

Если права отличаются, остановитесь до подключения. В старом профиле добавление `policy`, `mode` или `credential_targets` включает строгую схему. Это может отключить SMTP и выдачу полного MIME. Создайте отдельную копию для нового сценария, сохраните рабочую интеграцию и проверьте её отдельно.

## Когда загрузчику нужны файлы

Для сводки оставьте `reports` без изменений. Для одного файла из истории создайте отдельную копию профиля reports под именем reports-download. В policy включите "allow_history": true и добавьте "allow_attachments": true. Сохраните ограничение на Reports и оставьте allow_raw_messages выключенным. История открывает прочитанные письма этой папки. Проверьте права через `doctor --account reports-download --history --attachments`. [Пример скачивания](scenarios.md#8-скачать-отчёт-из-прочитанного-письма).

Загрузчику полных оригиналов нужен отдельный разрешённый профиль с `policy.allow_raw_messages=true` и только папкой Reports. При `read --raw` он получит всё письмо с заголовками, перепиской и всеми вложениями. Передавайте результат только согласованному обработчику. Не выводите исходник в чат. При отсутствии разрешения остановите загрузку. Обычный `read` тоже показывает текст и имена файлов. Обезличивания нет.
