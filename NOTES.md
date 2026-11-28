# Clash Royale Memory RE (LDPlayer 9)

## Prostředí
- Emulátor: LDPlayer 9 (`Ld9BoxHeadless.exe`, non-Hyper-V VirtualBox backend, 991× 2MB chunků = ~1.98 GB guest RAM)
- Hra: `com.supercell.clashroyale` v`160635013` (**nativní `x86_64`** — `split_config.x86_64.apk`)
- ADB: `emulator-5554` (root přes `su 0`)

## Ověřené struktury & offsety (v160635013 x86_64)
- `libg.so` je na disku chráněné (Promon), ale v host RAM `Ld9BoxHeadless.exe` leží rozbalené v plaintextu.
- **`LogicHitpointComponent`** (`vptr = 0x76386d0c63a0`):
  - `+0x00`: `vptr`
  - `+0x08`: `m_pParent` (`LogicCharacter*` / `LogicBuilding*`)
  - `+0x10`: `hp` (`int32`)
  - `+0x14`: `max_hp` (`int32`)
- **`LogicCharacter`** (auto-detekce přes anchor věží `(3500, 6500)` / `(14500, 6500)`):
  - `+0x00`: `vptr` (např. `0x76386d0c05b8`)
  - `+0x08`: `GlobalID` (`uint32`, `5000001+`)
  - `+0x10`: `LogicGameObjectManager*` (sdílený všemi entitami v zápase)
  - `+0x48`: `LogicCharacterData*` (unikátní podle typu jednotky/věže, např. `0x76383d860400` = Princess Tower)
  - `+0x78`: `Team` (`int32`: `1` = ME / Blue dole, `0` = ENEMY / Red nahoře)
  - `+0x7C`: `X` (`int32`, aréna `0..18000`)
  - `+0x80`: `Y` (`int32`, aréna `0..32000`, `0` = nahoře, `32000` = dole)

## Skripty
- [scan_mem.py](scan_mem.py) — Win32 `OpenProcess` / `ReadProcessMemory` wrapper pro `Ld9BoxHeadless.exe`
- [find_towers.py](find_towers.py) — skener HP struktur věží (`1890`/`1750`)
- [inspect_structs.py](inspect_structs.py) — výpis všech `LogicHitpointComponent` instancí
- [cr_overlay.py](cr_overlay.py) — auto-discover vptr + 30 FPS reader + průhledný click-through `tkinter` overlay (`--cli` nebo GUI)
