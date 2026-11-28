import struct
from scan_mem import open_ldplayer, iter_guest_chunks, read_mem

pid, h = open_ldplayer()
chunks_2mb = [c for c in iter_guest_chunks(h) if c[1] == 2 * 1024 * 1024]

VPTR_HP = 0x76386d0c63a0
needle = struct.pack("<Q", VPTR_HP)

hits = []
for base, size in chunks_2mb:
    data = read_mem(h, base, size)
    if not data:
        continue
    pos = 0
    while True:
        idx = data.find(needle, pos)
        if idx == -1:
            break
        if idx % 8 == 0 and idx + 64 <= len(data):
            # Read fields of LogicHitpointComponent
            # +0x00: vptr (8)
            # +0x08: parent ptr? (8)
            # +0x10: hp? (4), max_hp? (4)
            # +0x18: ...
            fields = struct.unpack_from("<QQ8i", data, idx)
            parent = fields[1]
            ints = fields[2:]
            # Check if parent looks like a user-space guest ptr (0x7638...)
            if 0x700000000000 <= parent <= 0x7fffffffffff:
                hits.append((base + idx, parent, ints, data[max(0, idx-64):idx+64]))
        pos = idx + 8

print(f"Total LogicHitpointComponent hits (with valid parent ptr): {len(hits)}")
for addr, parent, ints, ctx in hits[:30]:
    print(f"  host=0x{addr:012x}  parent_gva=0x{parent:012x}  ints={ints}")
