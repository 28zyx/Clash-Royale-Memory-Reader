import base64
import struct
import subprocess
import threading
from config import ADB_PATH, ADB_SERIAL, CSV_DIR, GUEST_MR_PATH
from csv_loader import decompress_sc_csv


def _build_cost_map():
    """Map unit/summon name (lowercased) -> (display_name, elixir_cost)."""
    m = {}
    for fname in ("spells_characters.csv", "spells_buildings.csv", "spells_other.csv"):
        p = CSV_DIR / fname
        if not p.exists():
            continue
        for r in decompress_sc_csv(p):
            card = r.get("Name", "").strip()
            cost_s = r.get("ManaCost", "").strip()
            cost = int(cost_s) if cost_s.isdigit() else 3
            summon = r.get("SummonCharacter", "").strip() or r.get("SummonBuilding", "").strip()
            if card:
                m[card.lower()] = (card, cost)
            if summon:
                m[summon.lower()] = (card or summon, cost)
    return m


class GuestNameResolver:
    """Resolves guest LogicCharacterData* (+0x48) using ONE persistent su 0 shell (zero toast spam)."""

    def __init__(self):
        self._cache = {}
        self._cr_pid = None
        self._proc = None
        self._lock = threading.Lock()
        self._cost_map = _build_cost_map()

    def _ensure_shell(self):
        if self._proc and self._proc.poll() is None:
            return True
        try:
            self._proc = subprocess.Popen(
                [ADB_PATH, "-s", ADB_SERIAL, "shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self._proc.stdin.write(b"su\n")
            self._proc.stdin.write(b"echo __READY__\n")
            self._proc.stdin.flush()
            while True:
                line = self._proc.stdout.readline().decode("ascii", "ignore").strip()
                if not line or "__READY__" in line and not line.startswith("echo"):
                    break
            return True
        except Exception:
            self._proc = None
            return False

    def _run_cmd(self, cmd: str) -> str:
        with self._lock:
            if not self._ensure_shell():
                return ""
            try:
                marker = "__END__"
                self._proc.stdin.write(f"{cmd}; echo {marker}\n".encode())
                self._proc.stdin.flush()
                lines = []
                while True:
                    line = self._proc.stdout.readline().decode("ascii", "ignore").strip()
                    if not line:
                        break
                    if marker in line:
                        if not line.startswith(cmd[:10]) and "echo" not in line:
                            break
                        continue
                    if line.startswith(cmd[:12]) or line.endswith(marker):
                        continue
                    lines.append(line)
                return "".join(lines)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
                self._proc = None
                return ""

    def _get_cr_pid(self):
        if self._cr_pid:
            return self._cr_pid
        out = self._run_cmd("pidof com.supercell.clashroyale")
        if out.isdigit():
            self._cr_pid = out
            return out
        return None

    def _read_guest(self, addr: int) -> bytes:
        pid = self._get_cr_pid()
        if not pid:
            return b""
        b64 = self._run_cmd(f"{GUEST_MR_PATH} /proc/{pid}/mem {addr:x} | base64")
        if not b64:
            self._cr_pid = None
            return b""
        try:
            return base64.b64decode(b64)
        except Exception:
            return b""

    def resolve(self, data_ptr: int) -> dict:
        if data_ptr in self._cache:
            return self._cache[data_ptr]
        if not (0x700000000000 <= data_ptr <= 0x7fffffffffff):
            return {"name": "Unknown", "card": "Unknown", "cost": 3}

        raw = self._read_guest(data_ptr)
        name = None
        if len(raw) >= 0x48:
            slen = struct.unpack_from("<I", raw, 0x28)[0]
            if 1 <= slen <= 7:
                s = raw[0x30 : 0x30 + slen]
                if all(32 <= b < 127 for b in s):
                    name = s.decode("ascii")
            elif 8 <= slen <= 64:
                str_ptr = struct.unpack_from("<Q", raw, 0x30)[0]
                if 0x700000000000 <= str_ptr <= 0x7fffffffffff:
                    sraw = self._read_guest(str_ptr)
                    if len(sraw) >= slen:
                        s = sraw[:slen]
                        if all(32 <= b < 127 for b in s):
                            name = s.decode("ascii")

        if not name:
            res = {"name": f"UNIT_{data_ptr & 0xfffff:05X}", "card": f"UNIT_{data_ptr & 0xfffff:05X}", "cost": 3}
            self._cache[data_ptr] = res
            return res

        key = name.lower()
        if key in self._cost_map:
            card, cost = self._cost_map[key]
        else:
            base_key = key.split("_")[0]
            card, cost = self._cost_map.get(base_key, (name, 3))

        res = {"name": name, "card": card, "cost": cost}
        self._cache[data_ptr] = res
        return res
