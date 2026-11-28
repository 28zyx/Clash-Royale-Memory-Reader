import ctypes
import ctypes.wintypes as w
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import struct
import threading
import time
import numpy as np
import psutil
from csv_loader import build_gid_card_map
from guest_resolver import GuestNameResolver

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000

ARENA_W = 18000
ARENA_H = 32000
REF_W = 1280
REF_H = 720

# Relative vtable offsets from vptr_char (100% ASLR-invariant across restarts!)
DELTA_KING = 0xC88
DELTA_HP = 0x5DE8
DELTA_AEO1 = -0x218
DELTA_AEO2 = 0x440
DELTA_PROJ = 0x790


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


def orient_coords(x, y, my_team):
    """Return viewer-oriented (vx, vy) where Y=0 is top (enemy) and Y=32000 is bottom (me)."""
    if my_team == 0:
        return ARENA_W - x, ARENA_H - y
    return x, y


def arena_to_ref(vx, vy):
    return round((vx / ARENA_W) * REF_W, 2), round((vy / ARENA_H) * REF_H, 2)


def classify_entity(gid, team, my_team, vx, vy, resolved=None, kind="troop"):
    side = "MY" if team == my_team else "ENEMY"
    nm = (resolved or {}).get("name", "")
    if kind == "king" or nm.startswith("KingTower"):
        return f"{side} KING TOWER"
    if nm.startswith("PrincessTower"):
        return f"{side} LEFT TOWER" if vx < 9000 else f"{side} RIGHT TOWER"
    if nm:
        return nm
    prefix = {"spell": "SPELL", "projectile": "PROJ"}.get(kind, "UNIT")
    return f"{prefix} #{gid % 1000}"


