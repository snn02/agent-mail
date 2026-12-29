import argparse
import imaplib
import json
import smtplib
import sqlite3
import sys

from . import VERSION, history, drafts
from .delivery import DeliveryError, send
from .inbox import journal, receive, remember
from .settings import (
    account,
    authorize_read,
    read_json,
    require,
    Problem,
    can_raw,
    can_attach,
    RAW_WARNING,
    can_history,
    can_draft,
    can_send,
    capabilities,
)


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        raise Problem("Проверьте аргументы команды. Справка: " + self.prog + " --help")


def parse(argv):
    cli = Parser(
        prog="agent-mail",
        description="Почта для Windows. Вывод JSON UTF-8.",
        epilog="Пример: agent-mail read --account work --config read.local.json",
    )
    cli.add_argument("--version", action="version", version="%(prog)s " + VERSION)
    sub = cli.add_subparsers(dest="command", required=True)
    for name, description in [
        ("draft", "Проверить или сохранить ответ через IMAP без отправки"),
        ("doctor", "Показать локальные возможности профиля без сети и чтения пароля"),
        ("search", "Искать письма в истории в пределах политики"),
        (
            "attachment",
            "Показать имена или сохранить одно вложение в проекте без изменения прочитанности",
        ),
        ("get", "Прочитать текст письма из истории по id без изменения флагов"),
        ("thread", "Прочитать доступную часть цепочки по id из поиска"),
        (
            "setup-folders",
            "Мастер владельца: настроить историю и черновики без чтения писем",
        ),
        ("folders", "Проверить доступные папки истории"),
        ("check", "Проверить вход по IMAP"),
        ("preview", "Показать заголовки новых непрочитанных писем"),
        ("read", "Получить новые непрочитанные письма"),
        (
            "send",
            "Проверить письмо, копии и вложения без SMTP или отправить с --confirm",
        ),
        ("ack", "Подтвердить обработку после read --defer-ack"),
    ]:
        p = sub.add_parser(name, help=description, description=description)
        if name != "ack":
            p.add_argument(
                "--account", required=True, help="имя профиля из LocalAppData"
            )
        if name == "draft":
            p.add_argument(
                "action",
                choices=("preview", "create", "status", "verify"),
                help="preview без записи, create с confirmation и --confirm, status только с key, verify с исходным JSON create и без записи",
            )
            p.add_argument(
                "--input",
                required=True,
                help="JSON с key, id, to, subject и body или - для stdin",
            )
            p.add_argument(
                "--confirm",
                action="store_true",
                help="только для create, сохранить согласованный ответ в черновиках",
            )
            p.add_argument(
                "--check",
                action="store_true",
                help="только для status, сверить собственный Message-ID на сервере",
            )
        if name == "setup-folders":
            p.add_argument(
                "--restore",
                action="store_true",
                help="вернуть предыдущие настройки без подключения",
            )
        if name == "check":
            p.add_argument(
                "--drafts",
                action="store_true",
                help="проверить одну папку по IMAP без чтения писем и пробной записи. Пример: agent-mail check --account work --drafts",
            )
        if name == "doctor":
            p.add_argument(
                "--attachments",
                action="store_true",
                help="показать право скачивания и предупредить о вложениях в оригиналах",
            )
            p.add_argument(
                "--drafts",
                action="store_true",
                help="показать локальное разрешение серверного черновика",
            )
            p.add_argument(
                "--history",
                action="store_true",
                help="добавить доступ к истории в диагностику",
            )
        if name in ("preview", "read"):
            p.add_argument("--config", help="файл JSON с фильтрами или - для stdin")
        if name == "attachment":
            p.usage = "agent-mail attachment --account ACCOUNT --id ID (--list | --name NAME --out OUT)"
            group = p.add_mutually_exclusive_group(required=True)
            group.add_argument(
                "--list",
                action="store_true",
                help="показать только имена вложений и признак неоднозначности",
            )
            group.add_argument("--name", help="точное имя файла в письме")
            p.add_argument(
                "--out",
                help="новый файл относительно текущей папки проекта",
            )
        if name in ("get", "thread", "attachment"):
            p.add_argument(
                "--id", required=True, help="идентификатор результата search"
            )
        if name == "search":
            p.add_argument(
                "--summary",
                action="store_true",
                help="только счётчики без карточек и позиции. Код 6 при пропусках, продолжении или частичном сбое. Без --diagnostics, --resumable и cursor",
            )
            p.add_argument(
                "--pages",
                choices=tuple("12345678"),
                action="append",
                metavar="N",
                help="только с --summary, явно ограничить число страниц от 1 до 8. По умолчанию одна. При обрыве остановка без повтора",
            )
            p.add_argument(
                "--resumable",
                action="store_true",
                help="при обрыве связи вернуть позицию на 24 часа от начала поиска. Нужны since и before. Продолжайте вручную с теми же условиями",
            )
            p.add_argument(
                "--large-headers",
                action="store_true",
                help="с правом allow_large_headers искать заголовки писем больше 2 МиБ без доступа к содержимому",
            )
            p.add_argument(
                "--long-period",
                action="store_true",
                help="до 3660 дней с явными since и before. Следуйте cursor пока more=true, включая пустые страницы",
            )
            p.add_argument(
                "--fast-to",
                action="store_true",
                help="передать адрес to серверу для поиска в Кому (также в Копии при include_cc=true). Возможны пропуски. Несовместимо с --fast-from",
            )
            p.add_argument(
                "--fast-from",
                action="store_true",
                help="передать точный from серверу и перепроверить адрес локально. Совпадение не подтверждает личность и не задаёт получателя ответа. Сервер может пропустить письма. Для полной проверки ищите без этого флага",
            )
            p.add_argument(
                "--diagnostics",
                action="store_true",
                help="с фильтром from или to показать счётчики пропусков за период на этой странице (нет поля, неоднозначный или другой адрес, размер письма или заголовков, ошибка разбора). Причины invalid_recipient в recipient_errors. При more или errors пустая страница не означает отсутствие писем",
            )
            p.add_argument(
                "--config",
                required=True,
                help="JSON поиска или - для stdin. to — один точный адрес в Кому, include_cc=true добавляет Копию. Проверка локальная",
            )
        if name == "read":
            p.add_argument(
                "--raw",
                action="store_true",
                help="выдать полный MIME в base64, если разрешено профилем",
            )
            p.add_argument(
                "--defer-ack",
                action="store_true",
                help="отложить запись о получении до ack",
            )
        if name == "send":
            p.add_argument(
                "--draft",
                required=True,
                help="JSON с to, subject, body и необязательными массивами cc и attachments. Пути от каталога JSON, для stdin (-) от текущего каталога",
            )
            p.add_argument(
                "--confirm",
                action="store_true",
                help="отправить по SMTP всем адресатам. При коде 5 сверить доставку, не повторять",
            )
        if name == "ack":
            p.add_argument(
                "--input",
                required=True,
                help="JSON с массивом receipts или - для stdin",
            )
    return cli.parse_args(argv or ["--help"])


