import argparse
import ctypes
import ctypes.wintypes as w
import struct
import threading
import time
import tkinter as tk
import psutil

from scan_mem import open_ldplayer, iter_guest_chunks, read_mem

u32 = ctypes.windll.user32

# Arena coordinate bounds in Clash Royale (18x32 tiles, 1 tile = 1000 units)
ARENA_W = 18000
ARENA_H = 32000

# Approximate viewport fractions of the playable arena inside Clash Royale's 9:16 screen
# (Y=32000 is top of arena, Y=0 is bottom of arena)
VIEW_X0 = 0.055
VIEW_X1 = 0.945
VIEW_Y_TOP = 0.085     # Y = 32000
VIEW_Y_BOT = 0.785     # Y = 0


def find_ldplayer_rect():
    """Find the largest visible window belonging to dnplayer.exe / Ld9BoxHeadless.exe."""
    pids = {
        p.pid for p in psutil.process_iter(["pid", "name"])
        if any(k in (p.info["name"] or "") for k in ("dnplayer", "Ld9"))
    }
    best = None
    GW_HWNDNEXT = 2
    hwnd = u32.GetTopWindow(0)
    while hwnd:
        if u32.IsWindowVisible(hwnd):
            pid = w.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids:
                r = w.RECT()
                u32.GetWindowRect(hwnd, ctypes.byref(r))
                area = (r.right - r.left) * (r.bottom - r.top)
                if area > 40000 and (best is None or area > best[0]):
                    best = (area, hwnd, (r.left, r.top, r.right, r.bottom))
        hwnd = u32.GetWindow(hwnd, GW_HWNDNEXT)
    return best[2] if best else None


class CRMemoryReader:
    def __init__(self):
        self.pid, self.h = open_ldplayer()
        self.vptr = None
        self.active_chunks = []  # 2MB chunks known to contain heap / entities
        self.all_chunks = []
        self.entities = {}       # host_addr -> (gid, team, x, y)
        self.lock = threading.Lock()
        self.running = True

    def discover_vptr(self):
        """Auto-discover LogicCharacter vptr using Princess Tower anchor (3500,6500) or (14500,6500)."""
        self.all_chunks = [c for c in iter_guest_chunks(self.h) if c[1] == 2 * 1024 * 1024]
        p_left = struct.pack("<ii", 3500, 6500)
        p_right = struct.pack("<ii", 14500, 6500)
        candidates = {}

        for base, size in self.all_chunks:
            data = read_mem(self.h, base, size)
            if not data:
                continue
            for pat in (p_left, p_right):
                pos = 0
                while True:
                    idx = data.find(pat, pos)
                    if idx == -1:
                        break
                    obj_off = idx - 0x7C
                    if obj_off >= 0 and obj_off % 8 == 0 and obj_off + 0x90 <= len(data):
                        vptr, gid = struct.unpack_from("<QI", data, obj_off)
                        team = struct.unpack_from("<i", data, obj_off + 0x78)[0]
                        if 0x700000000000 <= vptr <= 0x7fffffffffff and 5000000 <= gid <= 5000020 and team in (0, 1):
                            candidates[vptr] = candidates.get(vptr, 0) + 1
                    pos = idx + 4

        if candidates:
            self.vptr = max(candidates, key=candidates.get)
            return self.vptr
        return None

    def scan_chunks(self, chunks):
        if not self.vptr:
            return {}
        needle = struct.pack("<Q", self.vptr)
        found = {}
        hit_chunks = set()
        for base, size in chunks:
            data = read_mem(self.h, base, size)
            if not data:
                continue
            pos = 0
            while True:
                idx = data.find(needle, pos)
                if idx == -1:
                    break
                if idx % 8 == 0 and idx + 0x90 <= len(data):
                    gid = struct.unpack_from("<I", data, idx + 8)[0]
                    team, x, y = struct.unpack_from("<iii", data, idx + 0x78)
                    if 5000000 <= gid <= 5050000 and team in (0, 1) and 0 < x < ARENA_W and 0 < y < ARENA_H:
                        found[base + idx] = (gid, team, x, y)
                        hit_chunks.add((base, size))
                pos = idx + 8
        return found, list(hit_chunks)

    def poll_known_fast(self):
        """Read only already-known entity addresses (~0.2 ms total)."""
        with self.lock:
            addrs = list(self.entities.keys())
        updated = {}
        for addr in addrs:
            data = read_mem(self.h, addr, 0x90)
            if len(data) < 0x90:
                continue
            vptr, gid = struct.unpack_from("<QI", data, 0)
            team, x, y = struct.unpack_from("<iii", data, 0x78)
            if vptr == self.vptr and 5000000 <= gid <= 5050000 and team in (0, 1) and 0 < x < ARENA_W and 0 < y < ARENA_H:
                updated[addr] = (gid, team, x, y)
        with self.lock:
            for k, v in updated.items():
                self.entities[k] = v
        return list(updated.values())

    def background_discover_loop(self):
        """Periodically scan all 2MB chunks for newly spawned units."""
        while self.running:
            chunks = [c for c in iter_guest_chunks(self.h) if c[1] == 2 * 1024 * 1024]
            found, hit_chunks = self.scan_chunks(chunks)
            with self.lock:
                self.entities = found
                self.active_chunks = hit_chunks
            time.sleep(0.5)


