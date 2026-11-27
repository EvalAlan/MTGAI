"""Read your card collection straight from the running MTG Arena process (read-only).

Arena stopped writing the collection to Player.log, so this follows the Mono runtime's own
structures in the game's memory, the way Scry 2's reader does (a Python port of its MIT-licensed
walker, github.com/ShawnMcCool/scry-2, native/scry2_collection_reader):

  mono-2.0-bdwgc.dll export mono_get_root_domain -> MonoDomain
  -> assemblies -> images -> class "PAPA" -> static _instance
  -> <InventoryManager>k__BackingField -> InventoryServiceWrapper -> <Cards>k__BackingField
  -> Dictionary<int,int> (grpId -> copies)

Only process_vm_readv is used: nothing is written to the game and nothing is injected. Wine lets
same-user processes read its memory. Struct offsets are those Scry 2 verified for Arena's Unity
Mono build; if a future Arena update moves them the read fails cleanly and MTGAI falls back
to Scry 2's snapshot (when installed) or no collection."""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import struct

# MonoOffsets::mtga_default() from Scry 2 (verified against Arena's mono-2.0-bdwgc.dll).
CLASS_FIELDS = 0x98
CLASS_RUNTIME_INFO = 0xD0
CLASS_DEF_FIELD_COUNT = 0x100
CLASS_VTABLE_SIZE = 0x5C
CLASS_NAME = 0x48
CLASS_PARENT = 0x30
CLASS_DEF_NEXT_CACHE = 0x108
CLASS_BLOB = 0x110
FIELD_SIZE = 32  # MonoClassField: type, name, parent, offset
DOMAIN_ID = 0x94
DOMAIN_ASSEMBLIES = 0xA0
RTI_DOMAIN_VTABLES = 0x08
VTABLE_SLOTS = 0x48
ASSEMBLY_NAME = 0x10
ASSEMBLY_IMAGE = 0x60
IMAGE_CLASS_CACHE = 0x4D0
HASH_SIZE = 0x18
HASH_TABLE = 0x20
ARRAY_LEN = 0x18
ARRAY_DATA = 0x20
FIELD_ATTR_STATIC = 0x10
MAX_ENTRIES = 200_000


class ReadError(Exception):
    pass


class _IOVec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]


_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
_libc.process_vm_readv.argtypes = [ctypes.c_int, ctypes.POINTER(_IOVec), ctypes.c_ulong,
                                   ctypes.POINTER(_IOVec), ctypes.c_ulong, ctypes.c_ulong]
_libc.process_vm_readv.restype = ctypes.c_ssize_t


def find_mtga_pid() -> int | None:
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/comm") as fh:
                if fh.read().strip() == "MTGA.exe":
                    return int(d)
        except OSError:
            continue
    return None


class Mem:
    def __init__(self, pid: int):
        self.pid = pid

    def read(self, addr: int, n: int) -> bytes:
        if not addr or n <= 0:
            raise ReadError(f"bad read {addr:#x}+{n}")
        buf = ctypes.create_string_buffer(n)
        local = _IOVec(ctypes.cast(buf, ctypes.c_void_p), n)
        remote = _IOVec(ctypes.c_void_p(addr), n)
        got = _libc.process_vm_readv(self.pid, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0)
        if got != n:
            raise ReadError(f"read {addr:#x}+{n} failed (errno {ctypes.get_errno()})")
        return buf.raw

    def u64(self, addr): return struct.unpack("<Q", self.read(addr, 8))[0]
    def i32(self, addr): return struct.unpack("<i", self.read(addr, 4))[0]
    def u32(self, addr): return struct.unpack("<I", self.read(addr, 4))[0]
    def u16(self, addr): return struct.unpack("<H", self.read(addr, 2))[0]

    def cstr(self, addr, n=256) -> str:
        if not addr:
            return ""
        try:
            b = self.read(addr, n)
        except ReadError:
            b = self.read(addr, 64)
        return b.split(b"\0", 1)[0].decode("utf-8", "replace")


