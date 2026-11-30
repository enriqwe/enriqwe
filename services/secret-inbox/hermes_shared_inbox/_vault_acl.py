import ctypes
from ctypes import wintypes

class VaultError(RuntimeError):
    pass

def _security_apis():
    adv = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    adv.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    adv.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(wintypes.DWORD)]
    return adv, kernel

def restrict_directory(path):
    """Replace directory DACL: this user + SYSTEM, inheritable, protected."""
    adv, kernel = _security_apis()
    token = wintypes.HANDLE()
    sid_text = wintypes.LPWSTR()
    descriptor = ctypes.c_void_p()
    try:
        if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
            raise VaultError('Cannot query Windows identity')
        needed = wintypes.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(needed))
        info = ctypes.create_string_buffer(needed.value)
        if not adv.GetTokenInformation(token, 1, info, len(info), ctypes.byref(needed)):
            raise VaultError('Cannot query Windows identity')
        sid_ptr = ctypes.cast(info, ctypes.POINTER(ctypes.c_void_p))[0]
        if not adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_text)):
            raise VaultError('Cannot query Windows identity')
        sddl = 'D:P(A;OICI;FA;;;' + sid_text.value + ')(A;OICI;FA;;;SY)'
        if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
            raise VaultError('Cannot build private directory ACL')
        if not adv.SetFileSecurityW(str(path), 0x80000004, descriptor):
            raise VaultError('Cannot apply private directory ACL')
    finally:
        if token:
            kernel.CloseHandle(token)
        if sid_text:
            kernel.LocalFree(sid_text)
        if descriptor:
            kernel.LocalFree(descriptor)

def directory_sddl(path):
    adv, kernel = _security_apis()
    needed = wintypes.DWORD()
    adv.GetFileSecurityW(str(path), 4, None, 0, ctypes.byref(needed))
    buf = ctypes.create_string_buffer(needed.value)
    text = wintypes.LPWSTR()
    try:
        if not adv.GetFileSecurityW(str(path), 4, buf, len(buf), ctypes.byref(needed)):
            raise VaultError('Cannot read directory ACL')
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(buf, 1, 4, ctypes.byref(text), None):
            raise VaultError('Cannot inspect directory ACL')
        return text.value
    finally:
        if text:
            kernel.LocalFree(text)
