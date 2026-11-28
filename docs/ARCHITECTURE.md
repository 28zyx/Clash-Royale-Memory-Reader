# System Architecture

This document explains how **Clash Royale Memory Reader** extracts live game state from LDPlayer 9 without injecting code into Android, and how data flows to the web dashboard and desktop overlay.

---

## 1. Host-to-Guest Memory Access Model

When LDPlayer 9 runs on Windows without Hyper-V, its VirtualBox backend (`Ld9BoxHeadless.exe`) maps the Android guest's physical RAM as contiguous **2 MB (`2 * 1024 * 1024` bytes) `MEM_COMMIT | MEM_PRIVATE`** regions with readable/executable page protections (`0x02`, `0x04`, `0x20`, `0x40`).

Even though `libg.so` is packed/protected on disk (e.g., Promon), the running `x86_64` game code, vtables, and C++ game objects exist in plaintext inside these host-accessible 2 MB chunks.

`DetectorEngine` (`detector.py`) uses `ctypes.windll.kernel32`:
- `OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)`
- `VirtualQueryEx` to enumerate all 2 MB `MEM_PRIVATE` chunks
- `ReadProcessMemory` to copy chunks into reusable `bytearray` buffers backed by NumPy `uint64` views

---

## 2. Threading & Scanning Pipeline

`DetectorEngine.start()` spawns two daemon threads that synchronize via `self.lock`:

### Thread 1: `_discover_loop` (VTable Discovery & Entity Discovery)
1. **Anchor-Based VTable Discovery (`_discover_vptr`):**
   - Scans 2 MB chunks across up to **8 worker threads** (`ThreadPoolExecutor`) for Princess Tower coordinate pairs `(3500, 6500)` or `(14500, 6500)` at offset `+0x7C` (`X`, `Y`).
   - Validates candidate structs (`+0x00` `vptr` in `0x700000000000..0x7fffffffffff`, `+0x08` `gid` in `5000000..5000020`, `+0x78` `team` in `{0, 1}`).
   - Sets `vptr_char` and derives all sibling vtables using fixed ASLR-invariant deltas:
     - `vptr_king = vptr_char + 0xC88` (`DELTA_KING`)
     - `vptr_hp   = vptr_char + 0x5DE8` (`DELTA_HP`)
     - `vptr_aeo1 = vptr_char + (-0x218)` (`DELTA_AEO1`)
     - `vptr_aeo2 = vptr_char + 0x440` (`DELTA_AEO2`)
     - `vptr_proj = vptr_char + 0x790` (`DELTA_PROJ`)
2. **8-Thread NumPy SIMD Chunk Scan (`_scan_chunks_simd`):**
   - Evaluates a vectorized bitmask over `uint64` aligned words:
     `(a64 == vc) | (a64 == vk) | (a64 == vh) | (a64 == va1) | (a64 == va2) | (a64 == vp)`
   - **Full Sweep:** Scans all 2 MB chunks every `0.45s` (or when `hot_chunks` is empty), removing despawned entities.
   - **Hot-Chunk Scan:** Scans only chunks that previously contained entities/HP components every `15ms` (`time.sleep(0.015)`).
   - **HP Component Matching:** `LogicHitpointComponent` instances are indexed by `parent_gva & 0xFFF` (page offset) and matched to their parent entity (disambiguating towers `max_hp >= 1700` vs troops when multiple candidates share a page offset).

### Thread 2: `_fast_poll_loop` (~250 Hz State Updater)
- Runs every `4ms` (`time.sleep(0.004)`).
- Reads only already-discovered entity host addresses (`0x300` bytes for `LogicKingTower`, `0x130` bytes for troops/towers/spells/projectiles) and their linked `hp_addr` (`0x1C` bytes).
- Updates:
  - Viewer-oriented coordinates (`orient_coords` flips `X` and `Y` when `my_team == 0`).
  - Match clock (`+0x128` `match_ms`, adjusted by `-5500 ms` intro offset), elixir phase (`1x`, `2x`, `3x ELIXIR`), and status (`LOBBY`, `BATTLE`, `OVERTIME`, `VICTORY`, `DEFEAT`).
  - Crown count from live Princess/King tower HP.
  - Player & opponent elixir, player 4-card hand, next card, and 8-card decks from `LogicKingTower`.

---

## 3. Card & Unit Name Resolution

Entity identification uses a two-tier strategy:

1. **Primary — 0 ms CSV GlobalID Lookup (`csv_loader.py`):**
   - At startup, `build_gid_card_map()` decompresses Supercell LZMA-compressed CSVs in `csv_logic/`:
     - `26000000 + row_idx` -> `spells_characters.csv` (`troop`)
     - `27000000 + row_idx` -> `spells_buildings.csv` (`building`)
     - `28000000 + row_idx` -> `spells_other.csv` (`spell`)
   - Note: Supercell `.csv` files use a custom LZMA header (`0x5d`) missing the 4 high bytes of the 64-bit uncompressed size; `decompress_sc_csv()` inserts `b"\x00\x00\x00\x00"` at byte offset 9 before calling `lzma.decompress()`.
   - During scanning/polling, `card_gid` at `+0xAC` is looked up directly in `self._gid_cards`.

2. **Fallback — Persistent ADB Guest Resolver (`guest_resolver.py`):**
   - If `+0xAC` is not in `_gid_cards` (and the entity is not a `KingTower`), `GuestNameResolver.resolve(data_ptr)` reads `LogicCharacterData` (`+0x48`) from guest memory.
   - Uses **one persistent `adb -s emulator-5554 shell` -> `su` pipe** invoking `/data/local/tmp/mr /proc/<pid>/mem <hex_addr> | base64` to avoid repeated `su` toast notifications.
   - Decodes Supercell's Small String Optimization (SSO) layout at `+0x28` (`slen`) and `+0x30` (inline ASCII for `1 <= slen <= 7`, or `uint64` string pointer for `8 <= slen <= 64`).

---

## 4. WebSocket Server & Clients

`ControlServer` (`server.py`) runs an `aiohttp` server on `127.0.0.1:8799`:
- `GET /` serves `dashboard.html`.
- `GET /ws` upgrades to WebSocket and registers the client.
- **Server -> Client (`30 Hz`):**
  - `{"type": "state", "attached": bool, "pid": int|null, "vptr_char": str|null, "my_team": int, "tick_ms": float, "entity_count": int, "entities": [...], "match": {...}, "opponent": {...}}`
  - `{"type": "log", "ts": float, "level": "INFO"|"OK"|"WARN"|"SPAWN"|"DESPAWN", "msg": str}`
- **Client -> Server:**
  - `{"cmd": "start"}` / `{"cmd": "stop"}`
  - `{"cmd": "battle" | "ok" | "play_again" | "ability"}` -> executes `adb shell input tap <x> <y>` using `UI_TAPS` coordinates calibrated for `720x1280`.

### Overlay Client (`overlay_client.py`)
- Connects to `ws://127.0.0.1:8799/ws` in a background asyncio thread.
- Locates the LDPlayer window via Win32 `GetTopWindow` / `GetWindowThreadProcessId` (caching the `HWND` for O(1) per-frame `GetWindowRect` lookups) and hides itself whenever LDPlayer is minimized or closed.
- Applies `WS_EX_LAYERED | WS_EX_TRANSPARENT` (`0x80000 | 0x20`) with `#010101` color-key transparency so all mouse clicks pass straight through to LDPlayer.
