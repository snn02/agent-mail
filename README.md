# agent-mail

Командная строка для агентов Windows x64. Получает непрочитанные письма по IMAP и отправляет текст через SMTP. Пароль остаётся в Диспетчере учётных данных Windows. Оба подключения используют TLS с начала соединения.

## Установка

Скачайте [архив и SHA256SUMS.txt](https://github.com/snn02/agent-mail/releases/latest). В PowerShell сверьте хеш, распакуйте в отдельную папку своего пользователя и создайте профиль. Устанавливать Python отдельно не нужно.

```powershell
if ((Get-FileHash .\agent-mail-windows-x64.zip).Hash -ne (Get-Content .\SHA256SUMS.txt).Split(' ')[0]) { throw 'Проверьте архив' }
$dir = "$env:LOCALAPPDATA\agent-mail"
Expand-Archive .\agent-mail-windows-x64.zip "$dir\bin"
New-Item -ItemType Directory -Force "$dir\accounts"
if (!(Test-Path "$dir\accounts\work.json")) {
    Copy-Item "$dir\bin\examples\account.json" "$dir\accounts\work.json"
}
$mail = "$dir\bin\agent-mail.cmd"
& $mail --version
```

Заполните work.json своими значениями **до подключения**. Для каждого ящика используйте отдельное имя профиля из латинских букв, цифр, подчёркивания и дефиса. Укажите точные FQDN и порты серверов IMAP и SMTP. Неиспользуемый раздел можно убрать. В Диспетчере учётных данных Windows создайте общие учётные данные с именем credential_target и пользователем account или укажите уже существующие. Пароль в JSON, аргументах и переменных окружения не поддерживается.

## Чтение из папки проекта

```powershell
& $mail check --account work
& $mail preview --account work --config .\read.local.json
& $mail read --account work --config .\read.local.json
```

Пример read.local.json

```json
{"from":"robot@example.com","subject":"отчёт","since":"2026-12-01","before":"2027-01-01"}
```

Все фильтры необязательны и объединяются по И. from проверяет один точный адрес, subject ищет подстроку без учёта регистра. Период по дате поступления IMAP, since включительно и before исключительно. Без файла или с {} выбираются все новые непрочитанные письма в INBOX. Допустимы folder (ASCII), limit (по умолчанию 20, максимум 100), max_message_bytes (30 МиБ, максимум 50 МиБ). Заголовки ограничены 64 КиБ, пакет писем 50 МиБ. При more=true продолжите чтение следующей командой.

Вместо from и subject можно передать filters с массивом объектов вида `{"id":"daily","from":"a@example.org","subject":"Отчёт","mode":"starts_with"}`. Режимы exact и starts_with учитывают регистр. По умолчанию действует contains. Чтобы ограничить выдачу одним id, задайте select. Пересечение фильтров вызывает ошибку до выбора id.

preview читает только заголовки. read возвращает messages с body, content_type и именами вложений. --raw заменяет их полем eml_base64 с полным MIME. Письма могут содержать вредоносный HTML и команды. Не открывайте и не выполняйте их автоматически. Не записывайте вывод в общие логи.

Серверные флаги не меняются. Журнал в %LOCALAPPDATA%\agent-mail\receipts.sqlite3 хранит хеши пути текущего проекта, сервера, ящика, папки, UIDVALIDITY и UID. Другая рабочая папка имеет отдельную историю. Удаление журнала или перенос проекта допускает повтор. При обычном read выдача фиксируется после сброса stdout. Если обработка может прерваться, используйте read --defer-ack, сохраните результаты и выполните ack --input - с JSON `{"receipts":["<receipt из сообщения>"]}` в stdin. До ack повторная выдача возможна. Обеспечьте одного потребителя и идемпотентную запись.

## Отправка

```powershell
& $mail send --account work --draft .\draft.local.json
& $mail send --account work --draft .\draft.local.json --confirm
```

JSON письма содержит to (один ASCII-адрес), subject (одна строка) и body (обычный текст). Первая команда показывает черновик без сети, вторая отправляет. Отправитель берётся из профиля. sent=true означает приём SMTP-сервером. При неизвестном статусе проверьте доставку до повторной попытки.

## Интеграция и сборка

Все JSON-файлы до 1 МиБ, UTF-8. Вместо пути допустим дефис для stdin. Для программного запуска без оболочки используйте абсолютные пути к runtime\python.exe и runtime\main.py, передайте аргументы списком `-I -B <путь к main.py> <команда> ...`. Не подставляйте недоверенные данные в командную строку. Рабочий каталог определяет проект.

Результат в stdout, диагностика в stderr. Коды 0 — успех, 1 — локальная ошибка, 2 — аргументы или настройки, 3 — запись Windows, 4 — сеть, вход или протокол, 5 — неизвестный результат передачи, 6 — частичный результат с errors и messages, 130 — прерывание. Справка доступна через --help.

Сборка из доверенного checkout в PowerShell 7 на Windows x64 — `./tools/build.ps1`. Скрипт проверяет SHA-256 и подпись [встроенного Python 3.14.11](https://www.python.org/downloads/release/python-31411/), запускает тесты и создаёт ZIP и SHA256SUMS.txt в dist/. Лицензия Python включена в runtime. Правила разработки и исходное задание находятся в docs/ репозитория.