def mono_base(pid: int) -> int | None:
    with open(f"/proc/{pid}/maps") as fh:
        starts = [int(line.split("-", 1)[0], 16) for line in fh if "mono-2.0-bdwgc.dll" in line.lower()]
    return min(starts) if starts else None


def export_rva(m: Mem, base: int, symbol: str) -> int | None:
    """Look up an exported function in a PE32+ image mapped at base."""
    pe = m.i32(base + 0x3C)
    if m.read(base + pe, 4) != b"PE\0\0":
        return None
    opt = base + pe + 24
    if m.u16(opt) != 0x20B:  # PE32+
        return None
    exp_rva, exp_size = struct.unpack("<II", m.read(opt + 112, 8))
    if not exp_rva:
        return None
    d = m.read(base + exp_rva, 40)
    n_names, funcs, names, ords = struct.unpack("<I", d[24:28])[0], *struct.unpack("<III", d[28:40])
    target = symbol.encode()
    name_ptrs = struct.unpack(f"<{n_names}I", m.read(base + names, 4 * n_names))
    for i, rva in enumerate(name_ptrs):
        if m.read(base + rva, len(target) + 1) == target + b"\0":
            ordinal = struct.unpack("<H", m.read(base + ords + 2 * i, 2))[0]
            return struct.unpack("<I", m.read(base + funcs + 4 * ordinal, 4))[0]
    return None