def emit(result, error=False):
    print(
        json.dumps(result, ensure_ascii=False),
        file=sys.stderr if error else sys.stdout,
        flush=True,
    )


def run(args):
    cmd = args.command
    if cmd == "setup-folders":
        from . import setup_folders

        emit({"status": setup_folders.run(args.account, args.restore)})
        return 0
    if cmd == "ack":
        data = read_json(args.input)
        require(set(data) == {"receipts"})
        with journal() as db:
            result = remember(db, data["receipts"])
        emit(result)
        return 0
    if cmd == "check" and args.drafts:
        emit(drafts.check(args.account))
        return 0
    profile = account(args.account, None if cmd in ("send", "doctor") else "imap")
    if cmd == "doctor":
        result = capabilities(profile)
        if args.attachments:
            result["attachments"] = can_attach(profile)
            if can_raw(profile):
                result["warning"] = RAW_WARNING
        if args.drafts:
            result["drafts"] = can_draft(profile)
        if args.history:
            result["history"] = can_history(profile)
        emit(result)
    elif cmd == "draft":
        require(
            args.confirm == (args.action == "create"),
            "Для записи нужны create и --confirm.",
        )
        require(not args.check or args.action == "status")
        operation = drafts.create if args.confirm else drafts.preview
        try:
            if args.action == "status":
                emit(drafts.status(profile, args.account, args.input, args.check))
            elif args.action == "verify":
                emit(drafts.verify(profile, args.account, args.input))
            else:
                emit(operation(profile, args.account, args.input))
        except sqlite3.Error:
            raise Problem(
                "Журнал черновиков недоступен. Проверьте состояние.", 1
            ) from None
    elif cmd == "attachment":
        from . import attachments

        emit(attachments.run(profile, args))
    elif cmd == "get":
        emit(history.get(profile, args.account, args.id))
    elif cmd in ("folders", "search", "thread"):
        if cmd == "folders":
            output = history.folders(profile)
        elif cmd == "search":
            require(
                args.pages is None or (args.summary and len(args.pages) == 1),
                "Укажите --pages один раз и только с --summary.",
            )
            if args.summary:
                require(
                    not args.diagnostics and not args.resumable,
                    "Сводка несовместима с --diagnostics и --resumable.",
                )
                totals = history.summary(
                    profile,
                    args.account,
                    args.config,
                    pages=int(args.pages[0]) if args.pages else 1,
                    fast_from=args.fast_from,
                    fast_to=args.fast_to,
                    long_period=args.long_period,
                    large_headers=args.large_headers,
                )
                emit(totals)
                if totals["stop"] != "end" or totals["skipped"]:
                    emit(
                        {
                            "error": "Неполная сводка. Проверьте stop и reasons.",
                            "code": 6,
                        },
                        True,
                    )
                    return 6
                return 0
            output = history.search(
                profile,
                args.account,
                args.config,
                diagnostics=args.diagnostics,
                fast_from=args.fast_from,
                fast_to=args.fast_to,
                long_period=args.long_period,
                large_headers=args.large_headers,
                resumable=args.resumable,
            )
        else:
            output = history.thread(profile, args.account, args.id)
        emit(output)
        if output["errors"]:
            emit({"error": "Частичный результат. Проверьте errors в JSON."}, True)
            return 6
    elif cmd == "send":
        if args.confirm:
            require(can_send(profile), "Отправка недоступна для профиля.")
        emit(send(profile, read_json(args.draft), args.confirm, draft_path=args.draft))
    elif cmd == "check":
        emit(receive(profile, None, None))
    else:
        raw = getattr(args, "raw", False)
        if raw:
            require(can_raw(profile), "Выдача MIME запрещена профилем.")
        config = authorize_read(
            profile, read_json(args.config) if args.config else {}, raw
        )
        with journal() as db:
            result = receive(
                profile,
                config,
                db,
                preview=cmd == "preview",
                raw=getattr(args, "raw", False),
            )
            if cmd == "read" and not args.defer_ack and result["messages"]:
                remember(db, [row["receipt"] for row in result["messages"]])
            emit(result)
            if result["errors"]:
                emit({"error": "Частичный результат. Проверьте errors в JSON."}, True)
                return 6
    return 0


