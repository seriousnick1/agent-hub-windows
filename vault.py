"""Windows DPAPI, current user only. Fail closed if DPAPI is unavailable."""
import ctypes as c
from ctypes import wintypes as w

class Blob(c.Structure):
    _fields_ = [('size', w.DWORD), ('data', c.c_void_p)]

crypt = c.WinDLL("crypt32", use_last_error=True)
kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.LocalFree.argtypes = [c.c_void_p]
kernel.LocalFree.restype = c.c_void_p
for operation in (crypt.CryptProtectData, crypt.CryptUnprotectData):
    operation.argtypes = (c.POINTER(Blob), c.c_void_p, c.POINTER(Blob),
                          c.c_void_p, c.c_void_p, w.DWORD, c.POINTER(Blob))
    operation.restype = w.BOOL


def transform(operation, data, context):
    buf = c.create_string_buffer(data)
    purpose = context.encode("utf8")
    entropy = c.create_string_buffer(purpose)
    result = Blob()
    if not operation(Blob(len(data), c.addressof(buf)), None,
                     Blob(len(purpose), c.addressof(entropy)), None, None, 1, result):
        raise c.WinError(c.get_last_error())
    try:
        return c.string_at(result.data, result.size)
    finally:
        kernel.LocalFree(result.data)


def seal(text, context):
    return transform(crypt.CryptProtectData, text.encode('utf8'), context)


def unseal(data, context):
    return transform(crypt.CryptUnprotectData, data, context).decode('utf8')
