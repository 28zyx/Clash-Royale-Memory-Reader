import struct
import time
from detector import DetectorEngine

det = DetectorEngine()
det.running = True
det._open_process()
vp = det._discover_vptr()
print("vptr_char:", hex(vp) if vp else None)
if not vp:
    raise SystemExit(0)

ents, hps, _ = det._scan_chunks_simd(det._iter_2mb_chunks())
kings = [(a, e) for a, e in ents.items() if e["is_king"]]
troops = [(a, e) for a, e in ents.items() if e["kind"] == "troop" and not e["is_tower"]]
print(f"kings={len(kings)}, troops={len(troops)}")

for addr, e in kings:
    d1 = det._read(addr, 0x600)
    q_sz = struct.unpack_from("<I", d1, 0x228)[0]
    if q_sz == 4:
        print(f"MY KING @ 0x{addr:012x} (team={e['team']}) — diffing 1.2s...")
        time.sleep(1.2)
        d2 = det._read(addr, 0x600)
        for off in range(0x100, 0x600, 4):
            i1, = struct.unpack_from("<i", d1, off)
            i2, = struct.unpack_from("<i", d2, off)
            if i1 != i2:
                f1, = struct.unpack_from("<f", d1, off)
                f2, = struct.unpack_from("<f", d2, off)
                print(f"  +0x{off:03x}: int {i1} -> {i2} ({i2-i1:+d}) | float {f1:.3f} -> {f2:.3f}")
        break

if troops:
    taddr, te = troops[0]
    raw = det._read(taddr, 0x200)
    print(f"=== TROOP gid={te['gid']} pos=({te['raw_x']},{te['raw_y']}) @ 0x{taddr:012x} ===")
    for off in range(0x70, 0x1A0, 16):
        i0, i1, i2, i3 = struct.unpack_from("<4i", raw, off)
        print(f"  +0x{off:03x}: ({i0}, {i1}, {i2}, {i3})")
