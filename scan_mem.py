import ctypes
import ctypes.wintypes as w
import psutil
import struct

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000

class MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_uint64),
        ("AllocationBase", ctypes.c_uint64),
        ("AllocationProtect", w.DWORD),
        ("PartitionId", w.WORD),
        ("RegionSize", ctypes.c_uint64),
        ("State", w.DWORD),
        ("Protect", w.DWORD),
        ("Type", w.DWORD),
    ]

k32 = ctypes.windll.kernel32
k32.VirtualQueryEx.argtypes = [w.HANDLE, ctypes.c_uint64, ctypes.POINTER(MBI), ctypes.c_size_t]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.ReadProcessMemory.argtypes = [w.HANDLE, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.ReadProcessMemory.restype = w.BOOL

def open_ldplayer():
    procs = [p for p in psutil.process_iter(["pid", "name"]) if "Ld9BoxHeadless" in (p.info["name"] or "")]
    if not procs:
        raise RuntimeError("Ld9BoxHeadless.exe not running")
    pid = procs[0].pid
    h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
    if not h:
        raise ctypes.WinError()
    return pid, h

def iter_guest_chunks(h):
    addr = 0
    mbi = MBI()
    while k32.VirtualQueryEx(h, addr, ctypes.byref(mbi), ctypes.sizeof(mbi)):
        if mbi.State == MEM_COMMIT and mbi.Type == MEM_PRIVATE and mbi.RegionSize >= 4096:
            prot = mbi.Protect & 0xFF
            if prot in (0x02, 0x04, 0x20, 0x40):
                yield mbi.BaseAddress, mbi.RegionSize
        addr = mbi.BaseAddress + mbi.RegionSize

def read_mem(h, addr, size):
    buf = (ctypes.c_char * size)()
    read = ctypes.c_size_t(0)
    if k32.ReadProcessMemory(h, addr, buf, size, ctypes.byref(read)):
        return bytes(buf[:read.value])
    return b""

if __name__ == "__main__":
    pid, h = open_ldplayer()
    chunks = list(iter_guest_chunks(h))
    chunks_2mb = [c for c in chunks if c[1] == 2 * 1024 * 1024]
    print(f"PID={pid}, total private readable chunks={len(chunks)}, 2MB chunks={len(chunks_2mb)} ({len(chunks_2mb)*2} MB)")

    # Search for x86_64 ELF headers at page boundaries in 2MB chunks
    elf_magic = b"\x7fELF\x02\x01\x01\x00"
    elf_hits = []
    for base, size in chunks_2mb:
        data = read_mem(h, base, size)
        if not data:
            continue
        pos = 0
        while True:
            idx = data.find(elf_magic, pos)
            if idx == -1:
                break
            if idx % 4096 == 0 and idx + 64 <= len(data):
                e_type, e_machine = struct.unpack_from("<HH", data, idx + 16)
                if e_machine == 0x3E:  # EM_X86_64
                    elf_hits.append((base + idx, e_type))
            pos = idx + 4096
    print(f"x86_64 ELF headers in 2MB guest chunks: {len(elf_hits)}")
    for addr, etype in elf_hits[:20]:
        print(f"  0x{addr:016x} (e_type={etype})")
