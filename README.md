# Clash Royale Memory Reader

[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6.svg?logo=windows&logoColor=white)](#requirements)
[![Emulator](https://img.shields.io/badge/Emulator-LDPlayer%209%20(x86__64)-FF6F00.svg)](#requirements)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

A **zero-injection, external host-memory reader** for Clash Royale running inside **LDPlayer 9** (`Ld9BoxHeadless.exe`).  
Instead of hooking functions or injecting Frida/Xposed inside Android, this project reads the emulator's unencrypted guest RAM directly from Windows using `ReadProcessMemory` and an **8-thread NumPy SIMD** scanner—exposing a **250 Hz** state engine, a **30 Hz WebSocket dashboard**, and a **transparent click-through Win32 overlay**.

> **Disclaimer:** This project is strictly for **reverse-engineering research, educational purposes, and local telemetry analysis**. Do not use it to gain an unfair advantage in online multiplayer matches or violate Supercell's Terms of Service.

---

## Key Features

- **Zero-Hook Host-Memory Engine ([`detector.py`](detector.py))**
  - Attaches to `Ld9BoxHeadless.exe` via Win32 `OpenProcess` (`PROCESS_VM_READ | PROCESS_QUERY_INFORMATION`) and enumerates VirtualBox's `2 MB` `MEM_PRIVATE` guest RAM chunks.
  - **ASLR-Invariant VTable Discovery:** Locates `LogicCharacter`'s vtable pointer using Princess Tower coordinate anchors `(3500, 6500)` / `(14500, 6500)` and derives `LogicKingTower`, `LogicHitpointComponent`, `AreaEffectObject` (spells), and `Projectile` vtables via fixed relative deltas.
  - **8-Thread NumPy SIMD Scanner + 250 Hz Poller:** Runs full sweeps every `0.45 s`, hot-chunk scans every `15 ms`, and polls known entity addresses every `4 ms` (`~250 Hz`).
- **Exact Match, Elixir & Card Telemetry**
  - **All 6 Towers & Live Units:** Tracks `MY`/`ENEMY` Princess & King Towers, troops, spells, and projectiles with live HP, shield HP, Z-height (`is_air`), card level, and `18x32` tile / `1280x720` coordinates.
  - **Exact Elixir, Hand & Deck State:** Reads `LogicKingTower` memory directly for exact player & opponent elixir (`/ 10000.0`), current 4-card hand, next card in queue, and 8-card deck GlobalIDs.
  - **0 ms Card Resolution ([`csv_loader.py`](csv_loader.py)):** Decompresses Supercell LZMA `.csv` tables (`csv_logic/`) to resolve `+0xAC` `card_gid` (`26M` / `27M` / `28M`) instantaneously, with a persistent `adb shell` + `su` fallback ([`guest_resolver.py`](guest_resolver.py)) for unmapped `LogicCharacterData*` pointers.
- **Web Dashboard ([`dashboard.html`](dashboard.html)) & Transparent Overlay ([`overlay_client.py`](overlay_client.py))**
  - **Web Console (`http://127.0.0.1:8799`):** Live `18x32` 2D arena radar, entity HP table, opponent elixir & played-card tracker, real-time spawn/despawn log, and optional ADB tap controls (`BATTLE`, `OK`, `PLAY AGAIN`, `ABILITY`).
  - **Click-Through Desktop Overlay:** Borderless, `always-on-top`, `WS_EX_LAYERED | WS_EX_TRANSPARENT` Tkinter window that tracks the LDPlayer window and hides automatically when minimized.

---

## Architecture

```mermaid
flowchart LR
    subgraph LDPlayer["LDPlayer 9 (Ld9BoxHeadless.exe)"]
        RAM["Guest RAM (2 MB MEM_PRIVATE chunks)"]
        CR["Clash Royale x86_64 (libg.so in RAM)"]
        MR["/data/local/tmp/mr (optional fallback)"]
    end

    subgraph Host["Host Python Backend (Windows)"]
        DET["DetectorEngine (detector.py)<br/>8-thread SIMD scan + 250 Hz poll"]
        CSV["CSV Loader (csv_loader.py)<br/>LZMA spells_*.csv -> GID map"]
        RES["GuestNameResolver (guest_resolver.py)<br/>Persistent adb su pipe"]
        SRV["ControlServer (server.py)<br/>aiohttp HTTP + WS @ 30 Hz"]
    end

    subgraph Clients["UI Clients"]
        WEB["Web Dashboard (dashboard.html)<br/>http://127.0.0.1:8799"]
        OVL["Desktop Overlay (overlay_client.py)<br/>Click-through Win32 Tkinter"]
    end

    RAM -->|ReadProcessMemory| DET
    CSV -->|0 ms card_gid lookup| DET
    DET -->|fallback data_ptr| RES
    RES -->|adb shell su| MR
    DET -->|30 Hz snapshot & logs| SRV
    SRV <-->|WebSocket /ws| WEB
    SRV -->|WebSocket /ws| OVL
```

- Architecture (Simple & Advanced modes): **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**
- Interactive Figma / FigJam Diagram: **[Clash Royale Memory Reader — Architecture](https://www.figma.com/board/nxmvJeq3Y1PBmfkOGOjyRJ)**
- Verified struct layouts, vtable deltas & re-offsetting guide: **[docs/MEMORY_OFFSETS.md](docs/MEMORY_OFFSETS.md)**

---

## Requirements

| Component | Requirement |
|---|---|
| **OS** | Windows 10 / 11 |
| **Emulator** | **LDPlayer 9** using standard VirtualBox backend (`Ld9BoxHeadless.exe`, **Hyper-V disabled**) |
| **Game** | Clash Royale (`com.supercell.clashroyale`, **native `x86_64`**, tested on `v160635013`) |
| **Python** | Python 3.10+ (tested on 3.14) with `tkinter` (bundled with standard Windows Python) |
| **Packages** | `aiohttp`, `numpy`, `psutil` (via `requirements.txt`) |
| **Optional (ADB)** | Android Platform Tools (`adb.exe` on `PATH` or via `.env`) + root in LDPlayer for fallback name resolution & dashboard tap buttons |

---

## Setup & Configuration

1. **Clone the repository:**
   ```bash
   git clone https://github.com/28zyx/clash-royale-memory-reader.git
   cd clash-royale-memory-reader
   ```

2. **Create a virtual environment & install dependencies:**
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

3. **Configure environment variables (optional):**
   Copy [`.env.example`](.env.example) to `.env` and adjust any values as needed (`.env` is gitignored):
   ```bash
   copy .env.example .env
   ```
   Available variables in [`config.py`](config.py):
   - `CR_HOST` / `CR_PORT` — Server bind address and port (default: `127.0.0.1:8799`)
   - `CR_ADB_PATH` — Path to `adb.exe` (defaults to `adb` from system `PATH`)
   - `CR_ADB_SERIAL` — Target emulator serial (default: `emulator-5554`)
   - `CR_CSV_DIR` — Path to Supercell `csv_logic/` folder (default: `./csv_logic`)
   - `CR_GUEST_MR_PATH` — Guest memory reader binary path (default: `/data/local/tmp/mr`)

4. **Verify `csv_logic/` tables:**
   Ensure `csv_logic/spells_characters.csv`, `csv_logic/spells_buildings.csv`, and `csv_logic/spells_other.csv` are present for `0 ms` card name and elixir cost resolution.

---

## Usage

1. **Launch LDPlayer 9** and open **Clash Royale** (lobby or active match).
2. **Start the backend & web dashboard:**
   ```bash
   python main.py
   ```
   Open **`http://127.0.0.1:8799`** in your browser. `DetectorEngine` starts automatically and attaches to `Ld9BoxHeadless.exe`.
3. **Start the transparent click-through overlay:**
   Double-click [`start_overlay.bat`](start_overlay.bat) or run from a normal Windows desktop terminal:
   ```bash
   python overlay_client.py
   ```

---

## Project Structure

```text
clash-royale-memory-reader/
├── .github/
│   ├── ISSUE_TEMPLATE/
│   │   ├── bug_report.yml          # Bug report issue form
│   │   ├── offset_update.yml       # Broken offsets / game patch form
│   │   └── config.yml
│   └── PULL_REQUEST_TEMPLATE.md
├── docs/
│   ├── ARCHITECTURE.md             # Memory pipeline, threading & WS spec
│   └── MEMORY_OFFSETS.md           # Struct layouts, vtable deltas & RE guide
├── csv_logic/                      # Supercell LZMA-compressed card/unit tables
├── config.py                       # Centralized env & .env configuration
├── main.py                         # Entrypoint (starts ControlServer)
├── server.py                       # aiohttp HTTP + 30 Hz WebSocket server
├── detector.py                     # 8-thread SIMD scanner + 250 Hz poller
├── csv_loader.py                   # Supercell LZMA CSV decompressor & GID map
├── guest_resolver.py               # Persistent adb su fallback name resolver
├── dashboard.html                  # Live 18x32 arena radar & opponent tracker
├── overlay_client.py               # Click-through Win32 Tkinter overlay
├── start_overlay.bat               # Windows launcher for overlay_client.py
├── scan_mem.py                     # RE helper: Win32 memory & ELF scanner
├── find_towers.py                  # RE helper: tower HP pattern finder
├── inspect_structs.py              # RE helper: LogicHitpointComponent dumper
├── probe_tier_a.py                 # RE helper: 1.2s struct diffing tool
├── probe_remaining.py              # RE helper: LogicCard & troop micro-diffs
├── requirements.txt
├── .env.example
├── .gitignore
└── LICENSE
```

*(Note: `overlay.py` and `cr_overlay.py` are also included as legacy/standalone prototypes.)*

---

## Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| `Waiting for Ld9BoxHeadless.exe...` | Ensure LDPlayer 9 is running with **Hyper-V disabled** (VirtualBox backend). |
| Overlay window does not appear | Run `overlay_client.py` / `start_overlay.bat` in your active Windows desktop session so Win32 `GetTopWindow` can see LDPlayer. |
| Entities or HP missing after a game update | Game patch shifted offsets. Follow the [Re-Offsetting Guide](docs/MEMORY_OFFSETS.md#4-updating-offsets-after-a-game-patch) or open an **Offset Update** issue. |
| ADB tap buttons / fallback resolver do nothing | Verify `adb.exe` is in `PATH` or set `CR_ADB_PATH` in `.env`, and ensure `CR_ADB_SERIAL` matches `adb devices`. |

---

## Reporting Bugs & Broken Offsets

Found a bug or did a Clash Royale update break memory offsets?

- **General Bug / Crash / UI Issue:** Open a [**Bug Report**](../../issues/new?template=bug_report.yml)
- **Broken Offsets After Game Update:** Open a [**Broken Offsets Report**](../../issues/new?template=offset_update.yml) (ideally with output from `find_towers.py` / `probe_tier_a.py`)

If you'd like to contribute a fix, please check the [Pull Request Template](.github/PULL_REQUEST_TEMPLATE.md).