class Walker:
    def __init__(self, m: Mem):
        self.m = m

    def root_domain(self, base: int) -> int:
        rva = export_rva(self.m, base, "mono_get_root_domain")
        if rva is None:
            raise ReadError("mono_get_root_domain not exported")
        fn = base + rva
        body = self.m.read(fn, 8)
        if body[:3] != b"\x48\x8b\x05" or body[7] != 0xC3:  # mov rax, [rip+disp32]; ret
            raise ReadError("unexpected mono_get_root_domain prologue")
        disp = struct.unpack("<i", body[3:7])[0]
        dom = self.m.u64(fn + 7 + disp)
        if not dom:
            raise ReadError("root domain not initialised yet")
        return dom

    def images(self, domain: int):
        node = self.m.u64(domain + DOMAIN_ASSEMBLIES)
        for _ in range(1000):
            if not node:
                return
            asm, nxt = struct.unpack("<QQ", self.m.read(node, 16))
            if asm:
                img = self.m.u64(asm + ASSEMBLY_IMAGE)
                if img:
                    yield self.m.cstr(self.m.u64(asm + ASSEMBLY_NAME)), img
            node = nxt

    def find_class(self, images, name: str) -> int | None:
        for _, img in images:
            cache = img + IMAGE_CLASS_CACHE
            size = self.m.i32(cache + HASH_SIZE)
            table = self.m.u64(cache + HASH_TABLE)
            if not 0 < size < 1 << 20 or not table:
                continue
            heads = struct.unpack(f"<{size}Q", self.m.read(table, 8 * size))
            for node in heads:
                hops = 0
                while node and hops < 10000:
                    hops += 1
                    if self.m.cstr(self.m.u64(node + CLASS_NAME), 128) == name:
                        return node
                    node = self.m.u64(node + CLASS_DEF_NEXT_CACHE)
        return None

    def field(self, klass: int, name: str, chain: bool = False):
        """(offset, is_static) of a field, also matching C# auto-property backing fields."""
        trimmed = name.lstrip("_")
        backing = f"<{trimmed[:1].upper()}{trimmed[1:]}>k__BackingField" if trimmed else None
        for _ in range(7 if chain else 1):
            if not klass:
                return None
            blob = self.m.read(klass, CLASS_BLOB)
            fields = struct.unpack_from("<Q", blob, CLASS_FIELDS)[0]
            count = struct.unpack_from("<I", blob, CLASS_DEF_FIELD_COUNT)[0]
            hit = None
            if fields and count < 5000:
                raw = self.m.read(fields, FIELD_SIZE * count) if count else b""
                for i in range(count):
                    ftype, fname, _, foff = struct.unpack_from("<QQQi", raw, i * FIELD_SIZE)
                    nm = self.m.cstr(fname, 128) if fname else ""
                    if nm == name or nm == backing:
                        attrs = self.m.u32(ftype + 8) if ftype else 0
                        res = (foff, bool(attrs & FIELD_ATTR_STATIC))
                        if nm == name:
                            return res
                        hit = hit or res
            if hit:
                return hit
            klass = struct.unpack_from("<Q", blob, CLASS_PARENT)[0]
        return None

    def obj_class(self, obj: int) -> int:
        return self.m.u64(self.m.u64(obj))  # object -> MonoVTable -> MonoClass

    def ptr_field(self, obj: int, name: str, chain: bool = True) -> int:
        f = self.field(self.obj_class(obj), name, chain)
        if not f or f[1] or f[0] < 0:
            raise ReadError(f"field {name} not found")
        p = self.m.u64(obj + f[0])
        if not p:
            raise ReadError(f"field {name} is null")
        return p

    def static_ptr(self, klass: int, domain: int, name: str) -> int:
        f = self.field(klass, name)
        if not f or not f[1]:
            raise ReadError(f"static {name} not found")
        rti = self.m.u64(klass + CLASS_RUNTIME_INFO)
        did = self.m.i32(domain + DOMAIN_ID)
        if not rti or did < 0 or did > self.m.u16(rti):
            raise ReadError("class not initialised in this domain")
        vt = self.m.u64(rti + RTI_DOMAIN_VTABLES + 8 * did)
        size = self.m.i32(klass + CLASS_VTABLE_SIZE)
        storage = self.m.u64(vt + VTABLE_SLOTS + 8 * size)
        p = self.m.u64(storage + f[0])
        if not p:
            raise ReadError(f"{name} is null (still loading?)")
        return p

    def int_int_dict(self, d: int, dict_class: int) -> dict[int, int]:
        entries_f = self.field(dict_class, "_entries")
        count_f = self.field(dict_class, "_count")
        if not entries_f or not count_f:
            raise ReadError("Dictionary layout not recognised")
        arr = self.m.u64(d + entries_f[0])
        count = self.m.i32(d + count_f[0])
        cap = self.m.u64(arr + ARRAY_LEN)
        n = min(max(count, 0), cap, MAX_ENTRIES)
        raw = self.m.read(arr + ARRAY_DATA, 16 * n) if n else b""
        out = {}
        for i in range(n):
            h, _, key, val = struct.unpack_from("<iiii", raw, 16 * i)
            if h == (key & 0x7FFFFFFF) and val > 0:  # used slots only
                out[key] = val
        return out


def read_collection(pid: int | None = None) -> dict:
    """{"cards": {grpId: count}, "pid": ...}. Raises ReadError with a reason when it can't."""
    pid = pid or find_mtga_pid()
    if not pid:
        raise ReadError("MTG Arena isn't running")
    base = mono_base(pid)
    if not base:
        raise ReadError("Mono runtime not loaded yet")
    w = Walker(Mem(pid))
    try:
        dom = w.root_domain(base)
        imgs = list(w.images(dom))
        papa = w.find_class(imgs, "PAPA")
        dict_cls = w.find_class(imgs, "Dictionary`2")
        if not papa or not dict_cls:
            raise ReadError("Arena classes not found (still starting?)")
        inst = w.static_ptr(papa, dom, "_instance")
        inv_mgr = w.ptr_field(inst, "InventoryManager")
        wrapper = None
        for nm in ("InventoryServiceWrapper", "_inventoryServiceWrapper"):
            try:
                wrapper = w.ptr_field(inv_mgr, nm)
                break
            except ReadError:
                continue
        if wrapper is None:
            raise ReadError("inventory service not found")
        cards = w.int_int_dict(w.ptr_field(wrapper, "Cards"), dict_cls)
    except (ReadError, struct.error, OSError) as e:
        raise ReadError(str(e)) from None
    if not cards:
        raise ReadError("collection is empty (not logged in yet?)")
    return {"cards": cards, "pid": pid}


