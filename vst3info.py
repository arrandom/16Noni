"""Reads a VST3 plug-in's class information (name, vendor, category such as "Fx|Reverb")
from its factory, the way DAWs scan plug-ins: the DLL is loaded but no plug-in is created.
Run in a separate process (see scan_worker) so a misbehaving plug-in can't take 16Nøni down."""
import ctypes
import json
import os
import sys


class PFactoryInfo(ctypes.Structure):
    _fields_ = [("vendor", ctypes.c_char * 64), ("url", ctypes.c_char * 256), ("email", ctypes.c_char * 128),
                ("flags", ctypes.c_int32)]


class PClassInfo(ctypes.Structure):
    _fields_ = [("cid", ctypes.c_char * 16), ("cardinality", ctypes.c_int32), ("category", ctypes.c_char * 32),
                ("name", ctypes.c_char * 64)]


class PClassInfo2(ctypes.Structure):
    _fields_ = [("cid", ctypes.c_char * 16), ("cardinality", ctypes.c_int32), ("category", ctypes.c_char * 32),
                ("name", ctypes.c_char * 64), ("classFlags", ctypes.c_uint32), ("subCategories", ctypes.c_char * 128),
                ("vendor", ctypes.c_char * 64), ("version", ctypes.c_char * 64), ("sdkVersion", ctypes.c_char * 64)]


def _uid(l1, l2, l3, l4):
    """VST3 TUID in the COM-compatible byte order used on Windows."""
    if sys.platform == "win32":
        b = [l1 & 0xFF, (l1 >> 8) & 0xFF, (l1 >> 16) & 0xFF, (l1 >> 24) & 0xFF,
             (l2 >> 16) & 0xFF, (l2 >> 24) & 0xFF, l2 & 0xFF, (l2 >> 8) & 0xFF]
    else:
        b = [(l1 >> s) & 0xFF for s in (24, 16, 8, 0)] + [(l2 >> s) & 0xFF for s in (24, 16, 8, 0)]
    b += [(l3 >> s) & 0xFF for s in (24, 16, 8, 0)] + [(l4 >> s) & 0xFF for s in (24, 16, 8, 0)]
    return bytes(b)


IID_IPluginFactory2 = _uid(0x0007B650, 0xF24B4C0B, 0xA464EDB9, 0xF00B2ABB)


def _s(b):
    return b.split(b"\x00")[0].decode("utf-8", "replace").strip()


def read_factory(binary):
    """-> dict(vendor, classes=[dict(name, category, sub, vendor)])"""
    loader = ctypes.WinDLL if sys.platform == "win32" else ctypes.CDLL
    lib = loader(binary)
    try:
        init = getattr(lib, "InitDll", None)
        if init is not None:
            init.restype = ctypes.c_bool
            init()
    except Exception:
        pass
    get = lib.GetPluginFactory
    get.restype = ctypes.c_void_p
    f = get()
    if not f:
        raise RuntimeError("no factory")
    vt = ctypes.cast(ctypes.c_void_p.from_address(f).value, ctypes.POINTER(ctypes.c_void_p))
    FN = ctypes.WINFUNCTYPE if sys.platform == "win32" else ctypes.CFUNCTYPE
    query = FN(ctypes.c_int32, ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p))(vt[0])
    release = FN(ctypes.c_uint32, ctypes.c_void_p)(vt[2])
    get_finfo = FN(ctypes.c_int32, ctypes.c_void_p, ctypes.POINTER(PFactoryInfo))(vt[3])
    count = FN(ctypes.c_int32, ctypes.c_void_p)(vt[4])
    get_info = FN(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.POINTER(PClassInfo))(vt[5])
    out = dict(vendor="", classes=[])
    fi = PFactoryInfo()
    if get_finfo(f, ctypes.byref(fi)) == 0:
        out["vendor"] = _s(fi.vendor)
    f2 = ctypes.c_void_p()
    has2 = query(f, IID_IPluginFactory2, ctypes.byref(f2)) == 0 and f2.value
    get_info2 = None
    if has2:
        vt2 = ctypes.cast(ctypes.c_void_p.from_address(f2.value).value, ctypes.POINTER(ctypes.c_void_p))
        get_info2 = FN(ctypes.c_int32, ctypes.c_void_p, ctypes.c_int32, ctypes.POINTER(PClassInfo2))(vt2[7])
    for i in range(count(f)):
        c = dict(name="", category="", sub="", vendor="")
        if get_info2 is not None:
            ci2 = PClassInfo2()
            if get_info2(f2.value, i, ctypes.byref(ci2)) == 0:
                c.update(name=_s(ci2.name), category=_s(ci2.category), sub=_s(ci2.subCategories), vendor=_s(ci2.vendor))
        if not c["name"]:
            ci = PClassInfo()
            if get_info(f, i, ctypes.byref(ci)) == 0:
                c.update(name=_s(ci.name), category=_s(ci.category))
        out["classes"].append(c)
    if has2:
        release(f2.value)
    release(f)
    return out


def scan_worker(out_file, binaries):
    """Child process: appends one JSON line per plug-in, so the parent knows where a crash happened."""
    with open(out_file, "a", encoding="utf-8") as fo:
        for b in binaries:
            fo.write(json.dumps({"start": b}) + "\n")
            fo.flush()
            try:
                r = read_factory(b)
                fo.write(json.dumps({"bin": b, "ok": r}) + "\n")
            except Exception as e:
                fo.write(json.dumps({"bin": b, "err": str(e)}) + "\n")
            fo.flush()
        fo.write(json.dumps({"end": True}) + "\n")
    # Leave without unloading the plug-in DLLs: some hang in their teardown.
    if sys.platform == "win32":
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        k.TerminateProcess(k.GetCurrentProcess(), 0)
    os._exit(0)
