"""Standalone desktop overlay client that connects to ws://127.0.0.1:8799/ws.
Run this from your normal Windows desktop/terminal so it draws directly over LDPlayer.
"""
import asyncio
import ctypes
import ctypes.wintypes as w
import json
import threading
import tkinter as tk
import psutil
from aiohttp import ClientSession
from config import HOST, PORT

u32 = ctypes.windll.user32

ARENA_W = 18000
ARENA_H = 32000
VIEW_X0, VIEW_X1 = 0.055, 0.945
VIEW_Y_TOP, VIEW_Y_BOT = 0.078, 0.768


_cached_hwnd = None


def find_ldplayer_rect():
    """Fast O(1) window rect lookup using cached HWND (no per-frame psutil scan!)."""
    global _cached_hwnd
    if _cached_hwnd and u32.IsWindow(_cached_hwnd):
        if not u32.IsWindowVisible(_cached_hwnd) or u32.IsIconic(_cached_hwnd):
            return None
        r = w.RECT()
        u32.GetWindowRect(_cached_hwnd, ctypes.byref(r))
        return (r.left, r.top, r.right, r.bottom)

    pids = {
        p.pid for p in psutil.process_iter(["pid", "name"])
        if any(k in (p.info["name"] or "") for k in ("dnplayer", "Ld9"))
    }
    if not pids:
        return None
    best = None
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
                    best = (area, hwnd, (r.left, r.top, r.right, r.bottom))
        hwnd = u32.GetWindow(hwnd, 2)
    if best:
        _cached_hwnd = best[1]
        return best[2]
    return None


def arena_to_screen(x, y, width, height):
    nx = x / ARENA_W
    ny = y / ARENA_H
    return (VIEW_X0 + nx * (VIEW_X1 - VIEW_X0)) * width, (VIEW_Y_TOP + ny * (VIEW_Y_BOT - VIEW_Y_TOP)) * height


latest_state = {"entities": [], "tick_ms": 0.0}
state_lock = threading.Lock()


async def ws_loop():
    while True:
        try:
            async with ClientSession() as sess:
                async with sess.ws_connect(f"http://{HOST}:{PORT}/ws") as ws:
                    async for msg in ws:
                        data = json.loads(msg.data)
                        if data.get("type") == "state":
                            with state_lock:
                                latest_state["entities"] = data.get("entities", [])
                                latest_state["tick_ms"] = data.get("tick_ms", 0.0)
                                latest_state["my_team"] = data.get("my_team", 1)
        except Exception:
            await asyncio.sleep(1.0)


def main():
    threading.Thread(target=lambda: asyncio.run(ws_loop()), daemon=True).start()

    root = tk.Tk()
    root.title("CR Smooth Overlay")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    TRANSPARENT = "#010101"
    root.config(bg=TRANSPARENT)
    root.attributes("-transparentcolor", TRANSPARENT)

    hwnd = u32.GetParent(root.winfo_id())
    style = u32.GetWindowLongW(hwnd, -20)
    u32.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20)

    canvas = tk.Canvas(root, bg=TRANSPARENT, highlightthickness=0)
    canvas.pack(fill="both", expand=True)

    last_geom = [None]
    visible = [False]

    def tick():
        rect = find_ldplayer_rect()
        if not rect:
            if visible[0]:
                root.withdraw()
                visible[0] = False
            root.after(100, tick)
            return

        left, top, right, bottom = rect
        gx, gy = left + 2, top + 36
        gw, gh = max(200, (right - left) - 42), max(300, (bottom - top) - 38)
        if not visible[0]:
            root.deiconify()
            visible[0] = True
        geom = (gx, gy, gw, gh)
        if geom != last_geom[0]:
            last_geom[0] = geom
            root.geometry(f"{gw}x{gh}+{gx}+{gy}")
            canvas.config(width=gw, height=gh)

        with state_lock:
            ents = list(latest_state["entities"])
            tick_ms = latest_state["tick_ms"]
            my_team = latest_state.get("my_team", 1)

        canvas.delete("all")
        ax0, ay0 = arena_to_screen(0, 0, gw, gh)
        ax1, ay1 = arena_to_screen(ARENA_W, ARENA_H, gw, gh)
        canvas.create_rectangle(ax0, ay0, ax1, ay1, outline="#00ff88", width=1, dash=(4, 4))
        for e in ents:
            px, py = arena_to_screen(e["x"], e["y"], gw, gh)
            is_me = (e["team"] == my_team)
            kind = e.get("kind", "troop")
            if kind in ("spell", "projectile"):
                color = "#ffcc00" if is_me else "#ff66ff"
            else:
                color = "#3399ff" if is_me else "#ff3344"
            r = 18 if e.get("is_king") else (15 if e.get("is_tower") else 10)
            canvas.create_oval(px - r, py - r, px + r, py + r, outline=color, width=2)
            canvas.create_oval(px - 2, py - 2, px + 2, py + 2, fill=color, outline="")
            lbl = e.get("name", str(e["gid"] % 1000))
            if e.get("hp") is not None:
                lbl += f" [{e['hp']}]"
            canvas.create_text(px, py - r - 8, text=lbl, fill=color, font=("Consolas", 8, "bold"))

        canvas.create_text(8, 8, anchor="nw", text=f"LIVE | {len(ents)} ents | {tick_ms:.2f} ms", fill="#00ff88", font=("Consolas", 9, "bold"))
        root.after(8, tick)

    root.after(16, tick)
    root.mainloop()


if __name__ == "__main__":
    main()