def _open(pid: int | None):
    pid = pid or find_mtga_pid()
    if not pid:
        raise ReadError("MTG Arena isn't running")
    base = mono_base(pid)
    if not base:
        raise ReadError("Mono runtime not loaded yet")
    w = Walker(Mem(pid))
    dom = w.root_domain(base)
    imgs = list(w.images(dom))
    papa = w.find_class(imgs, "PAPA")
    if not papa:
        raise ReadError("Arena classes not found (still starting?)")
    return pid, w, w.static_ptr(papa, dom, "_instance")


def read_mastery(pid: int | None = None) -> dict:
    """Current set-mastery track: {"track", "level", "xp", "xp_needed", "max_level", "expires"}.
    Path: PAPA._instance.MasteryPassProvider._strategy._currentBpTrack (a ProgressionTrack)."""
    try:
        pid, w, inst = _open(pid)

        def num(obj, name, fmt="<i"):
            f = w.field(w.obj_class(obj), name, True)
            if not f or f[1]:
                raise ReadError(f"field {name} not found")
            return struct.unpack(fmt, w.m.read(obj + f[0], struct.calcsize(fmt)))[0]

        track = w.ptr_field(w.ptr_field(w.ptr_field(inst, "MasteryPassProvider"), "_strategy"), "_currentBpTrack")
        name_p = w.ptr_field(track, "Name")
        n = w.m.i32(name_p + 0x10)  # System.String: length, then UTF-16 chars
        name = w.m.read(name_p + 0x14, 2 * min(max(n, 0), 128)).decode("utf-16le", "replace")
        level, idx = num(track, "CurrentLevel"), num(track, "CurrentLevelIndex")
        max_idx = num(track, "MaxLevelIndex")
        ticks = num(track, "ExpirationTime", "<Q") & 0x3FFFFFFFFFFFFFFF  # DateTime: low 62 bits are ticks
        levels = w.ptr_field(track, "Levels")
        # List<T>: generic instances don't carry field definitions; Mono's layout is _items +0x10, _size +0x18.
        items_f, size_f = w.field(w.obj_class(levels), "_items"), w.field(w.obj_class(levels), "_size")
        items = w.m.u64(levels + (items_f[0] if items_f else 0x10))
        size = w.m.i32(levels + (size_f[0] if size_f else 0x18))
        if not 0 < size <= 1000 or w.m.u64(items + ARRAY_LEN) < size:
            raise ReadError("mastery level list not recognised")
        xp = need = None
        if 0 <= idx < size:
            el = w.m.u64(items + ARRAY_DATA + 8 * idx)
            xp = num(el, "EXPProgressIfIsCurrent")
            need = num(w.ptr_field(el, "ServerLevel"), "xpToComplete")
    except (ReadError, struct.error, OSError, TypeError) as e:
        raise ReadError(str(e)) from None
    if not name or level <= 0:
        raise ReadError("mastery track not loaded yet")
    expires = None
    if ticks:
        import datetime as _dt
        expires = (_dt.datetime(1, 1, 1) + _dt.timedelta(microseconds=ticks // 10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"track": name, "level": level, "xp": xp, "xp_needed": need, "max_level": max_idx, "expires": expires,
            "pid": pid}


if __name__ == "__main__":
    import time
    t = time.time()
    c = read_collection()
    print(f"{len(c['cards'])} unique cards, {sum(c['cards'].values())} copies in {time.time() - t:.2f}s")
    print(read_mastery())