class DetectorEngine:
    """Multithreaded zero-delay memory engine for Clash Royale in Ld9BoxHeadless.exe."""

    def __init__(self, on_event=None):
        self.on_event = on_event
        self.pid = None
        self.h = None
        self.vptr_char = None
        self.vptr_king = None
        self.vptr_hp = None
        self.vptr_aeo1 = None
        self.vptr_aeo2 = None
        self.vptr_proj = None

        self.running = False
        self.lock = threading.Lock()
        self.entities = {}       # host_addr -> dict
        self.hp_by_poff = {}     # (parent_gva & 0xfff) -> list[(hp_host_addr, hp, max_hp)]
        self.my_team = 1         # Auto-detected from tick 0 via KingTower queue_size == 4
        self.last_tick_ms = 0.0
        self._gid_cards = build_gid_card_map(Path(__file__).resolve().parent / "csv_logic")
        self._resolver = GuestNameResolver()
        self._resolving = set()

        self._opp_elixir = 5.0
        self._my_elixir = 5.0
        self._last_battle_ms = 0
        self._opp_deck_ram = []
        self._opp_recent = []
        self._opp_last_spawn = {}
        self._my_hand = []
        self._my_next = None
        self._my_deck = []
        self._last_hand_read = 0.0

        self.state = {
            "attached": False,
            "pid": None,
            "vptr_char": None,
            "my_team": 1,
            "tick_ms": 0.0,
            "entity_count": 0,
            "entities": [],
            "match": {
                "clock": "--:--",
                "phase": "IDLE",
                "status": "LOBBY",
                "own_crowns": 0,
                "enemy_crowns": 0,
                "my_elixir": 5.0,
                "my_hand": [],
                "next_card": None,
                "my_deck": [],
            },
            "opponent": {
                "elixir": 5.0,
                "deck": [],
                "recent": [],
            },
        }
        self._threads = []

    def _set_vptrs(self, vptr_char: int):
        self.vptr_char = vptr_char
        self.vptr_king = vptr_char + DELTA_KING
        self.vptr_hp = vptr_char + DELTA_HP
        self.vptr_aeo1 = vptr_char + DELTA_AEO1
        self.vptr_aeo2 = vptr_char + DELTA_AEO2
        self.vptr_proj = vptr_char + DELTA_PROJ

    def _get_unit_info(self, data_ptr: int):
        if data_ptr in self._resolver._cache:
            return self._resolver._cache[data_ptr]
        if data_ptr not in self._resolving and 0x700000000000 <= data_ptr <= 0x7fffffffffff:
            self._resolving.add(data_ptr)
            def _bg(dp):
                try:
                    self._resolver.resolve(dp)
                finally:
                    self._resolving.discard(dp)
            threading.Thread(target=_bg, args=(data_ptr,), daemon=True).start()
        return None

    def log(self, level, msg):
        if self.on_event:
            self.on_event({"type": "log", "ts": time.time(), "level": level, "msg": msg})

    def _open_process(self):
        procs = [p for p in psutil.process_iter(["pid", "name"]) if "Ld9BoxHeadless" in (p.info["name"] or "")]
        if not procs:
            return False
        pid = procs[0].pid
        h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            return False
        self.pid = pid
        self.h = h
        return True

    def _iter_2mb_chunks(self):
        if not self.h:
            return []
        addr = 0
        mbi = MBI()
        out = []
        while k32.VirtualQueryEx(self.h, addr, ctypes.byref(mbi), ctypes.sizeof(mbi)):
            if (
                mbi.State == MEM_COMMIT
                and mbi.Type == MEM_PRIVATE
                and mbi.RegionSize == 2 * 1024 * 1024
                and (mbi.Protect & 0xFF) in (0x02, 0x04, 0x20, 0x40)
            ):
                out.append((mbi.BaseAddress, mbi.RegionSize))
            addr = mbi.BaseAddress + mbi.RegionSize
        return out

    def _read(self, addr, size):
        buf = bytearray(size)
        ptr = (ctypes.c_char * size).from_buffer(buf)
        read = ctypes.c_size_t(0)
        if k32.ReadProcessMemory(self.h, addr, ptr, size, ctypes.byref(read)):
            return bytes(buf[: read.value])
        return b""

    def _discover_vptr(self):
        """8-thread parallel tower-anchor discovery for LogicCharacter (+ all derived vptrs)."""
        chunks = self._iter_2mb_chunks()
        if not chunks:
            return None
        p_left = struct.pack("<ii", 3500, 6500)
        p_right = struct.pack("<ii", 14500, 6500)
        found_char = [None]
        n_workers = min(8, len(chunks))
        batches = [chunks[i::n_workers] for i in range(n_workers)]

        def worker(batch):
            buf = bytearray(2 * 1024 * 1024)
            ptr = (ctypes.c_char * (2 * 1024 * 1024)).from_buffer(buf)
            read = ctypes.c_size_t(0)
            for base, size in batch:
                if not self.running or found_char[0] is not None:
                    return
                if not k32.ReadProcessMemory(self.h, base, ptr, size, ctypes.byref(read)):
                    continue
                n = read.value
                for pat in (p_left, p_right):
                    pos = 0
                    while True:
                        idx = buf.find(pat, pos, n)
                        if idx == -1:
                            break
                        obj_off = idx - 0x7C
                        if obj_off >= 0 and obj_off % 8 == 0 and obj_off + 0x90 <= n:
                            vptr, gid = struct.unpack_from("<QI", buf, obj_off)
                            team = struct.unpack_from("<i", buf, obj_off + 0x78)[0]
                            if 0x700000000000 <= vptr <= 0x7fffffffffff and 5000000 <= gid <= 5000020 and team in (0, 1):
                                found_char[0] = vptr
                                return
                        pos = idx + 4

        with ThreadPoolExecutor(max_workers=n_workers) as ex:
            list(ex.map(worker, batches))
        if found_char[0]:
            self._set_vptrs(found_char[0])
        return found_char[0]

    def _read_king_deck_state(self, raw_king: bytes, team: int):
        """Extract my_team, EXACT raw RAM my_elixir & opp_elixir (+0x2F8 / 10000.0), my_hand, next_card, and opp_deck."""
        if len(raw_king) < 0x300:
            return
        hand_ptr, h_cap, h_sz = struct.unpack_from("<QII", raw_king, 0x210)
        q_ptr, q_cap, q_sz = struct.unpack_from("<QII", raw_king, 0x220)
        deck_gids = struct.unpack_from("<8I", raw_king, 0x288)
        elixir_raw = struct.unpack_from("<i", raw_king, 0x2F8)[0]
        elixir_exact = round(max(0.0, min(10.0, elixir_raw / 10000.0)), 2) if 0 <= elixir_raw <= 105000 else None
        deck_cards = [self._gid_cards.get(g, {"name": f"GID_{g}", "cost": 3, "kind": "troop"}) for g in deck_gids if 26000000 <= g <= 29000000]

        if q_sz == 4 and 0x700000000000 <= q_ptr <= 0x7fffffffffff:
            # This KingTower is ALWAYS the local player (my_team from tick 0!)
            self.my_team = team
            if elixir_exact is not None:
                self._my_elixir = elixir_exact
            self._my_deck = deck_cards
            now = time.time()
            if now - self._last_hand_read >= 0.15:
                self._last_hand_read = now
                hraw = self._resolver._read_guest(hand_ptr)
                qraw = self._resolver._read_guest(q_ptr)
                if len(hraw) >= 16:
                    h_idxs = struct.unpack_from("<4i", hraw, 0)
                    self._my_hand = [
                        self._gid_cards.get(deck_gids[i], {"name": f"CARD_{i}", "cost": 3})["name"]
                        for i in h_idxs if 0 <= i < 8
                    ]
                if len(qraw) >= 4:
                    nxt_i = struct.unpack_from("<i", qraw, 0)[0]
                    if 0 <= nxt_i < 8:
                        self._my_next = self._gid_cards.get(deck_gids[nxt_i], {"name": f"CARD_{nxt_i}", "cost": 3})["name"]
        else:
            if elixir_exact is not None:
                self._opp_elixir = elixir_exact
            if deck_cards:
                self._opp_deck_ram = deck_cards

    def _scan_chunks_simd(self, chunks):
        """Single-pass 8-thread NumPy SIMD scan for Troops, KingTowers, Spells (AEO), Projectiles, and HP."""
        if not self.vptr_char or not chunks:
            return {}, {}, set()
        vc = np.uint64(self.vptr_char)
        vk = np.uint64(self.vptr_king)
        vh = np.uint64(self.vptr_hp)
        va1 = np.uint64(self.vptr_aeo1)
        va2 = np.uint64(self.vptr_aeo2)
        vp = np.uint64(self.vptr_proj)
        n_workers = min(8, len(chunks))
        batches = [chunks[i::n_workers] for i in range(n_workers)]

        def worker(batch):
            buf = bytearray(2 * 1024 * 1024)
            arr = np.frombuffer(buf, dtype=np.uint64)
            ptr = (ctypes.c_char * (2 * 1024 * 1024)).from_buffer(buf)
            read = ctypes.c_size_t(0)
            local = {}
            hp_local = {}
            hot = set()
            for base, size in batch:
                if not self.running:
                    break
                if not k32.ReadProcessMemory(self.h, base, ptr, size, ctypes.byref(read)):
                    continue
                n = read.value
                a64 = arr[: n // 8]
                mask = (a64 == vc) | (a64 == vk) | (a64 == vh) | (a64 == va1) | (a64 == va2) | (a64 == vp)
                for m in np.flatnonzero(mask):
                    idx = int(m) * 8
                    v = int(a64[m])
                    if v == self.vptr_hp:
                        if idx + 0x20 <= n:
                            parent_gva, hp, max_hp, shield_hp = struct.unpack_from("<Qiii", buf, idx + 8)
                            if 0x700000000000 <= parent_gva <= 0x7fffffffffff and 0 < max_hp < 25000:
                                hp_local.setdefault(parent_gva & 0xFFF, []).append((base + idx, hp, max_hp, max(0, shield_hp)))
                                hot.add((base, size))
                        continue

                    if idx + 0x130 > n:
                        continue
                    gid = struct.unpack_from("<I", buf, idx + 8)[0]
                    team, x, y = struct.unpack_from("<iii", buf, idx + 0x78)
                    if v == self.vptr_king:
                        kind = "king"
                        if gid not in (5000000, 5000003):
                            continue
                    elif v in (self.vptr_aeo1, self.vptr_aeo2):
                        kind = "spell"
                        if not (3000000 <= gid <= 3050000):
                            continue
                    elif v == self.vptr_proj:
                        kind = "projectile"
                        if not (4000000 <= gid <= 4050000):
                            continue
                    else:
                        kind = "troop"
                        if not (5000000 <= gid <= 5050000):
                            continue

                    if team not in (0, 1) or not (0 <= x <= ARENA_W and 0 <= y <= ARENA_H):
                        continue
                    if kind in ("troop", "king") and (x == 0 or y == 0):
                        continue

                    data_ptr = struct.unpack_from("<Q", buf, idx + 0x48)[0]
                    z_height = struct.unpack_from("<i", buf, idx + 0x8C)[0]
                    card_gid = struct.unpack_from("<I", buf, idx + 0xAC)[0]
                    lvl_raw = struct.unpack_from("<i", buf, idx + 0x120)[0]
                    level = (lvl_raw + 1) if 0 <= lvl_raw <= 20 else None
                    # Instant 0ms card name/cost lookup via +0xAC GlobalID (no ADB needed!)
                    info = self._gid_cards.get(card_gid)
                    if info:
                        info = {"name": info["name"], "card": info["name"], "cost": info["cost"]}
                    elif kind != "king":
                        info = self._get_unit_info(data_ptr)
                    vx, vy = orient_coords(x, y, self.my_team)
                    nm = classify_entity(gid, team, self.my_team, vx, vy, info, kind=kind)
                    rx, ry = arena_to_ref(vx, vy)
                    local[base + idx] = {
                        "addr": base + idx,
                        "gid": gid,
                        "kind": kind,
                        "name": nm,
                        "card": info["card"] if info else None,
                        "cost": info["cost"] if info else 3,
                        "card_gid": card_gid if 26000000 <= card_gid <= 29000000 else None,
                        "data_ptr": f"0x{data_ptr:x}",
                        "data_ptr_int": data_ptr,
                        "team": team,
                        "x": vx,
                        "y": vy,
                        "z": z_height,
                        "is_air": z_height > 0,
                        "raw_x": x,
                        "raw_y": y,
                        "tile_x": round(vx / 1000.0, 3),
                        "tile_y": round(vy / 1000.0, 3),
                        "ref_x": rx,
                        "ref_y": ry,
                        "level": level,
                        "is_tower": kind == "king" or ("TOWER" in nm),
                        "is_king": kind == "king",
                        "hp": None,
                        "max_hp": None,
                        "shield_hp": 0,
                        "hp_addr": None,
                    }
                    hot.add((base, size))
            return local, hp_local, hot

        merged = {}
        hp_merged = {}
        hot_all = set()
        with ThreadPoolExecutor(max_workers=n_workers) as ex:
            for part, hps, hset in ex.map(worker, batches):
                merged.update(part)
                for k, lst in hps.items():
                    hp_merged.setdefault(k, []).extend(lst)
                hot_all |= hset

        for addr, ent in merged.items():
            if ent["kind"] in ("spell", "projectile"):
                continue
            cands = hp_merged.get(addr & 0xFFF, [])
            match = None
            if len(cands) == 1:
                match = cands[0]
            elif len(cands) > 1:
                want_tower = ent["is_tower"]
                for c in cands:
                    if (c[2] >= 1700) == want_tower:
                        match = c
                        break
                if not match:
                    match = cands[0]
            if match:
                ent["hp_addr"], ent["hp"], ent["max_hp"], ent["shield_hp"] = match
        return merged, hp_merged, hot_all

    def _fast_poll_loop(self):
        """250 Hz sub-millisecond poll of known entities, KingTower decks/hand, HP, crowns, and match clock."""
        while self.running:
            t0 = time.perf_counter_ns()
            with self.lock:
                items = list(self.entities.items())
                hp_lookup = dict(self.hp_by_poff)
            updated = {}
            max_ms = 0
            my_princess_alive = 0
            enemy_princess_alive = 0
            my_king_hp = None
            enemy_king_hp = None

            for addr, prev in items:
                read_sz = 0x300 if prev.get("is_king") else 0x130
                data = self._read(addr, read_sz)
                if len(data) < 0x130:
                    continue
                vptr, gid = struct.unpack_from("<QI", data, 0)
                if vptr not in (self.vptr_char, self.vptr_king, self.vptr_aeo1, self.vptr_aeo2, self.vptr_proj):
                    continue
                team, x, y = struct.unpack_from("<iii", data, 0x78)
                if team not in (0, 1) or not (0 <= x <= ARENA_W and 0 <= y <= ARENA_H):
                    continue

                kind = prev.get("kind", "troop")
                if kind == "king":
                    self._read_king_deck_state(data, team)
                data_ptr = struct.unpack_from("<Q", data, 0x48)[0]
                z_height = struct.unpack_from("<i", data, 0x8C)[0]
                card_gid = struct.unpack_from("<I", data, 0xAC)[0]
                lvl_raw = struct.unpack_from("<i", data, 0x120)[0]
                level = (lvl_raw + 1) if 0 <= lvl_raw <= 20 else prev.get("level")
                info = self._gid_cards.get(card_gid)
                if info:
                    info = {"name": info["name"], "card": info["name"], "cost": info["cost"]}
                elif kind != "king":
                    info = self._get_unit_info(data_ptr)
                match_ms = struct.unpack_from("<I", data, 0x128)[0]
                if kind in ("troop", "king") and 0 < match_ms < 600000:
                    max_ms = max(max_ms, match_ms)

                hp_addr = prev.get("hp_addr")
                hp_val, max_hp_val, shield_val = prev.get("hp"), prev.get("max_hp"), prev.get("shield_hp", 0)
                if kind in ("troop", "king"):
                    if not hp_addr and (addr & 0xFFF) in hp_lookup:
                        cands = hp_lookup[addr & 0xFFF]
                        if len(cands) == 1:
                            hp_addr = cands[0][0]
                        elif len(cands) > 1:
                            want_tower = prev.get("is_tower", False)
                            for c in cands:
                                if (c[2] >= 1700) == want_tower:
                                    hp_addr = c[0]
                                    break
                            if not hp_addr:
                                hp_addr = cands[0][0]
                    if hp_addr:
                        hdata = self._read(hp_addr, 0x1C)
                        if len(hdata) >= 0x1C and struct.unpack_from("<Q", hdata, 0)[0] == self.vptr_hp:
                            hp_val, max_hp_val, shield_raw = struct.unpack_from("<iii", hdata, 0x10)
                            shield_val = max(0, shield_raw)
                            if hp_val <= 0 and not prev.get("is_king"):
                                continue

                vx, vy = orient_coords(x, y, self.my_team)
                nm = classify_entity(gid, team, self.my_team, vx, vy, info, kind=kind)
                if kind == "king":
                    if team == self.my_team:
                        my_king_hp = hp_val
                    else:
                        enemy_king_hp = hp_val
                elif "TOWER" in nm and (hp_val is None or hp_val > 0):
                    if team == self.my_team:
                        my_princess_alive += 1
                    else:
                        enemy_princess_alive += 1

                rx, ry = arena_to_ref(vx, vy)
                updated[addr] = {
                    "addr": addr,
                    "gid": gid,
                    "kind": kind,
                    "name": nm,
                    "card": info["card"] if info else None,
                    "cost": info["cost"] if info else 3,
                    "data_ptr": f"0x{data_ptr:x}",
                    "data_ptr_int": data_ptr,
                    "team": team,
                    "x": vx,
                    "y": vy,
                    "z": z_height,
                    "is_air": z_height > 0,
                    "raw_x": x,
                    "raw_y": y,
                    "tile_x": round(vx / 1000.0, 3),
                    "tile_y": round(vy / 1000.0, 3),
                    "ref_x": rx,
                    "ref_y": ry,
                    "level": level,
                    "is_tower": kind == "king" or ("TOWER" in nm),
                    "is_king": kind == "king",
                    "hp": hp_val,
                    "max_hp": max_hp_val,
                    "shield_hp": shield_val,
                    "hp_addr": hp_addr,
                    "match_ms": match_ms,
                }

            dt_ms = (time.perf_counter_ns() - t0) / 1_000_000.0
            in_battle = len(updated) > 0
            own_crowns = 3 if (enemy_king_hp is not None and enemy_king_hp <= 0) else max(0, 2 - enemy_princess_alive)
            enemy_crowns = 3 if (my_king_hp is not None and my_king_hp <= 0) else max(0, 2 - my_princess_alive)
            if not in_battle:
                own_crowns, enemy_crowns = 0, 0

            if in_battle and max_ms > 0:
                battle_ms = max(0, max_ms - 5500)
                rem = max(0.0, 180.0 - (battle_ms / 1000.0)) if battle_ms <= 180000 else max(0.0, 300.0 - (battle_ms / 1000.0))
                mins, secs = int(rem // 60), rem % 60
                clock_str = f"{mins}:{secs:04.1f}"
                phase = "1x ELIXIR" if battle_ms < 120000 else ("2x ELIXIR" if battle_ms < 240000 else "3x ELIXIR")
                if enemy_king_hp is not None and enemy_king_hp <= 0:
                    status_str = "VICTORY"
                elif my_king_hp is not None and my_king_hp <= 0:
                    status_str = "DEFEAT"
                else:
                    status_str = "OVERTIME" if battle_ms > 180000 else "BATTLE"

                if self._last_battle_ms == 0 or battle_ms < self._last_battle_ms:
                    self._opp_recent.clear()
                    self._last_battle_ms = battle_ms
                else:
                    self._last_battle_ms = battle_ms
            else:
                clock_str = "--:--"
                phase = "IDLE"
                status_str = "BATTLE" if in_battle else "LOBBY"

            with self.lock:
                self.entities = updated
                self.last_tick_ms = round(self.last_tick_ms * 0.85 + dt_ms * 0.15, 2) if self.last_tick_ms else round(dt_ms, 2)
                self.state["my_team"] = self.my_team
                self.state["tick_ms"] = self.last_tick_ms
                self.state["entity_count"] = len(updated)
                self.state["entities"] = sorted(updated.values(), key=lambda e: e["gid"])
                self.state["match"]["clock"] = clock_str
                self.state["match"]["phase"] = phase
                self.state["match"]["status"] = status_str
                self.state["match"]["own_crowns"] = own_crowns
                self.state["match"]["enemy_crowns"] = enemy_crowns
                self.state["match"]["my_elixir"] = round(self._my_elixir, 2)
                self.state["match"]["my_hand"] = list(self._my_hand)
                self.state["match"]["next_card"] = self._my_next
                self.state["match"]["my_deck"] = list(self._my_deck)
                self.state["opponent"]["elixir"] = round(self._opp_elixir, 2)
                self.state["opponent"]["deck"] = list(self._opp_deck_ram)
                self.state["opponent"]["recent"] = list(self._opp_recent[-20:])
            time.sleep(0.004)

    def _discover_loop(self):
        hot_chunks = set()
        last_full = 0.0
        while self.running:
            if not self.h:
                if self._open_process():
                    self.log("INFO", f"Attached to Ld9BoxHeadless.exe (PID {self.pid})")
                    with self.lock:
                        self.state["attached"] = True
                        self.state["pid"] = self.pid
                else:
                    self.log("WARN", "Waiting for Ld9BoxHeadless.exe...")
                    time.sleep(1.0)
                    continue

            if not self.vptr_char:
                self.log("INFO", "Scanning guest RAM for LogicCharacter vptr (auto-derives King/HP/Spells/Proj)...")
                vp = self._discover_vptr()
                if vp:
                    with self.lock:
                        self.state["vptr_char"] = f"0x{vp:016x}"
                    self.log("OK", f"vptr_char=0x{vp:x} | king=+0xC88 | hp=+0x5DE8 | aeo=-0x218/+0x440 | proj=+0x790")
                else:
                    time.sleep(0.5)
                    continue

            now = time.time()
            do_full = (not hot_chunks) or (now - last_full > 0.45)
            target_chunks = self._iter_2mb_chunks() if do_full else list(hot_chunks)
            found, hp_found, hits = self._scan_chunks_simd(target_chunks)
            if not found and do_full:
                new_vp = self._discover_vptr()
                if new_vp:
                    with self.lock:
                        self.state["vptr_char"] = f"0x{new_vp:016x}"
                    found, hp_found, hits = self._scan_chunks_simd(target_chunks)
            if do_full:
                last_full = now
                hot_chunks = hits
            else:
                hot_chunks |= hits

            with self.lock:
                self.hp_by_poff.update(hp_found)
                old_gids = {e["gid"] for e in self.entities.values()}
                new_gids = {e["gid"] for e in found.values()}
                for addr, ent in found.items():
                    if addr not in self.entities:
                        self.entities[addr] = ent
                if do_full:
                    for addr in list(self.entities.keys()):
                        if addr not in found:
                            del self.entities[addr]

            for gid in sorted(new_gids - old_gids):
                ent = next(e for e in found.values() if e["gid"] == gid)
                dp_int = ent.get("data_ptr_int", 0)
                if dp_int and not ent["is_king"]:
                    info = self._resolver.resolve(dp_int)
                    ent["name"] = classify_entity(gid, ent["team"], self.my_team, ent["x"], ent["y"], info, kind=ent["kind"])
                    ent["card"] = info["card"]
                    ent["cost"] = info["cost"]
                side = "ME" if ent["team"] == self.my_team else "ENEMY"
                tag = ent["kind"].upper()
                self.log("SPAWN", f"[{side}][{tag}] {ent['name']} @ tile ({ent['tile_x']:.2f}, {ent['tile_y']:.2f})")
                if not ent["is_tower"] and "TOWER" not in ent["name"]:
                    dp = ent["data_ptr"]
                    now_ts = time.time()
                    key = (ent["team"], dp)
                    if now_ts - self._opp_last_spawn.get(key, 0.0) > 0.6:
                        self._opp_last_spawn[key] = now_ts
                        cost = ent.get("cost", 3)
                        if ent["team"] != self.my_team:
                            self._opp_recent.append({
                                "clock": self.state["match"]["clock"],
                                "name": ent.get("card") or ent["name"],
                                "cost": cost,
                            })

            if do_full:
                for gid in sorted(old_gids - new_gids):
                    self.log("DESPAWN", f"gid={gid} removed")

            time.sleep(0.015)

    def get_snapshot(self):
        with self.lock:
            return dict(self.state)

    def start(self):
        if self.running:
            return
        self.running = True
        self.log("INFO", "Detector starting...")
        t1 = threading.Thread(target=self._discover_loop, daemon=True)
        t2 = threading.Thread(target=self._fast_poll_loop, daemon=True)
        t1.start()
        t2.start()
        self._threads = [t1, t2]

    def stop(self):
        if not self.running:
            return
        self.running = False
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None
        self.vptr_char = None
        with self.lock:
            self.entities.clear()
            self.state["attached"] = False
            self.state["vptr_char"] = None
            self.state["entity_count"] = 0
            self.state["entities"] = []
        self.log("INFO", "Detector stopped.")
