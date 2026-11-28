# System Architecture

> **Visual Diagram (Figma / FigJam):** [Clash Royale Memory Reader — Architecture](https://www.figma.com/board/nxmvJeq3Y1PBmfkOGOjyRJ)

Choose your reading level:
- **[Simple Mode](#simple-mode)** — Plain explanation of what each part does and how data moves from the emulator to your screen.
- **[Advanced Mode](#advanced-mode)** — Exact memory layout, threading model, SIMD scanning, card resolution, and WebSocket protocol.

---

## Simple Mode

Clash Royale runs inside LDPlayer 9 on your Windows PC. Because LDPlayer keeps the Android emulator's memory inside a normal Windows process (`Ld9BoxHeadless.exe`), this tool reads that memory directly from Windows—without installing hooks, Frida, or modified APKs inside Android.

### How it works in 4 steps

1. **Find the game in RAM (`detector.py`)**  
   Every time a match starts, the Princess Towers sit at fixed arena coordinates `(3500, 6500)` and `(14500, 6500)`. The scanner searches LDPlayer's RAM for those coordinates to lock onto the game's unit structures—even after game restarts.
2. **Read live match state at 250 Hz (`detector.py`)**  
   Once locked, a fast loop reads only the memory addresses of active towers, troops, spells, projectiles, and the King Tower (which holds elixir, your 4-card hand, next card, and both decks).
3. **Identify cards in 0 ms (`csv_loader.py` / `guest_resolver.py`)**  
   Each unit carries a card ID (`26M`–`28M`). The backend matches it against local game tables (`csv_logic/`) to get the card name and elixir cost immediately. If a unit isn't in those tables, a background ADB helper reads its name directly from guest memory.
4. **Display it live (`server.py` -> `dashboard.html` & `overlay_client.py`)**  
   A local web server streams the state 30 times per second over WebSocket to:
   - **Web Dashboard** (`http://127.0.0.1:8799`): 2D radar, live HP table, opponent elixir/card tracker, and event log.
   - **Desktop Overlay** (`overlay_client.py`): A transparent, click-through window drawn directly over LDPlayer.

```mermaid
flowchart LR
    A["LDPlayer 9 RAM\n(Ld9BoxHeadless.exe)"] -->|"ReadProcessMemory"| B["DetectorEngine\n(detector.py)"]
    C["Local CSV Tables\n(csv_logic/)"] -->|"Card names & costs"| B
    B -->|"30 Hz WebSocket"| D["ControlServer\n(server.py :8799)"]
    D --> E["Web Dashboard\n(dashboard.html)"]
    D --> F["Click-Through Overlay\n(overlay_client.py)"]
```

---

## Advanced Mode

### 1. Host-to-Guest Memory Model

When LDPlayer 9 runs without Hyper-V, its VirtualBox backend (`Ld9BoxHeadless.exe`) maps Android guest physical RAM into the host process as contiguous **2 MB (`2 * 1024 * 1024` bytes) `MEM_COMMIT | MEM_PRIVATE`** regions with page protections `0x02`, `0x04`, `0x20`, or `0x40`.

Although `libg.so` is packed on disk (Promon), the running `x86_64` code, vtables, and C++ `Logic*` objects reside in plaintext inside these 2 MB chunks. `DetectorEngine` accesses them via `kernel32.dll`:
- `OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)`
- `VirtualQueryEx` to collect all 2 MB `MEM_PRIVATE` base addresses
- `ReadProcessMemory` into pre-allocated `bytearray` buffers wrapped as NumPy `uint64` views

---

### 2. Two-Thread Scanning & Polling Pipeline

`DetectorEngine.start()` launches two daemon threads synchronized by `self.lock`:

#### Thread A: `_discover_loop` (VTable Anchor & Entity Discovery)
1. **ASLR-Invariant VTable Discovery (`_discover_vptr`):**
   - Fans out across up to **8 threads** (`ThreadPoolExecutor`) scanning 2 MB chunks for little-endian `<ii` pairs `(3500, 6500)` or `(14500, 6500)` at `+0x7C`.
   - Validates candidate headers: `+0x00` `vptr ∈ [0x700000000000, 0x7fffffffffff]`, `+0x08` `gid ∈ [5000000, 5000020]`, `+0x78` `team ∈ {0, 1}`.
   - Computes all sibling vtables from `vptr_char` using fixed binary deltas:
     - `vptr_king = vptr_char + 0xC88` (`DELTA_KING`)
     - `vptr_hp   = vptr_char + 0x5DE8` (`DELTA_HP`)
     - `vptr_aeo1 = vptr_char - 0x218` (`DELTA_AEO1`)
     - `vptr_aeo2 = vptr_char + 0x440` (`DELTA_AEO2`)
     - `vptr_proj = vptr_char + 0x790` (`DELTA_PROJ`)
2. **8-Thread NumPy SIMD Scan (`_scan_chunks_simd`):**
   - Evaluates a single vectorized `uint64` mask per 2 MB chunk:  
     `(a64 == vc) | (a64 == vk) | (a64 == vh) | (a64 == va1) | (a64 == va2) | (a64 == vp)`
   - **Full sweep (`0.45 s`):** Scans all 2 MB chunks and prunes despawned entities.
   - **Hot-chunk scan (`15 ms`):** Re-scans only chunks that recently held entities or HP components.
   - **HP Linking:** `LogicHitpointComponent` instances are bucketed by `parent_gva & 0xFFF` (guest page offset) and matched against entities sharing that page offset, using `max_hp >= 1700` to disambiguate towers from troops.

#### Thread B: `_fast_poll_loop` (~250 Hz State Poller)
- Sleeps `4 ms` between iterations (`time.sleep(0.004)`).
- Reads only known entity addresses (`0x300` bytes for `LogicKingTower`, `0x130` for all other entities) plus `0x1C` bytes at `hp_addr`.
- Updates:
  - **Team orientation (`orient_coords`):** `LogicKingTower` with `q_sz == 4` at `+0x228` identifies `my_team`. When `my_team == 0`, coordinates are rotated 180° (`ARENA_W - x`, `ARENA_H - y`).
  - **Match clock & phase:** Reads `match_ms` at `+0x128`, subtracts the `5500 ms` intro offset, and derives `1x` (`< 120s`), `2x` (`< 240s`), or `3x ELIXIR` (`>= 240s`) plus `BATTLE` / `OVERTIME` / `VICTORY` / `DEFEAT`.
  - **Elixir, hand & decks:** Reads `elixir_raw` at `+0x2F8` (`elixir_raw / 10000.0`), 8-card `deck_gids` at `+0x288`, 4-card hand indices via `hand_ptr` (`+0x210`), and next card via `q_ptr` (`+0x220`, throttled to `0.15 s`).

---

### 3. Two-Tier Card & Unit Resolution

| Tier | Mechanism | Latency | Source |
|---|---|---|---|
| **Primary** | Direct lookup of `+0xAC` `card_gid` (`26M` / `27M` / `28M`) in `self._gid_cards` | `0 ms` | [`csv_loader.py`](../csv_loader.py) |
| **Fallback** | Persistent `adb -s emulator-5554 shell` -> `su` pipe running `/data/local/tmp/mr /proc/<pid>/mem <addr> \| base64` | ~5–15 ms (cached) | [`guest_resolver.py`](../guest_resolver.py) |

- **Supercell LZMA Patching (`csv_loader.py`):** Supercell `.csv` files starting with `0x5d` omit the upper 4 bytes of the 64-bit uncompressed size field. `decompress_sc_csv()` inserts `b"\x00\x00\x00\x00"` at offset `9` before calling `lzma.decompress()`, then skips row 1 (type definitions).
- **SSO String Decoding (`guest_resolver.py`):** Reads `LogicCharacterData` (`+0x48`), extracts `slen` at `+0x28`, and reads inline ASCII at `+0x30` when `1 <= slen <= 7`, or dereferences the `uint64` pointer at `+0x30` when `8 <= slen <= 64`. A single persistent shell avoids Android `su` toast spam.

---

### 4. WebSocket Protocol & Clients

`ControlServer` ([`server.py`](../server.py)) runs `aiohttp` on `CR_HOST:CR_PORT` (default `127.0.0.1:8799`):

- **Endpoints:** `GET /` -> `dashboard.html`, `GET /ws` -> WebSocket stream.
- **Server -> Client (`30 Hz` pump + async event logs):**
  - `state`: `attached`, `pid`, `vptr_char`, `my_team`, `tick_ms`, `entity_count`, `entities[]`, `match` (`clock`, `phase`, `status`, `own_crowns`, `enemy_crowns`, `my_elixir`, `my_hand`, `next_card`, `my_deck`), `opponent` (`elixir`, `deck`, `recent`).
  - `log`: `ts`, `level` (`INFO` | `OK` | `WARN` | `SPAWN` | `DESPAWN`), `msg`.
- **Client -> Server commands:**
  - `{"cmd": "start"}` / `{"cmd": "stop"}`
  - `{"cmd": "battle" | "ok" | "play_again" | "ability"}` -> dispatches `adb shell input tap <x> <y>` using `UI_TAPS` (`720x1280` coordinates).

#### Win32 Click-Through Overlay (`overlay_client.py`)
- Consumes `ws://<CR_HOST>:<CR_PORT>/ws` on a background asyncio thread.
- Caches the LDPlayer `HWND` for O(1) `GetWindowRect` tracking and calls `root.withdraw()` when LDPlayer is minimized or closed.
- Sets `WS_EX_LAYERED | WS_EX_TRANSPARENT` (`0x80000 | 0x20`) with `#010101` color-key transparency so all mouse input passes directly through to the emulator.
