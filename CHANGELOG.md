# Изменения

## [1.15.0](https://github.com/snn02/agent-mail/releases/tag/v1.15.0) — 30 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.15.0.md) · [Майлстоун](https://github.com/snn02/agent-mail/milestone/15)

- Новый search --summary считает совпадения, несовпадения и пропуски без выдачи карточек. С --pages можно запросить до восьми страниц.
- При неполном результате клиент сообщает причину остановки. Сбой выхода из сеанса в режиме сводки не скрывается.
- Проверки двух потоков вывода включены в приёмку Windows. В руководстве и навыке есть пример подсчёта отчётов.

## [1.14.0](https://github.com/snn02/agent-mail/releases/tag/v1.14.0) — 30 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.14.0.md) · [Майлстоун](https://github.com/snn02/agent-mail/milestone/14)

- Поиск по точному получателю в Кому, по отдельному выбору и в Копии. Два запроса для входящих и отправленных описаны в руководстве и навыке.
- Ускорение --fast-to требует согласия на передачу адреса серверу. Диагностика и продолжение учитывают фильтр получателя.
- Исправлен пропуск при точном повторе адреса в кодированном имени получателя. В --diagnostics добавлена разбивка причин invalid_recipient (#208).
- Добавлена отдельная проверка черновика выпуска. Обновлена база проверки установки и возврата до v1.13.0.

## [1.13.0](https://github.com/snn02/agent-mail/releases/tag/v1.13.0) — 29 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.13.0.md) · [Майлстоун](https://github.com/snn02/agent-mail/milestone/13)

- Поиск по отправителю с отбором на сервере и локальной перепроверкой. Обычный поиск сохранён.
- Период до 3660 дней и ручное продолжение после обрыва.
- Отдельное право на заголовки крупных писем. Диагностика различает превышение размера письма, размера заголовков и ошибку разбора.
- Обновлены руководство, навык и проверка возврата на v1.12.0. Новые поля профиля и флаги требуют v1.13.0.

## [1.12.0](https://github.com/snn02/agent-mail/releases/tag/v1.12.0) — 29 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.12.0.md)

- [#111](https://github.com/snn02/agent-mail/issues/111) — search --diagnostics показывает причины пропусков по отправителю. Без флага прежний формат JSON.
- [#114](https://github.com/snn02/agent-mail/issues/114) — история и новые письма распознают [однозначный адрес при кодированном имени в кавычках](docs/sender.md). Группы, повторы адреса в имени и неполные заголовки могут сократить выборку.
- [#115](https://github.com/snn02/agent-mail/issues/115) — проверка ответа в папке с другими тестовыми письмами.
- [#116](https://github.com/snn02/agent-mail/issues/116) — [пример диагностики](docs/user-guide/safety.md#если-поиск-не-нашёл-письмо) в руководстве, обновлён навык.
- [#117](https://github.com/snn02/agent-mail/issues/117) — проверка поставки останавливается при пропуске обязательных тестов.

## [1.11.1](https://github.com/snn02/agent-mail/releases/tag/v1.11.1) — 29 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.11.1.md)

- [#163](https://github.com/snn02/agent-mail/issues/163) — список и скачивание поддерживают однозначное кодированное имя вложения в кавычках.
- [#164](https://github.com/snn02/agent-mail/issues/164) — проверка исходных параметров имени, в том числе составных имён RFC 2231. Небезопасный или противоречивый заголовок останавливает операцию.
- [#165](https://github.com/snn02/agent-mail/issues/165) — уточнены сообщения об ошибках и инструкции агента. Код 4 и формат JSON сохранены.
- [#166](https://github.com/snn02/agent-mail/issues/166), [#167](https://github.com/snn02/agent-mail/issues/167) — регрессии вложений и проверка обновления с 1.11.0 и возврата.

## [1.11.0](https://github.com/snn02/agent-mail/releases/tag/v1.11.0) — 29 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.11.0.md)

- [#153](https://github.com/snn02/agent-mail/issues/153) — скачивание одного вложения из истории в проект без изменения прочитанности. Требуется явное разрешение allow_attachments и история. Выдача оригиналов осталась независимой.
- [#154](https://github.com/snn02/agent-mail/issues/154) — список имён и отметка о дублях через attachment --list.
- [#155](https://github.com/snn02/agent-mail/issues/155) — [пример для агента](docs/user-guide/scenarios.md#8-скачать-отчёт-из-прочитанного-письма), общий навык и проверка Windows ZIP.
- [#156](https://github.com/snn02/agent-mail/issues/156) — [порог размера письма](docs/attachment-limits.md) проверен на синтетических ZIP. Лимит истории остался прежним.

## [1.10.0](https://github.com/snn02/agent-mail/releases/tag/v1.10.0) — 24 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.10.0.md)

- [#149](https://github.com/snn02/agent-mail/issues/149) — [мастер выбора папок](docs/user-guide/folders.md#как-включить-историю-и-черновики) для владельца. Команда `setup-folders` проверяет папки на сервере и показывает права до сохранения. Для возврата к предыдущему профилю есть `--restore`. Навык объясняет, как запустить мастер лично.
- [#148](https://github.com/snn02/agent-mail/issues/148) — проверка обновления с 1.9.1 и возврата.

## [1.9.1](https://github.com/snn02/agent-mail/releases/tag/v1.9.1) — 24 декабря 2026 года

- [#145](https://github.com/snn02/agent-mail/issues/145) — короткий README и [руководство](docs/user-guide/README.md) с готовыми запросами к агенту. [Справочник команд](CLI.md) доступен в ZIP. Команды, права и форматы писем не изменились.
- [#141](https://github.com/snn02/agent-mail/issues/141) — проверка обновления с 1.9.0 и возврата.

## [1.9.0](https://github.com/snn02/agent-mail/releases/tag/v1.9.0) — 24 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.9.0.md)

- [#126](https://github.com/snn02/agent-mail/issues/126), [#127](https://github.com/snn02/agent-mail/issues/127), [#128](https://github.com/snn02/agent-mail/issues/128) — руководство для Windows, выделенная папка, шесть профилей и пять примеров запросов в ZIP.
- [#129](https://github.com/snn02/agent-mail/issues/129), [#130](https://github.com/snn02/agent-mail/issues/130) — семь задач с почтой, согласованный с руководством навык и разбор ошибок. Передача внешней модели требует проверки данных владельцем. Обезличивание не выполняется.
- [#124](https://github.com/snn02/agent-mail/issues/124), [#131](https://github.com/snn02/agent-mail/issues/131), [#132](https://github.com/snn02/agent-mail/issues/132) — проверка примеров и поставки с переходом с 1.8.0 и возвратом. Права, команды и форматы данных сохранены.

## [1.8.0](https://github.com/snn02/agent-mail/releases/tag/v1.8.0) — 24 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.8.0.md)

- [#119](https://github.com/snn02/agent-mail/issues/119) — `send` принимает `cc` и `attachments`. Проверка без сети показывает получателей и имена файлов. При коде 5 различайте `partial` и `unknown`, сверяйте доставку до повтора.
- [#112](https://github.com/snn02/agent-mail/issues/112), [#121](https://github.com/snn02/agent-mail/issues/121) — проверка перехода с 1.7.0 и возврата, единая установка Windows и инструкции для навыка. Старый текстовый JSON, профили и журналы не требуют миграции.

## [1.7.0](https://github.com/snn02/agent-mail/releases/tag/v1.7.0) — 24 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.7.0.md)

- [#97](https://github.com/snn02/agent-mail/issues/97), [#98](https://github.com/snn02/agent-mail/issues/98) — новая команда `draft verify` сверяет ссылку в сохранённом ответе с исходным письмом. Возвращает исход записи и результат сверки отдельно. Не читает тело и не изменяет письма.
- [#99](https://github.com/snn02/agent-mail/issues/99), [#100](https://github.com/snn02/agent-mail/issues/100) — проверены ответы и отказы на имитаторе IMAP. Необязательный навык объясняет, когда нужна ручная сверка.
- [#96](https://github.com/snn02/agent-mail/issues/96), [#101](https://github.com/snn02/agent-mail/issues/101), [#102](https://github.com/snn02/agent-mail/issues/102) — база обновления v1.6.0, инструкция для отдельной ручной проверки владельцем и приёмка Windows x64.

Команды 1.x и журналы сохраняют прежний формат. Для сверки нужны отдельное поручение и исходный запрос создания ответа. Отсутствие подтверждения не разрешает повторное сохранение.

## [1.6.0](https://github.com/snn02/agent-mail/releases/tag/v1.6.0) — 24 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.6.0.md)

- [#79](https://github.com/snn02/agent-mail/issues/79), [#80](https://github.com/snn02/agent-mail/issues/80) — команда `check --drafts` проверяет назначение одной настроенной папки по IMAP без выбора письма, чтения переписки и записи.
- [#29](https://github.com/snn02/agent-mail/issues/29), [#83](https://github.com/snn02/agent-mail/issues/83), [#86](https://github.com/snn02/agent-mail/issues/86) — отдельно описаны права на сервере, локальная проверка, порядок сетевой диагностики и остановка при отказе. Обновлён необязательный навык.
- [#78](https://github.com/snn02/agent-mail/issues/78), [#81](https://github.com/snn02/agent-mail/issues/81), [#82](https://github.com/snn02/agent-mail/issues/82), [#84](https://github.com/snn02/agent-mail/issues/84) — синтетические проверки протокола, примеров PowerShell из ZIP, перехода с v1.5.0 и возврата.

Windows x64. Проверка не доказывает право записи. Команда не изменяет профиль, журналы и состояние писем. Для подключения нужно отдельное поручение.

## [1.5.0](https://github.com/snn02/agent-mail/releases/tag/v1.5.0) — 23 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.5.0.md)

- [#60](https://github.com/snn02/agent-mail/issues/60), [#61](https://github.com/snn02/agent-mail/issues/61), [#62](https://github.com/snn02/agent-mail/issues/62) — отдельное разрешение профиля, проверка одной папки и просмотр текстового ответа в цепочке.
- [#63](https://github.com/snn02/agent-mail/issues/63), [#64](https://github.com/snn02/agent-mail/issues/64), [#65](https://github.com/snn02/agent-mail/issues/65) — подтверждённое сохранение через IMAP без SMTP, общий журнал проектов, локальный статус и сверка по Message-ID.
- [#66](https://github.com/snn02/agent-mail/issues/66) — необязательный навык различает текст в чате, проверку, запись и отправку.
- [#58](https://github.com/snn02/agent-mail/issues/58), [#59](https://github.com/snn02/agent-mail/issues/59), [#67](https://github.com/snn02/agent-mail/issues/67) — тесты парсера IMAP, параллельных запусков, обновления с v1.4.0 и отката.

Windows x64. Прежние профили не получают разрешения на запись. Сервер должен подтвердить атрибут \Drafts. Защита от повтора требует одного исправного журнала. При неизвестном результате необходима ручная сверка.

## [1.4.0](https://github.com/snn02/agent-mail/releases/tag/v1.4.0) — 23 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.4.0.md)

- [#30](https://github.com/snn02/agent-mail/issues/30), [#40](https://github.com/snn02/agent-mail/issues/40), [#41](https://github.com/snn02/agent-mail/issues/41) — отдельное право на историю, doctor --history и проверка разрешённых папок.
- [#42](https://github.com/snn02/agent-mail/issues/42), [#43](https://github.com/snn02/agent-mail/issues/43), [#44](https://github.com/snn02/agent-mail/issues/44) — ограниченный поиск прочитанных и непрочитанных писем, получение текста и доступного фрагмента цепочки. История не меняет очередь и серверные флаги.
- [#45](https://github.com/snn02/agent-mail/issues/45) — общий навык для поиска и сводки с указанием границ результата.
- [#39](https://github.com/snn02/agent-mail/issues/39), [#46](https://github.com/snn02/agent-mail/issues/46) — переход с v1.3.0 и возврат, проверка обоих типов профиля и изоляции истории.

Windows x64. История по умолчанию отключена, включая full. При добавлении policy в прежнюю схему проверьте доступ к SMTP и MIME. Серверные черновики не реализованы. [Контракт и ограничения](docs/history.md).

## [1.3.0](https://github.com/snn02/agent-mail/releases/tag/v1.3.0) — 23 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.3.0.md)

- [#23](https://github.com/snn02/agent-mail/issues/23), [#24](https://github.com/snn02/agent-mail/issues/24) — режимы read-only и full, раздельные ссылки на хранилище для IMAP и SMTP, локальная проверка исходящего текста без SMTP.
- [#25](https://github.com/snn02/agent-mail/issues/25) — ограничения папок, периода, числа писем, размера и выдачи MIME в профиле владельца.
- [#26](https://github.com/snn02/agent-mail/issues/26), [#27](https://github.com/snn02/agent-mail/issues/27) — автономная диагностика doctor, обновлённый необязательный навык и пример профиля без отправки.
- [#22](https://github.com/snn02/agent-mail/issues/22), [#28](https://github.com/snn02/agent-mail/issues/28) — проверка базы обновления, совместимости и отката с сохранением профиля, журнала и ранее установленного навыка.

Корректные прежние профили сохраняют права. Проверяются все настроенные транспорты. Новые поля не поддерживаются старыми версиями клиента. При откате не снимайте ограничения ради совместимости. Подробности в [руководстве](README.md).

## [1.2.0](https://github.com/snn02/agent-mail/releases/tag/v1.2.0) — 23 декабря 2026 года

[Проверка поставки и ретроспектива](docs/releases/v1.2.0.md)

- [#2](https://github.com/snn02/agent-mail/issues/2), [#3](https://github.com/snn02/agent-mail/issues/3), [#4](https://github.com/snn02/agent-mail/issues/4) — формы задач и PR, закрытый канал для сообщений об уязвимостях, карта компонентов и история архитектурных решений.
- [#5](https://github.com/snn02/agent-mail/issues/5), [#6](https://github.com/snn02/agent-mail/issues/6), [#7](https://github.com/snn02/agent-mail/issues/7) — автономные проверки контракта, Windows CI, контроль состава ZIP, профиля и журнала при обновлении и возврате.
- [#8](https://github.com/snn02/agent-mail/issues/8), [#9](https://github.com/snn02/agent-mail/issues/9), [#10](https://github.com/snn02/agent-mail/issues/10) — защита main, регламент выпуска и приёмка кандидата.
- Почтовые команды, форматы JSON и кодов завершения, настройки, журнал и необязательный навык совместимы с 1.1.0. Новых почтовых разрешений нет. Поддерживается Windows x64.

## [1.1.0](https://github.com/snn02/agent-mail/releases/tag/v1.1.0)

Добавлен необязательный навык agent-mail с установкой для нескольких агентных сред.

## [1.0.0](https://github.com/snn02/agent-mail/releases/tag/v1.0.0)

Первый выпуск клиента IMAP и SMTP для Windows x64.
