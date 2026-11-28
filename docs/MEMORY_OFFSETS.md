# Memory Offsets & Reverse Engineering Reference

All offsets below were verified against **Clash Royale `v160635013` (`com.supercell.clashroyale`, native `x86_64`)** running inside **LDPlayer 9 (`Ld9BoxHeadless.exe`)**.

---

## 1. ASLR-Invariant VTable Deltas

Rather than hardcoding ASLR-dependent addresses, `DetectorEngine` locates `vptr_char` (`LogicCharacter`) dynamically at runtime and computes all other vtable pointers via fixed offsets:

| Symbol | Relative Offset from `vptr_char` | Role |
|---|---|---|
| `vptr_char` | `+0x0` | `LogicCharacter` (troops & Princess Towers) |
| `vptr_king` | `+0xC88` (`DELTA_KING`) | `LogicKingTower` |
| `vptr_hp` | `+0x5DE8` (`DELTA_HP`) | `LogicHitpointComponent` |
| `vptr_aeo1` | `-0x218` (`DELTA_AEO1`) | `LogicAreaEffectObject` (spells variant 1) |
| `vptr_aeo2` | `+0x440` (`DELTA_AEO2`) | `LogicAreaEffectObject` (spells variant 2) |
| `vptr_proj` | `+0x790` (`DELTA_PROJ`) | `LogicProjectile` |

---

## 2. Verified Struct Layouts

### `LogicCharacter` / Entity Base (`0x130` bytes polled)
| Offset | Type | Field | Notes |
|---|---|---|---|
| `+0x00` | `uint64` | `vptr` | Matches one of the entity vtables above |
| `+0x08` | `uint32` | `gid` | Instance GlobalID (`5000000+` troops/towers, `3000000+` spells, `4000000+` projectiles) |
| `+0x10` | `uint64` | `LogicGameObjectManager*` | Shared manager pointer across all entities in the match (from `NOTES.md`) |
| `+0x48` | `uint64` | `data_ptr` | `LogicCharacterData*` (guest pointer `0x700000000000..0x7fffffffffff`) |
| `+0x78` | `int32` | `team` | `0` or `1` (compared against `my_team`) |
| `+0x7C` | `int32` | `x` | Arena X coordinate (`0..18000`, `1 tile = 1000`) |
| `+0x80` | `int32` | `y` | Arena Y coordinate (`0..32000`, `1 tile = 1000`) |
| `+0x8C` | `int32` | `z_height` | Air height (`z_height > 0` -> `is_air = True`) |
| `+0xAC` | `uint32` | `card_gid` | Card GlobalID (`26000000..29000000`) for instant CSV lookup |
| `+0x120` | `int32` | `lvl_raw` | Zero-based card level (`level = lvl_raw + 1`) |
| `+0x128` | `uint32` | `match_ms` | Elapsed match timer in milliseconds (includes ~`5500 ms` intro delay) |

### `LogicKingTower` Extensions (`0x300` bytes polled)
| Offset | Type | Field | Notes |
|---|---|---|---|
| `+0x210` | `uint64, uint32, uint32` | `hand_ptr, h_cap, h_sz` | Guest array of 4 `int32` indices into `deck_gids` |
| `+0x220` | `uint64, uint32, uint32` | `q_ptr, q_cap, q_sz` | Next-card queue (`q_sz == 4` uniquely identifies the local player's `KingTower` and `my_team`) |
| `+0x288` | `uint32[8]` | `deck_gids` | 8 card GlobalIDs (`26M..29M`) for that player's deck |
| `+0x2E8` | `uint64, uint32, uint32` | `cards_ptr, c_cap, c_sz` | Pointer array to `LogicCard` objects (probed in `probe_remaining.py`) |
| `+0x2F8` | `int32` | `elixir_raw` | Exact elixir scaled by `10000` (`elixir = elixir_raw / 10000.0`, valid `0..105000`) |

### `LogicHitpointComponent` (`0x1C`–`0x20` bytes)
| Offset | Type | Field | Notes |
|---|---|---|---|
| `+0x00` | `uint64` | `vptr` | Equals `vptr_hp` |
| `+0x08` | `uint64` | `parent_gva` | Guest virtual address of parent `LogicCharacter*` / `LogicBuilding*` |
| `+0x10` | `int32` | `hp` | Current hitpoints |
| `+0x14` | `int32` | `max_hp` | Maximum hitpoints (valid range `1..24999`) |
| `+0x18` | `int32` | `shield_hp` | Shield hitpoints (`max(0, shield_hp)`) |

### `LogicCharacterData` (Guest-Side String Layout)
| Offset | Type | Field | Notes |
|---|---|---|---|
| `+0x28` | `uint32` | `slen` | ASCII string length |
| `+0x30` | `char[7]` or `uint64` | `name` | Inline ASCII if `1 <= slen <= 7`; guest `char*` pointer if `8 <= slen <= 64` |

---

## 3. GlobalID & Coordinate Conventions

- **Instance GIDs:**
  - `3000000..3050000`: Spells (`AreaEffectObject`)
  - `4000000..4050000`: Projectiles
  - `5000000..5050000`: Troops & Towers (`5000000` / `5000003` for King Towers; `5000000..5000020` for tower anchor discovery)
- **Card GIDs (`+0xAC` / `+0x288`):**
  - `26000000+`: `spells_characters.csv`
  - `27000000+`: `spells_buildings.csv`
  - `28000000+`: `spells_other.csv`
- **Arena Coordinates:**
  - Raw arena bounds: `X ∈ [0, 18000]`, `Y ∈ [0, 32000]` (`18x32` tiles, `1000` units/tile).
  - Viewer orientation (`orient_coords`): when `my_team == 0`, coordinates are rotated 180° (`ARENA_W - x`, `ARENA_H - y`) so the local player is always at the bottom (`Y = 32000`) and the opponent at the top (`Y = 0`).

---

## 4. Updating Offsets After a Game Patch

If a Clash Royale update shifts struct layouts or vtable deltas, use the included RE scripts while inside a Training Camp match:

1. **Verify 2 MB guest chunks & ELF headers:**
   ```bash
   python scan_mem.py
   ```
2. **Locate Princess Tower HP structs (`1890` / `1750`):**
   ```bash
   python find_towers.py
   ```
   Check the printed `guest_ptrs` and `near_ints` to confirm `LogicHitpointComponent` layout and `vptr_hp`.
3. **Inspect all `LogicHitpointComponent` instances:**
   Update `VPTR_HP` in `inspect_structs.py` and run:
   ```bash
   python inspect_structs.py
   ```
4. **Diff `LogicKingTower` and Troops over 1.2 seconds:**
   ```bash
   python probe_tier_a.py
   python probe_remaining.py
   ```
   Look for the changing `elixir_raw` (`+0x2F8`), `match_ms` (`+0x128`), and `deck_gids` (`+0x288`) offsets, then update `detector.py`.
