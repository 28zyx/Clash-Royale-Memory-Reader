import csv
import io
import lzma
from pathlib import Path


def decompress_sc_csv(path: Path) -> list[dict]:
    raw = path.read_bytes()
    if raw[:1] == b"\x5d":
        fixed = raw[:9] + b"\x00\x00\x00\x00" + raw[9:]
        text = lzma.decompress(fixed).decode("utf-8", "ignore")
    else:
        text = raw.decode("utf-8", "ignore")
    lines = text.splitlines()
    if len(lines) < 3:
        return []
    # Row 0 = headers, Row 1 = types, Row 2+ = data
    reader = csv.reader(io.StringIO("\n".join([lines[0]] + lines[2:])))
    headers = next(reader)
    rows = []
    for row in reader:
        if not row or not row[0].strip():
            continue
        d = {headers[i]: (row[i] if i < len(row) else "") for i in range(len(headers))}
        rows.append(d)
    return rows


def build_gid_card_map(csv_dir: Path) -> dict[int, dict]:
    """Map Supercell card GlobalID (26M=chars, 27M=buildings, 28M=spells) -> {name, cost, kind}."""
    out = {}
    specs = [
        (26000000, "spells_characters.csv", "troop"),
        (27000000, "spells_buildings.csv", "building"),
        (28000000, "spells_other.csv", "spell"),
    ]
    for base_gid, fname, kind in specs:
        p = csv_dir / fname
        if not p.exists():
            continue
        for idx, r in enumerate(decompress_sc_csv(p)):
            name = r.get("Name", "").strip()
            cost_s = r.get("ManaCost", "").strip()
            cost = int(cost_s) if cost_s.isdigit() else 3
            if name:
                out[base_gid + idx] = {"name": name, "cost": cost, "kind": kind}
    return out


def build_unit_db(csv_dir: Path):
    """Build ordered lists of characters & buildings + elixir cost map from spells_*.csv."""
    # 1. Build char_name -> (card_name, elixir_cost) from spells_characters.csv & spells_buildings.csv
    cost_by_unit = {}
    for fname in ("spells_characters.csv", "spells_buildings.csv"):
        p = csv_dir / fname
        if not p.exists():
            continue
        for r in decompress_sc_csv(p):
            card = r.get("Name", "").strip()
            cost_s = r.get("ManaCost", "").strip()
            cost = int(cost_s) if cost_s.isdigit() else 3
            summon = r.get("SummonCharacter", "").strip() or r.get("SummonBuilding", "").strip() or card
            if summon:
                cost_by_unit[summon] = (card, cost)
            if card and card not in cost_by_unit:
                cost_by_unit[card] = (card, cost)

    # 2. Load characters.csv & buildings.csv in exact LogicDataTable row order
    tables = {}
    for key, fname in (("characters", "characters.csv"), ("buildings", "buildings.csv")):
        p = csv_dir / fname
        if not p.exists():
            tables[key] = []
            continue
        entries = []
        for r in decompress_sc_csv(p):
            name = r.get("Name", "").strip()
            card_name, cost = cost_by_unit.get(name, (name, 3))
            entries.append({"name": name, "card": card_name, "cost": cost})
        tables[key] = entries
    return tables


if __name__ == "__main__":
    base = Path(__file__).resolve().parent / "csv_logic"
    db = build_unit_db(base)
    for k, v in db.items():
        print(f"{k}: {len(v)} rows")
        for i, item in enumerate(v):
            if "Tower" in item["name"] or "Princess" in item["name"] or i < 5:
                print(f"  [{i:3d}] {item['name']:24s} -> card={item['card']:20s} cost={item['cost']}")