def arena_to_screen(x, y, width, height):
    nx = x / ARENA_W
    ny = 1.0 - (y / ARENA_H)  # invert Y: 32000 is top, 0 is bottom
    px = (VIEW_X0 + nx * (VIEW_X1 - VIEW_X0)) * width
    py = (VIEW_Y_TOP + ny * (VIEW_Y_BOT - VIEW_Y_TOP)) * height
    return px, py


def run_overlay(reader, rect):
    left, top, right, bottom = rect
    # LDPlayer top title bar (~36px) and right toolbar (~40px)
    win_l = left + 2
    win_t = top + 36
    win_w = max(200, (right - left) - 42)
    win_h = max(300, (bottom - top) - 38)

    root = tk.Tk()
    root.title("CR Memory Overlay")
    root.geometry(f"{win_w}x{win_h}+{win_l}+{win_t}")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    TRANSPARENT_COLOR = "#010101"
    root.config(bg=TRANSPARENT_COLOR)
    root.attributes("-transparentcolor", TRANSPARENT_COLOR)

    # Make window click-through (WS_EX_LAYERED | WS_EX_TRANSPARENT)
    hwnd = u32.GetParent(root.winfo_id())
    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x80000
    WS_EX_TRANSPARENT = 0x20
    style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    u32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT)

    canvas = tk.Canvas(root, width=win_w, height=win_h, bg=TRANSPARENT_COLOR, highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    def tick():
        ents = reader.poll_known_fast()
        canvas.delete("all")
        # Draw arena border
        ax0, ay0 = arena_to_screen(0, ARENA_H, win_w, win_h)
        ax1, ay1 = arena_to_screen(ARENA_W, 0, win_w, win_h)
        canvas.create_rectangle(ax0, ay0, ax1, ay1, outline="#00ff88", width=1, dash=(4, 4))

        for gid, team, x, y in ents:
            px, py = arena_to_screen(x, y, win_w, win_h)
            color = "#3399ff" if team == 0 else "#ff3344"
            r = 16 if gid <= 5000006 else 11
            canvas.create_oval(px - r, py - r, px + r, py + r, outline=color, width=2)
            canvas.create_text(px, py - r - 8, text=f"{gid % 1000}", fill=color, font=("Consolas", 8, "bold"))

        canvas.create_text(10, 10, anchor="nw", text=f"Entities: {len(ents)}", fill="#00ff88", font=("Consolas", 10, "bold"))
        root.after(33, tick)

    root.after(33, tick)
    try:
        root.mainloop()
    finally:
        reader.running = False


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", action="store_true", help="Print entities to console instead of GUI overlay")
    ap.add_argument("--rect", help="Manual L,T,R,B window rect if auto-detect fails")
    args = ap.parse_args()

    reader = CRMemoryReader()
    print(f"Attached to Ld9BoxHeadless PID={reader.pid}, discovering LogicCharacter vptr...")
    vptr = reader.discover_vptr()
    if not vptr:
        print("Tower anchor not found (make sure a match/Training Camp is running).")
        raise SystemExit(1)
    print(f"Discovered LogicCharacter vptr = 0x{vptr:016x}")

    found, hit_chunks = reader.scan_chunks(reader.all_chunks)
    reader.entities = found
    reader.active_chunks = hit_chunks

    t = threading.Thread(target=reader.background_discover_loop, daemon=True)
    t.start()

    if args.cli:
        for _ in range(3):
            ents = reader.poll_known_fast()
            print(f"--- Active entities: {len(ents)} ---")
            for gid, team, x, y in sorted(ents):
                side = "BLUE" if team == 0 else "RED "
                print(f"  [{side}] gid={gid} pos=({x:5d}, {y:5d})")
            time.sleep(1.0)
        reader.running = False
    else:
        if args.rect:
            rect = tuple(int(v) for v in args.rect.split(","))
        else:
            rect = find_ldplayer_rect() or (100, 50, 640, 1010)
        print(f"Starting transparent overlay on rect={rect}")
        run_overlay(reader, rect)
