import ctypes
import ctypes.wintypes as w
import threading
import tkinter as tk
import psutil

from detector import ARENA_W, ARENA_H

u32 = ctypes.windll.user32

# Playable arena viewport fractions inside LDPlayer client area
VIEW_X0 = 0.055
VIEW_X1 = 0.945
VIEW_Y_TOP = 0.085
VIEW_Y_BOT = 0.785


def find_ldplayer_rect():
    """Return (left, top, right, bottom) of visible LDPlayer window, or None if minimized/missing."""
    pids = {
        p.pid for p in psutil.process_iter(["pid", "name"])
        if any(k in (p.info["name"] or "") for k in ("dnplayer", "Ld9"))
    }
    if not pids:
        return None
    best = None
    GW_HWNDNEXT = 2
    hwnd = u32.GetTopWindow(0)
    while hwnd:
        if u32.IsWindowVisible(hwnd) and not u32.IsIconic(hwnd):
            pid = w.DWORD(0)
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids:
                r = w.RECT()
                u32.GetWindowRect(hwnd, ctypes.byref(r))
                area = (r.right - r.left) * (r.bottom - r.top)
                if area > 40000 and (best is None or area > best[0]):
                    best = (area, (r.left, r.top, r.right, r.bottom))
        hwnd = u32.GetWindow(hwnd, GW_HWNDNEXT)
    return best[1] if best else None


def arena_to_screen(x, y, width, height):
    nx = x / ARENA_W
    ny = 1.0 - (y / ARENA_H)
    px = (VIEW_X0 + nx * (VIEW_X1 - VIEW_X0)) * width
    py = (VIEW_Y_TOP + ny * (VIEW_Y_BOT - VIEW_Y_TOP)) * height
    return px, py


class SmoothOverlay:
    """Borderless, always-on-top, click-through overlay smoothly tracking LDPlayer."""

    def __init__(self, detector):
        self.detector = detector
        self.enabled = False
        self._thread = None
        self._root = None

    def start(self):
        if self.enabled:
            return
        self.enabled = True
        self._thread = threading.Thread(target=self._run_tk, daemon=True)
        self._thread.start()

    def stop(self):
        self.enabled = False
        if self._root:
            try:
                self._root.after(0, self._root.destroy)
            except Exception:
                pass
            self._root = None

    def _run_tk(self):
        root = tk.Tk()
        self._root = root
        root.title("CR Smooth Overlay")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        TRANSPARENT = "#010101"
        root.config(bg=TRANSPARENT)
        root.attributes("-transparentcolor", TRANSPARENT)

        hwnd = u32.GetParent(root.winfo_id())
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x80000
        WS_EX_TRANSPARENT = 0x20
        style = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT)

        canvas = tk.Canvas(root, bg=TRANSPARENT, highlightthickness=0)
        canvas.pack(fill="both", expand=True)

        cur_geom = [0.0, 0.0, 480.0, 840.0]
        visible = [False]

        def tick():
            if not self.enabled:
                return
            rect = find_ldplayer_rect()
            if not rect:
                if visible[0]:
                    root.withdraw()
                    visible[0] = False
                root.after(100, tick)
                return

            left, top, right, bottom = rect
            tx = float(left + 2)
            ty = float(top + 36)
            tw = float(max(200, (right - left) - 42))
            th = float(max(300, (bottom - top) - 38))

            # Smooth interpolation when window moves
            if not visible[0]:
                cur_geom[0], cur_geom[1], cur_geom[2], cur_geom[3] = tx, ty, tw, th
                root.deiconify()
                visible[0] = True
            else:
                alpha = 0.65
                cur_geom[0] += (tx - cur_geom[0]) * alpha
                cur_geom[1] += (ty - cur_geom[1]) * alpha
                cur_geom[2] += (tw - cur_geom[2]) * alpha
                cur_geom[3] += (th - cur_geom[3]) * alpha

            gx, gy, gw, gh = int(round(cur_geom[0])), int(round(cur_geom[1])), int(round(cur_geom[2])), int(round(cur_geom[3]))
            root.geometry(f"{gw}x{gh}+{gx}+{gy}")
            canvas.config(width=gw, height=gh)

            snap = self.detector.get_snapshot()
            ents = snap["entities"]
            canvas.delete("all")

            # Arena bounds
            ax0, ay0 = arena_to_screen(0, ARENA_H, gw, gh)
            ax1, ay1 = arena_to_screen(ARENA_W, 0, gw, gh)
            canvas.create_rectangle(ax0, ay0, ax1, ay1, outline="#00ff88", width=1, dash=(4, 4))

            for e in ents:
                px, py = arena_to_screen(e["x"], e["y"], gw, gh)
                color = "#3399ff" if e["team"] == 0 else "#ff3344"
                r = 16 if e["is_tower"] else 11
                canvas.create_oval(px - r, py - r, px + r, py + r, outline=color, width=2)
                canvas.create_text(
                    px, py - r - 8,
                    text=f"{e['gid'] % 1000} ({e['tile_x']:.1f},{e['tile_y']:.1f})",
                    fill=color, font=("Consolas", 8, "bold"),
                )

            canvas.create_text(
                8, 8, anchor="nw",
                text=f"LIVE | {len(ents)} ents | {snap['tick_ms']:.2f} ms",
                fill="#00ff88", font=("Consolas", 9, "bold"),
            )
            root.after(16, tick)

        root.after(16, tick)
        root.mainloop()
