import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .credentials import password_from_windows, tls_context
from .settings import address, line, require, Problem, can_send, credential_for


def send(profile, draft, confirm):
    require(set(draft) == {"to", "subject", "body"})
    recipient = address(draft["to"])
    require(
        line(draft["subject"])
        and isinstance(draft["body"], str)
        and draft["body"].strip()
    )
    sender = profile["account"]
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, recipient, draft["subject"]
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[1])
    msg.set_content(draft["body"], charset="utf-8", cte="base64")
    if not confirm:
        return {"sent": False, "from": sender, **draft}
    require(can_send(profile), "Отправка недоступна для профиля.")
    endpoint = profile["smtp"]
    with smtplib.SMTP_SSL(
        endpoint["server"], endpoint["port"], timeout=30, context=tls_context()
    ) as client:
        client.login(
            sender, password_from_windows(credential_for(profile, "smtp"), sender)
        )
        try:
            refused = client.send_message(msg, from_addr=sender, to_addrs=[recipient])
        except (
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused,
            smtplib.SMTPDataError,
        ):
            raise Problem(
                "SMTP отклонил письмо. Проверьте отправителя и адресата.", 4
            ) from None
        except (OSError, smtplib.SMTPException):
            raise Problem(
                "Статус SMTP неизвестен. Проверьте доставку перед повтором.", 5
            ) from None
        if refused:
            raise Problem("SMTP отклонил адресата.", 4)
    return {"sent": True, "to": recipient, "message_id": msg["Message-ID"]}
