import struct
import time
from detector import DetectorEngine
from guest_resolver import GuestNameResolver

det = DetectorEngine()
det.running = True
det._open_process()
vp = det._discover_vptr() or 0x76386d3e75b8
det._set_vptrs(vp)
print("vptr_char:", hex(vp))

ents, hps, _ = det._scan_chunks_simd(det._iter_2mb_chunks())
kings = [(a, e) for a, e in ents.items() if e["is_king"]]
troops = [(a, e) for a, e in ents.items() if e["kind"] == "troop" and not e["is_tower"]]
print(f"kings={len(kings)}, troops={len(troops)}")

r = GuestNameResolver()

# 1. Diff BOTH KingTowers simultaneously over 1.2s
k_d1 = [(a, e, det._read(a, 0x600)) for a, e in kings]
t_d1 = [(a, e, det._read(a, 0x280)) for a, e in troops[:4]]
time.sleep(1.2)
k_d2 = [(a, e, det._read(a, 0x600)) for a, e in kings]
t_d2 = [(a, e, det._read(a, 0x280)) for a, e in troops[:4]]

for (addr, e, d1), (_, _, d2) in zip(k_d1, k_d2):
    q_cap, q_sz = struct.unpack_from("<II", d1, 0x228)
    tag = "MY KING" if q_sz == 4 else "ENEMY KING"
    print(f"\n=== {tag} gid={e['gid']} team={e['team']} @ host 0x{addr:012x} ===")
    diffs = []
    for off in range(0x100, 0x600, 4):
        i1, = struct.unpack_from("<i", d1, off)
        i2, = struct.unpack_from("<i", d2, off)
        if i1 != i2:
            f1, = struct.unpack_from("<f", d1, off)
            f2, = struct.unpack_from("<f", d2, off)
            diffs.append((off, i1, i2, f1, f2))
    print(f"  Changed fields over 1.2s: {len(diffs)}")
    for off, i1, i2, f1, f2 in diffs[:25]:
        print(f"    +0x{off:03x}: int {i1} -> {i2} ({i2-i1:+d}) | float {f1:.3f} -> {f2:.3f}")

    if q_sz == 4:
        # Read 8 LogicCard objects from +0x2E8!
        cards_ptr, c_cap, c_sz = struct.unpack_from("<QII", d1, 0x2E8)
        deck_gids = struct.unpack_from("<8I", d1, 0x288)
        print(f"  +0x2E8 cards_ptr=0x{cards_ptr:x} cap={c_cap} sz={c_sz}")
        print(f"  +0x2A8..+0x2E8 ints: {struct.unpack_from('<16i', d1, 0x2A8)}")
        if 0x700000000000 <= cards_ptr <= 0x7fffffffffff:
            craw = r._read_guest(cards_ptr)
            if len(craw) >= 64:
                cptrs = struct.unpack_from("<8Q", craw, 0)
                for i, cp in enumerate(cptrs):
                    if 0x700000000000 <= cp <= 0x7fffffffffff:
                        obj = r._read_guest(cp)
                        ints = struct.unpack_from("<16i", obj, 0) if len(obj) >= 64 else ()
                        print(f"    Card[{i}] gid={deck_gids[i]} @ 0x{cp:x} ints={ints[:12]}")

print("\n=== TROOP 1.2s MICRO DIFFS ===")
for (addr, e, d1), (_, _, d2) in zip(t_d1, t_d2):
    diffs = []
    for off in range(0, 0x280, 4):
        i1, = struct.unpack_from("<i", d1, off)
        i2, = struct.unpack_from("<i", d2, off)
        if i1 != i2 and off not in (0x7C, 0x80, 0x84, 0x88, 0x128):
            diffs.append((hex(off), i1, i2))
    print(f"  TROOP gid={e['gid']} ({e['name']}): {diffs[:15]}")
