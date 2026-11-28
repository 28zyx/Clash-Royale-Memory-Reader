import asyncio
import json
import subprocess
from pathlib import Path
from aiohttp import web

from config import ADB_PATH, ADB_SERIAL, BASE_DIR, HOST, PORT
from detector import DetectorEngine

# Verified 720x1280 Clash Royale UI tap coordinates
UI_TAPS = {
    "battle": (360, 1020),
    "ok": (360, 1130),
    "play_again": (510, 1130),
    "ability": (640, 965),
}


def adb_tap(x: int, y: int):
    subprocess.Popen(
        [ADB_PATH, "-s", ADB_SERIAL, "shell", "input", "tap", str(x), str(y)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


class ControlServer:
    def __init__(self, host=HOST, port=PORT):
        self.host = host
        self.port = port
        self.clients = set()
        self.loop = None
        self.detector = DetectorEngine(on_event=self._on_detector_event)

    def _on_detector_event(self, ev):
        if self.loop and self.clients:
            payload = json.dumps(ev)
            asyncio.run_coroutine_threadsafe(self._broadcast(payload), self.loop)

    async def _broadcast(self, payload):
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_str(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def _state_pump(self):
        while True:
            if self.clients:
                snap = self.detector.get_snapshot()
                snap["type"] = "state"
                await self._broadcast(json.dumps(snap))
            await asyncio.sleep(0.033)  # 30 Hz smooth web push

    async def handle_index(self, request):
        return web.FileResponse(BASE_DIR / "dashboard.html")

    async def handle_ws(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.clients.add(ws)
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    cmd = data.get("cmd")
                    if cmd == "start":
                        self.detector.start()
                    elif cmd == "stop":
                        self.detector.stop()
                    elif cmd in UI_TAPS:
                        tx, ty = UI_TAPS[cmd]
                        adb_tap(tx, ty)
                        self.detector.log("INFO", f"UI tap '{cmd}' -> ({tx}, {ty})")
        finally:
            self.clients.discard(ws)
        return ws

    async def start_async(self):
        self.loop = asyncio.get_running_loop()
        app = web.Application()
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/ws", self.handle_ws)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, self.host, self.port)
        await site.start()
        self.detector.start()
        asyncio.create_task(self._state_pump())
        print(f"Dashboard running at http://{self.host}:{self.port}")
        while True:
            await asyncio.sleep(3600)


if __name__ == "__main__":
    srv = ControlServer()
    asyncio.run(srv.start_async())