def main(argv=None):
    try:
        return run(parse(sys.argv[1:] if argv is None else argv))
    except DeliveryError as exc:
        error = {"error": str(exc), "code": exc.code, "state": exc.state}
        if exc.refused_indices is not None:
            error["refused_indices"] = exc.refused_indices
        emit(error, True)
        return exc.code
    except drafts.CheckError as exc:
        emit({"error": str(exc), "code": exc.code, "reason": exc.reason}, True)
        return exc.code
    except drafts.WriteError as exc:
        emit({"error": str(exc), "code": exc.code, "state": exc.state}, True)
        return exc.code
    except history.Interrupted as exc:
        emit({"error": str(exc), "code": exc.code, "cursor": exc.cursor}, True)
        return exc.code
    except Problem as exc:
        message, code = str(exc), exc.code
    except KeyboardInterrupt:
        message, code = "Прервано. Проверьте состояние перед повтором.", 130
    except sqlite3.Error:
        message, code = (
            "Журнал получения занят или недоступен. Проверьте LocalAppData.",
            1,
        )
    except (imaplib.IMAP4.error, smtplib.SMTPException, OSError):
        message, code = (
            "Проверьте сеть, TLS и вход. Перед повтором отправки проверьте доставку.",
            4,
        )
    except Exception:
        message, code = (
            "Ошибка обработки. Проверьте входные данные и совместимость версии.",
            1,
        )
    emit({"error": message, "code": code}, True)
    return code
