"""Download an explicitly named MIME part from bounded history on Windows."""

import base64
import ctypes
from contextlib import ExitStack, contextmanager
import hashlib
import os
import quopri
import re
import stat
import tempfile
from email import policy
from email.errors import MessageError, InvalidHeaderDefect
from email.parser import BytesParser
from pathlib import Path, PureWindowsPath

from . import history
from .inbox import mailbox
from .settings import Problem, require, can_attach

STRUCTURE = (
    "Структура письма повреждена или слишком сложна. Проверьте вложение вручную."
)
HEADER = "Некорректный или повторный заголовок MIME. Проверьте письмо вручную."
NAME = "Имя вложения небезопасно, неоднозначно или имеет неподдерживаемую кодировку. Проверьте его вручную."
CONTENT = "Данные вложения повреждены или используют неподдерживаемую кодировку. Файл не сохранён."
PATH_ERROR = "Укажите новый файл в существующей локальной папке проекта без ссылок."
EXISTS = "Файл уже существует. Выберите другое имя."


def filename_ok(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 255
        and value.isprintable()
        and value == value.strip()
        and not re.search(r'[\\/:*?"<>|]', value)
        and not value.endswith(".")
        and not re.fullmatch(
            r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³]) *(?:\..*)?",
            value,
            re.I,
        )
    )


def destination(value):
    require(
        value and not PureWindowsPath(value).anchor and not value.endswith(("/", "\\")),
        PATH_ERROR,
    )
    items = PureWindowsPath(value).parts
    require(items and all(filename_ok(i) for i in items), PATH_ERROR)
    path = Path.cwd().joinpath(*items)
    if os.name == "nt":
        require(
            len(path.drive) == 2
            and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6),
            PATH_ERROR,
        )
    for folder in reversed(path.parents):
        info = folder.lstat()
        require(
            stat.S_ISDIR(info.st_mode)
            and not getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            PATH_ERROR,
        )
    if os.path.lexists(path):
        raise Problem(EXISTS)
    return path


def pin_directories(stack, path):
    # Keep subdirectories from being renamed or turned into junctions during save.
    if os.name != "nt":
        return
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        w.LPCWSTR,
        w.DWORD,
        w.DWORD,
        w.LPVOID,
        w.DWORD,
        w.DWORD,
        w.HANDLE,
    ]
    create.restype = w.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [w.HANDLE]
    current = Path.cwd()
    for part in path.parent.relative_to(current).parts:
        current = current / part
        # FILE_SHARE_READ, OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT
        handle = create(str(current), 0, 1, None, 3, 0x02200000, None)
        if handle == w.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        stack.callback(close, handle)
        require(
            not current.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            PATH_ERROR,
        )


def publish(value, data):
    with ExitStack() as stack:
        path = destination(value)
        pin_directories(stack, path)
        write_new(value, data)


