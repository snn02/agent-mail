import ctypes
import ssl
from ctypes import wintypes
from .settings import Problem


class Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def password_from_windows(target, account):
    ptr = ctypes.POINTER(Credential)()
    lib = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
    lib.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(Credential)),
    ]
    lib.CredReadW.restype = wintypes.BOOL
    lib.CredFree.restype = None
    lib.CredFree.argtypes = [ctypes.c_void_p]
    if not lib.CredReadW(target, 1, 0, ctypes.byref(ptr)):
        raise Problem(
            "Учётные данные не найдены в диспетчере учётных данных Windows", 3
        )
    try:
        credential = ptr.contents
        if (credential.UserName or "").casefold() != account.casefold():
            raise Problem(
                "Имя пользователя в учётных данных не совпадает с настройками", 3
            )
        if not credential.CredentialBlobSize:
            raise Problem("Пустая запись Windows.", 3)
        return (
            ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
            .decode("utf-16-le")
            .rstrip("\x00")
        )
    finally:
        if ptr.contents.CredentialBlobSize:
            ctypes.memset(
                ptr.contents.CredentialBlob, 0, ptr.contents.CredentialBlobSize
            )
        lib.CredFree(ptr)


def tls_context():
    # Ignore SSLKEYLOGFILE even when inherited from a debugging session.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_default_certs()
    return context
