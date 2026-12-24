import ctypes
import os
from pathlib import Path, PureWindowsPath
import smtplib
import stat
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .credentials import password_from_windows, tls_context
from .settings import address, line, require, Problem, can_send, credential_for


MAX_BYTES = 50 << 20
MAX_ITEMS = 100
# Fixed types keep MIME headers independent of registry values on the host.
TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".zip": "application/zip",
}


class DeliveryError(Problem):
    def __init__(self, state, message, refused_indices=None):
        super().__init__(message, 4 if state == "refused" else 5)
        self.state = state
        self.refused_indices = refused_indices


def local_file(value, base):
    require(isinstance(value, str) and value.strip() and value.isprintable())
    win = PureWindowsPath(value)
    require(not win.drive.startswith("\\") and (not win.drive or win.is_absolute()))
    require(":" not in value[len(win.drive) :])
    require(not value.endswith(("/", "\\")))
    if os.name == "nt":
        require(not win.root or win.drive)
        require(
            not (
                os.path.isreserved(value)
                if hasattr(os.path, "isreserved")
                else win.is_reserved()
            )
        )
    else:
        require(not value.startswith("//") and not win.drive and "\\" not in value)
    path = base / value
    if os.name == "nt":
        require(len(path.drive) == 2 and path.drive[1] == ":")
        # Reject UNC, devices and mapped network drives before reading anything.
        require(ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 5, 6))
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        require(not stat.S_ISLNK(info.st_mode))
        require(
            not (
                getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        )
    require(stat.S_ISREG(info.st_mode))
    return path, info.st_size


def attach(msg, values, base):
    require(isinstance(values, list) and len(values) <= MAX_ITEMS)
    remaining = MAX_BYTES
    names = []
    for index, value in enumerate(values, 1):
        try:
            path, size = local_file(value, base)
            require(size <= remaining)
            with path.open("rb") as stream:
                payload = stream.read(size + 1)
            require(len(payload) == size)
            kind = TYPES.get(path.suffix.lower(), "application/octet-stream")
            main, sub = kind.split("/")
            msg.add_attachment(payload, maintype=main, subtype=sub, filename=path.name)
        except (Problem, OSError, ValueError, OverflowError):
            raise Problem(
                f"Вложение {index}: проверьте локальный путь, доступность и суммарный размер до 50 МиБ."
            ) from None
        remaining -= size
        names.append(path.name)
    return names


def transmit(profile, msg, recipients):
    sender = profile["account"]
    endpoint = profile["smtp"]
    # Preserve the DATA outcome even when QUIT fails.
    outcome = None
    try:
        with smtplib.SMTP_SSL(
            endpoint["server"], endpoint["port"], timeout=30, context=tls_context()
        ) as client:
            client.login(
                sender, password_from_windows(credential_for(profile, "smtp"), sender)
            )
            try:
                refused = client.send_message(
                    msg, from_addr=sender, to_addrs=recipients
                )
            except smtplib.SMTPDataError as exc:
                # A malformed or unexpected final DATA reply does not prove refusal.
                outcome = "refused" if 400 <= exc.smtp_code < 600 else "unknown"
            except (
                smtplib.SMTPRecipientsRefused,
                smtplib.SMTPSenderRefused,
                smtplib.SMTPHeloError,
                smtplib.SMTPNotSupportedError,
            ):
                outcome = "refused"
            except (OSError, smtplib.SMTPException):
                outcome = "unknown"
            else:
                if not refused:
                    outcome = "accepted"
                elif not set(refused).issubset(recipients):
                    outcome = "unknown"
                elif len(refused) == len(recipients):
                    outcome = "refused"
                else:
                    outcome = "partial"
    except (OSError, smtplib.SMTPException):
        if outcome is None:
            raise
    if outcome == "refused":
        raise DeliveryError(
            "refused", "SMTP отклонил письмо. Проверьте отправителя и адресатов."
        )
    if outcome == "partial":
        indices = [i for i, recipient in enumerate(recipients) if recipient in refused]
        raise DeliveryError(
            "partial",
            "SMTP принял письмо только для части адресатов. Не повторяйте отправку. Проверьте доставку.",
            indices,
        )
    if outcome != "accepted":
        raise DeliveryError(
            "unknown", "Статус SMTP неизвестен. Проверьте доставку перед повтором."
        )


def send(profile, draft, confirm, *, draft_path="-"):
    fields = {"to", "subject", "body"}
    require(
        isinstance(draft, dict)
        and fields <= set(draft) <= fields | {"cc", "attachments"}
    )
    if confirm:
        require(can_send(profile), "Отправка недоступна для профиля.")
    recipient = address(draft["to"])
    cc = draft.get("cc", [])
    require(isinstance(cc, list) and len(cc) <= MAX_ITEMS)
    recipients = [recipient, *(address(v) for v in cc)]
    require(
        len(set(r.casefold() for r in recipients)) == len(recipients),
        "Уберите повтор адреса в To или Cc.",
    )
    require(
        line(draft["subject"])
        and isinstance(draft["body"], str)
        and draft["body"].strip()
    )
    sender = profile["account"]
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, recipient, draft["subject"]
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[1])
    try:
        msg.set_content(draft["body"], charset="utf-8", cte="base64")
    except UnicodeError:
        raise Problem("Проверьте кодировку текста.") from None
    extra = {}
    if "cc" in draft:
        extra["cc"] = cc
    if "attachments" in draft:
        base = Path.cwd() if draft_path == "-" else Path(draft_path).absolute().parent
        extra["attachments"] = attach(msg, draft["attachments"], base)
    if not confirm:
        return {"sent": False, "from": sender, **draft, **extra}
    transmit(profile, msg, recipients)
    return {"sent": True, "to": recipient, "message_id": msg["Message-ID"], **extra}