def write_new(value, data):
    # Stage only complete decoded bytes in the same directory. Never replace.
    path = destination(value)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            if f.write(data) != len(data):
                raise OSError
            f.flush()
            os.fsync(f.fileno())
        require(destination(value) == path, PATH_ERROR)
        if os.name == "nt":
            os.rename(temp, path)  # On Windows rename fails if the destination exists.
            temp = None
        else:
            os.link(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def mime_errors(message):
    # Only a fixed message leaves the MIME boundary, never the input or exception.
    try:
        yield
    except (
        ValueError,
        TypeError,
        AttributeError,
        LookupError,
        RecursionError,
        MessageError,
        OverflowError,
    ):
        raise Problem(message, 4) from None


def validate(condition):
    if not condition:
        raise ValueError


# Inspect the wire form before trusting parameters merged by the MIME parser.
PARAMETER = re.compile(
    r';[ \t]*([a-z0-9_*-]+)[ \t]*=[ \t]*(?:"([^"\\]*)"|([^ \t;\\"]+))[ \t]*',
    re.I | re.ASCII,
)


def wire_parameters(part, key):
    raw = next(v for k, v in part.raw_items() if k.lower() == key.lower())
    validate(len(raw) <= 8192 and raw.isascii())
    text = re.sub(r"\r?\n(?=[ \t])", "", raw).strip(" \t")
    pos = text.find(";")
    validate(pos > 0 and "=?" not in text[:pos])
    params = {}
    while pos < len(text):
        param = PARAMETER.match(text, pos)
        validate(param)
        name, quoted, token = param.groups()
        name = name.lower()
        validate(name not in params)
        params[name] = (quoted, token)
        pos = param.end()
    return params


def check_segments(params, field):
    # Reject gaps, duplicate indices and filename= mixed with filename*1=.
    names = [k for k in params if k == field or k.startswith(field + "*")]
    if names in ([field], [field + "*"]):
        return
    indices = []
    for name in names:
        segment = re.fullmatch(field + r"\*(0|[1-9][0-9]{0,2})\*?", name)
        validate(segment)
        indices.append(int(segment[1]))
    validate(indices and sorted(indices) == list(range(len(indices))))


# Some senders put encoded words in a quoted MIME parameter. Validate a
# deliberately narrow grammar independently of the email parser's recovery.
WORD = re.compile(
    r"=\?(utf-8|windows-1251|cp1251)\?([bq])\?([!-~]+?)\?=", re.I | re.ASCII
)


def legacy_name(value):
    validate(len(value) <= 2048 and value.isascii())
    pieces = []
    pos = 0
    charset = None
    while pos < len(value):
        m = WORD.match(value, pos)
        validate(m and len(pieces) < 24)
        encoding, mode, payload = m.groups()
        encoding = encoding.lower()
        validate(charset in (None, encoding))
        charset = encoding
        if mode.lower() == "b":
            data = base64.b64decode(payload, validate=True)
            validate(base64.b64encode(data).decode("ascii") == payload)
        else:
            validate(
                "?" not in payload and not re.search(r"=(?![a-fA-F0-9]{2})", payload)
            )
            data = quopri.decodestring(payload.encode("ascii"), header=True)
        pieces.append(data.decode(encoding, "strict"))
        pos = m.end()
        if pos == len(value):
            break
        if re.fullmatch(r"\.[a-zA-Z0-9]{1,16}", value[pos:]):
            pieces.append(value[pos:])
            break
        gap = re.compile(r"[ \t]+").match(value, pos)
        validate(gap and gap.end() < len(value))
        pos = gap.end()
    result = "".join(pieces)
    validate(filename_ok(result) and "\ufffd" not in result and "=?" not in result)
    return result


def check_legacy(part, key, header):
    field = {"Content-Disposition": "filename", "Content-Type": "name"}.get(key)
    validate(field and part.get_content_disposition() == "attachment")
    validate(
        all(
            isinstance(d, InvalidHeaderDefect)
            and str(d)
            in {
                "encoded word inside quoted string",
                "missing trailing whitespace after encoded-word",
            }
            for d in header.defects
        )
    )
    params = wire_parameters(part, key)
    found = None
    for name, (quoted, token) in params.items():
        if name == field:
            validate(quoted)
            found = legacy_name(quoted)
        else:
            validate("=?" not in (quoted or token or ""))
    validate(found and found == header.params.get(field))


def check_headers(part):
    for key in ("Content-Disposition", "Content-Type", "Content-Transfer-Encoding"):
        values = part.get_all(key, [])
        validate(len(values) <= 1)
        if not values:
            continue
        header = values[0]
        if header.defects:
            if key != "Content-Transfer-Encoding" and any(
                str(d) == "encoded word inside quoted string" for d in header.defects
            ):
                with mime_errors(NAME):
                    check_legacy(part, key, header)
            else:
                raise Problem(HEADER, 4)
        if key == "Content-Transfer-Encoding":
            continue
        # The mapping alone loses duplicate parameters that differ only by case.
        keys = [k.casefold() for k, _ in part.get_params(header=key, failobj=[])[1:]]
        validate(len(keys) == len(set(keys)))
        attr = "filename" if key == "Content-Disposition" else "name"
        if attr in header.params and part.get_content_disposition() == "attachment":
            with mime_errors(NAME):
                check_segments(wire_parameters(part, key), attr)
                value = header.params[attr]
                # Do not silently strip whitespace, substitute invalid bytes or
                # reinterpret delimiters introduced by a decoder.
                validate(
                    filename_ok(value)
                    and "\ufffd" not in value
                    and value == part.get_param(attr, header=key)
                )


def candidates(raw):
    root = BytesParser(policy=policy.default).parsebytes(raw)
    files = {}
    pending = [(root, 0)]
    count = 0
    while pending:
        part, depth = pending.pop()
        count += 1
        validate(depth <= 16 and count <= 256 and not part.defects)
        with mime_errors(HEADER):
            check_headers(part)
        if part.get_content_maintype() == "message":
            continue
        disposition = part.get_content_disposition()
        if part.is_multipart():
            if disposition is None and not part.get_filename():
                pending.extend(
                    (child, depth + 1) for child in reversed(list(part.iter_parts()))
                )
            continue
        if disposition != "attachment":
            continue
        with mime_errors(NAME):
            name = part.get_filename()
            if name is None:
                continue
            declared = part.get_param("filename", header="Content-Disposition")
            fallback = part.get_param("name", header="Content-Type")
            validate(
                filename_ok(name)
                and all(v is None or v == name for v in (declared, fallback))
            )
        files.setdefault(name, []).append(part)
    return files


def decode(part):
    encoding = str(part.get("Content-Transfer-Encoding", "7bit")).strip().lower()
    validate(encoding in {"base64", "quoted-printable", "8bit", "7bit", "binary"})
    if encoding == "base64":
        raw = part.get_payload().encode("ascii")
        compact = re.sub(rb"[ \t\r\n]", b"", raw)
        data = base64.b64decode(compact, validate=True)
        validate(base64.b64encode(data) == compact)
    else:
        if encoding == "quoted-printable":
            validate(not re.search(r"=(?![0-9A-Fa-f]{2}|\r?\n)", part.get_payload()))
        data = part.get_payload(decode=True)
        validate(isinstance(data, bytes) and (encoding != "7bit" or data.isascii()))
    validate(not part.defects)
    return data


def extract(raw, name):
    with mime_errors(STRUCTURE):
        files = candidates(raw)
        if name is None:
            if len(files) > 100 or sum(len(n) for n in files) > 8192:
                raise Problem(
                    "Слишком большой список вложений. Запросите файл с известным именем.",
                    4,
                )
            return {
                "attachments": [
                    {"name": n, "ambiguous": len(parts) > 1}
                    for n, parts in files.items()
                ]
            }
        found = files.get(name, [])
        if not found:
            raise Problem("Вложение с точным именем не найдено.", 4)
        if len(found) > 1:
            raise Problem("Несколько вложений с таким именем. Файл не сохранён.", 4)
        with mime_errors(CONTENT):
            return decode(found[0])


def load(profile, account, parts):
    with mailbox(profile) as client:
        row, _ = history.selected_metadata(client, profile, account, parts)
        raw, size, _ = history.peek(client, parts[2], "", row["size"])
        history.expect(size == row["size"])
    return raw


def run(profile, args):
    require(can_attach(profile), "Нужны разрешения истории и скачивания вложений.")
    history.authorized_folders(profile)
    parts = history.resolve(profile, args.account, args.id)
    if args.list:
        require(args.out is None, "Для списка укажите только --list без пути.")
        return extract(load(profile, args.account, parts), None)
    require(args.out is not None, "Для сохранения нужны --name и --out.")
    require(filename_ok(args.name), "Укажите точное имя вложения без пути.")
    try:
        destination(args.out)
    except OSError:
        raise Problem(PATH_ERROR, 1) from None
    data = extract(load(profile, args.account, parts), args.name)
    try:
        publish(args.out, data)
    except FileExistsError:
        raise Problem(EXISTS) from None
    except OSError:
        raise Problem(
            "Не удалось сохранить файл. Проверьте путь, место и права.", 1
        ) from None
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
