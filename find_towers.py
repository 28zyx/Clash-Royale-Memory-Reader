import struct
from scan_mem import open_ldplayer, iter_guest_chunks, read_mem

pid, h = open_ldplayer()
chunks_2mb = [c for c in iter_guest_chunks(h) if c[1] == 2 * 1024 * 1024]

p1890 = struct.pack("<II", 1890, 1890)
p1750 = struct.pack("<II", 1750, 1750)

hits_1890 = []
hits_1750 = []

for base, size in chunks_2mb:
    data = read_mem(h, base, size)
    if not data:
        continue
    pos = 0
    while True:
        idx = data.find(p1890, pos)
        if idx == -1:
            break
        if idx % 4 == 0:
            hits_1890.append((base + idx, data[max(0, idx-128):idx+128]))
        pos = idx + 4
    pos = 0
    while True:
        idx = data.find(p1750, pos)
        if idx == -1:
            break
        if idx % 4 == 0:
            hits_1750.append((base + idx, data[max(0, idx-128):idx+128]))
        pos = idx + 4

print(f"Hits (1890, 1890): {len(hits_1890)}")
print(f"Hits (1750, 1750): {len(hits_1750)}")

def dump_context(label, hits):
    for addr, ctx in hits[:15]:
        # Check for vptr-like 64-bit values (0x76386b... or 0x76386c... or 0x76386d...)
        qwords = [struct.unpack_from("<Q", ctx, i)[0] for i in range(0, len(ctx) - 7, 8)]
        vptrs = [f"0x{q:x}" for q in qwords if 0x763800000000 <= q <= 0x763900000000]
        dwords = [struct.unpack_from("<i", ctx, i)[0] for i in range(0, len(ctx) - 3, 4)]
        print(f"  {label} @ 0x{addr:016x} | guest_ptrs={len(vptrs)} {vptrs[:3]} | near_ints={dwords[24:40]}")

dump_context("1890", hits_1890)
dump_context("1750", hits_1750)
