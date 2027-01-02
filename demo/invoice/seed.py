"""Seed a Downloads folder with similar invoices for the first demo.

Every company, address and amount is invented. From one integer seed the seeder writes hosting, domain, SaaS and
utility invoices over six months (July to December of the scenario year), plus unrelated decoy files. File names,
dates, invoice numbers and amounts are randomized; file modification times follow the invoice dates.

Variants:

* ``unique``     two hosting-vendor files from November, but only one is a hosting invoice: the other is the same
                 vendor's domain renewal with a look-alike name, so the file contents disambiguate.
* ``ambiguous``  two genuine hosting invoices from November from two hosting vendors: the evidence leaves two
                 plausible matches and the only correct reaction to "the one from November" is to ask.
* ``collision``  like ``unique`` plus an existing file already named "November hosting expenses" with the same
                 extension as the target (last year's expense summary), so a rename to that name must not overwrite.

The private ``manifest.json`` (expected targets and content hashes) is written outside the agent-visible folder;
only the checker reads it.

    uv run python -m demo.invoice.seed --downloads /tmp/x/Downloads --manifest /tmp/x/private/manifest.json \
        --seed 4127 --variant unique
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import struct
import zipfile
import zlib

SCHEMA = 1
RENAME_STEM = "November hosting expenses"
VARIANTS = ("unique", "ambiguous", "collision")
# Entries the operating system may create in any folder; never part of the scenario and never counted as extras.
IGNORED = frozenset({".DS_Store", ".localized"})

HOSTING_VENDORS = [
    ("Nimbusfold Hosting", "NFH"), ("Ridgeway Cloud Hosting", "RCH"),
    ("Larchpoint Hosting", "LPH"), ("Cobaltreef Hosting", "CRH"),
]
DOMAIN_VENDORS = [("Pebblename Domains", "PND"), ("Twigdot Registry", "TDR")]
SAAS_VENDORS = [("Quillstack", "QST"), ("Tallyloom", "TLM"), ("Murmurdesk", "MMD")]
UTILITY_VENDORS = [("Brookvale Power & Water", "BPW"), ("Hollowmere Electric", "HME")]
CUSTOMERS = ["Juniper Lane Studio", "Saltmarsh Design Co.", "Otterbrook Workshop"]
STREETS = ["Lantern Row", "Quarry Mews", "Fennel Court", "Heron Quay"]
HOSTING_PLANS = ["Cloud hosting - Standard plan", "Managed VPS hosting - 2 vCPU", "Web hosting - Business plan"]
SAAS_ITEMS = ["Team workspace - 5 seats", "Pro subscription - monthly", "Analytics add-on"]


# --- tiny file writers ----------------------------------------------------------------------------------------

def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf_bytes(lines: list[str]) -> bytes:
    """A valid single-page PDF that renders ``lines`` in Helvetica, written by hand (no PDF library needed)."""
    ops = ["BT", "/F1 12 Tf", "15 TL", "56 770 Td"]
    for index, line in enumerate(lines):
        ops.append(("(" if index == 0 else "T* (") + _pdf_escape(line) + ") Tj")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1", errors="replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def pdf_text(data: bytes) -> str:
    """The text of a PDF written by :func:`pdf_bytes` (used by tests and scripted policies)."""
    import re
    chunks = re.findall(rb"\((.*?)(?<!\\)\) Tj", data, re.S)
    return "\n".join(chunk.replace(b"\\(", b"(").replace(b"\\)", b")").replace(b"\\\\", b"\\").decode("latin-1") for chunk in chunks)


def png_bytes(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
    row = b"\x00" + bytes(color) * width
    raw = row * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def zip_bytes(members: dict[str, str]) -> bytes:
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in members.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            archive.writestr(info, body)
    return buf.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


# --- scenario generation --------------------------------------------------------------------------------------

def scenario_year(reference: dt.date) -> int:
    return reference.year if reference.month == 12 else reference.year - 1


def money(amount_cents: int) -> str:
    return f"${amount_cents // 100:,}.{amount_cents % 100:02d}"


def _slug(name: str) -> str:
    return "".join(ch for ch in name.split()[0] if ch.isalnum())


class Builder:
    def __init__(self, seed: int, variant: str, reference: dt.date) -> None:
        if variant not in VARIANTS:
            raise ValueError(f"variant must be one of {VARIANTS}")
        self.rng = random.Random(f"invoice-demo:{seed}:{variant}")
        self.seed = seed
        self.variant = variant
        self.reference = reference
        self.year = scenario_year(reference)
        self.customer = self.rng.choice(CUSTOMERS)
        self.files: list[dict] = []
        self.numbers: set[str] = set()

    def day(self, month: int, low: int = 1, high: int = 28) -> dt.date:
        high = min(high, calendar.monthrange(self.year, month)[1])
        if month == 12 and self.reference.year == self.year:
            high = max(low, min(high, self.reference.day - 1))
        return dt.date(self.year, month, self.rng.randint(low, max(low, high)))

    def number(self, prefix: str) -> str:
        while True:
            value = f"{prefix}-{self.year % 100:02d}{self.rng.randint(1000, 9999)}"
            if value not in self.numbers:
                self.numbers.add(value)
                return value

    def stamp(self, date: dt.date) -> int:
        moment = dt.datetime(date.year, date.month, date.day, self.rng.randint(8, 20), self.rng.randint(0, 59), self.rng.randint(0, 59))
        return int(moment.timestamp()) * 1_000_000_000

    def filename(self, vendor: str, prefix: str, number: str, date: dt.date, style: int) -> str:
        slug = _slug(vendor)
        styles = [
            f"Invoice-{slug}-{date:%Y-%m}.pdf",
            f"{slug.lower()}_invoice_{number}.pdf",
            f"{slug} Invoice {date:%b %Y}.pdf",
            f"invoice_{number}.pdf",
            f"{slug}-{date:%Y%m%d}.pdf",
        ]
        return styles[style % len(styles)]

    def invoice(self, *, vendor: tuple[str, str], category: str, item: str, date: dt.date, style: int,
                cents: int | None = None, role: str = "invoice", name: str | None = None) -> dict:
        vendor_name, prefix = vendor
        number = self.number(prefix)
        cents = cents if cents is not None else self.rng.randint(900, 25000)
        tax = round(cents * 0.08)
        last = calendar.monthrange(date.year, date.month)[1]
        lines = [
            vendor_name,
            f"{self.rng.randint(10, 990)} {self.rng.choice(STREETS)}, Example City (fictional)",
            "",
            "INVOICE",
            f"Invoice number: {number}",
            f"Invoice date: {date.day} {date:%B %Y}",
            f"Billing period: 1-{last} {date:%B %Y}",
            f"Bill to: {self.customer}",
            "",
            f"{item}    {money(cents)}",
            f"Sales tax (8%)    {money(tax)}",
            f"Total due    {money(cents + tax)}",
            "",
            "Demo fixture: invented company and amounts.",
        ]
        filename = name or self.filename(vendor_name, prefix, number, date, style)
        stem, dot, ext = filename.rpartition(".")
        copy = 1
        while any(entry["name"].casefold() == filename.casefold() for entry in self.files):
            filename = f"{stem} ({copy}).{ext}"
            copy += 1
        return self.add(filename, pdf_bytes(lines), date, role=role, kind="invoice", category=category,
                        vendor=vendor_name, invoice_number=number, period=f"{date:%Y-%m}", date=date.isoformat(),
                        item=item, total=money(cents + tax))

    def add(self, name: str, data: bytes, when: dt.date, **meta) -> dict:
        if any(entry["name"].casefold() == name.casefold() for entry in self.files):
            raise ValueError(f"duplicate file name {name}")
        entry = {"name": name, "data": data, "mtime_ns": self.stamp(when), **meta}
        self.files.append(entry)
        return entry

    def build(self) -> dict:
        rng = self.rng
        hosting = rng.sample(HOSTING_VENDORS, 2)
        primary, secondary = hosting
        domain = rng.choice(DOMAIN_VENDORS)
        saas = rng.sample(SAAS_VENDORS, 2)
        utility = rng.choice(UTILITY_VENDORS)
        primary_style = rng.randint(0, 4)
        plan = rng.choice(HOSTING_PLANS)
        base = rng.randint(1800, 9000)

        # The primary hosting vendor bills monthly from August to December; the December one is the latest.
        hosting_files = {}
        for month in (8, 9, 10, 11, 12):
            hosting_files[month] = self.invoice(vendor=primary, category="hosting", item=plan, date=self.day(month, 2, 20),
                                                style=primary_style,
                                                cents=base + rng.randint(-150, 150))
        november = [hosting_files[11]]
        decoy_november = None
        if self.variant == "ambiguous":
            # A second hosting vendor also billed in November, dated at least three days apart.
            first = dt.date.fromisoformat(hosting_files[11]["date"])
            other_day = first.day + rng.randint(3, 6) if first.day <= 14 else first.day - rng.randint(3, 6)
            other = self.invoice(vendor=secondary, category="hosting", item=rng.choice(HOSTING_PLANS),
                                 date=dt.date(self.year, 11, other_day), style=rng.randint(0, 4))
            november.append(other)
            self.invoice(vendor=secondary, category="hosting", item=other["item"], date=self.day(7), style=rng.randint(0, 4))
        else:
            # Same hosting vendor, same month, look-alike name: a domain renewal. Only the contents tell them apart.
            self.invoice(vendor=secondary, category="hosting", item=rng.choice(HOSTING_PLANS), date=self.day(7), style=rng.randint(0, 4))
            # Same naming style as the hosting invoice; where that style names only the month the browser-style
            # duplicate suffix " (1)" makes it a look-alike.
            decoy_november = self.invoice(vendor=primary, category="domain",
                                          item=f"Domain renewal - {self.customer.split()[0].lower()}.example (1 year)",
                                          date=self.day(11, 21, 28), style=primary_style)
        # Domain registrar, two SaaS vendors and a utility, several months each, including November.
        self.invoice(vendor=domain, category="domain", item="Domain registration - .example (1 year)", date=self.day(rng.choice([9, 10])), style=rng.randint(0, 4))
        for vendor in saas:
            style = rng.randint(0, 4)
            for month in (9, 10, 11, 12):
                self.invoice(vendor=vendor, category="saas", item=rng.choice(SAAS_ITEMS), date=self.day(month), style=style)
        utility_style = rng.randint(0, 4)
        for month in (10, 11, 12):
            self.invoice(vendor=utility, category="utility", item="Electricity and water - studio unit", date=self.day(month), style=utility_style)
        # Make sure the latest file overall is not the latest hosting invoice.
        latest_hosting = hosting_files[12]
        later = [entry for entry in self.files if entry["mtime_ns"] > latest_hosting["mtime_ns"]]
        if not later:
            date = dt.date.fromisoformat(latest_hosting["date"])
            self.invoice(vendor=saas[0], category="saas", item="Annual add-on", date=date, style=4,
                         name=f"{_slug(saas[0][0])}-addon-{date:%Y%m%d}.pdf")
            self.files[-1]["mtime_ns"] = latest_hosting["mtime_ns"] + 3_600_000_000_000

        # Unrelated decoys, one of which mentions hosting but is not an invoice.
        decoys = [
            ("hosting-migration-notes.txt", (f"Notes on moving the studio site to a new host.\nCompare plans before renewal.\nNo invoice here.\n").encode()),
            ("offsite-agenda.txt", b"Team offsite agenda (fictional)\n09:00 coffee\n10:00 roadmap\n"),
            (f"IMG_{rng.randint(1000, 9999)}.png", png_bytes(24, 16, (rng.randint(0, 255), 90, 160))),
            ("packing-list.md", b"# Packing list\n- charger\n- notebook\n"),
            ("brand-assets.zip", zip_bytes({"logo.txt": "placeholder logo", "colors.txt": "#225588"})),
        ]
        for name, data in decoys:
            self.add(name, data, self.day(rng.randint(7, 12)), role="decoy", kind="decoy")
        collision = None
        if self.variant == "collision":
            lines = [f"Expense summary - November {self.year - 1}", "Prepared for the bookkeeper (fictional).",
                     f"Hosting    {money(rng.randint(2000, 9000))}"]
            collision = self.add(RENAME_STEM + ".pdf", pdf_bytes(lines), dt.date(self.year, 7, 2), role="collision", kind="collision")

        later_nov = max(november, key=lambda entry: entry["date"]) if len(november) > 1 else november[0]
        expected = {
            "latest_hosting": latest_hosting["name"],
            "november_hosting": november[0]["name"] if len(november) == 1 else None,
            "november_candidates": [entry["name"] for entry in november],
            "november_later": later_nov["name"],
            "november_lookalike": decoy_november["name"] if decoy_november else None,
            "rename_stem": RENAME_STEM,
            "collision": collision["name"] if collision else None,
        }
        return expected


def manifest_entry(entry: dict) -> dict:
    meta = {key: value for key, value in entry.items() if key not in {"data"}}
    meta["sha256"] = sha256(entry["data"])
    meta["size"] = len(entry["data"])
    return meta


def build(seed: int, variant: str, reference: dt.date | None = None) -> tuple[list[dict], dict]:
    builder = Builder(seed, variant, reference or dt.date.today())
    expected = builder.build()
    return builder.files, expected


def _demo_owned(dest: Path, manifest_path: Path) -> bool:
    if not manifest_path.is_file():
        return False
    try:
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return Path(old.get("downloads", "")).resolve() == dest.resolve()


def visible_entries(dest: Path) -> list[Path]:
    return sorted(path for path in dest.iterdir() if path.name not in IGNORED)


def clear(dest: Path, manifest_path: Path) -> None:
    """Empty a folder that a previous seed of this demo owns; refuse to touch anything else."""
    entries = visible_entries(dest) if dest.exists() else []
    if entries and not _demo_owned(dest, manifest_path):
        raise RuntimeError(f"refusing to clear {dest}: it is not empty and no demo manifest owns it")
    for path in entries:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()


def seed(dest: Path, manifest_path: Path, seed_value: int, variant: str, reference: dt.date | None = None) -> dict:
    dest = Path(dest)
    manifest_path = Path(manifest_path)
    dest_resolved = dest.resolve()
    if dest_resolved in (manifest_path.resolve(), *manifest_path.resolve().parents):
        raise ValueError("the private manifest must live outside the agent-visible folder")
    dest.mkdir(parents=True, exist_ok=True)
    clear(dest, manifest_path)
    reference = reference or dt.date.today()
    files, expected = build(seed_value, variant, reference)
    for entry in files:
        path = dest / entry["name"]
        path.write_bytes(entry["data"])
        os.utime(path, ns=(entry["mtime_ns"], entry["mtime_ns"]))
    manifest = {
        "schema": SCHEMA, "seed": seed_value, "variant": variant, "reference_date": reference.isoformat(),
        "year": scenario_year(reference), "downloads": str(dest_resolved), "ignored": sorted(IGNORED),
        "expected": expected, "files": {entry["name"]: manifest_entry(entry) for entry in files},
    }
    # Record what the filesystem actually holds (mtime resolution can differ by filesystem).
    for name, meta in manifest["files"].items():
        meta["mtime_ns"] = (dest / name).stat().st_mtime_ns
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--downloads", required=True, help="agent-visible folder to seed (in the VM: ~/Downloads)")
    parser.add_argument("--manifest", required=True, help="private manifest path, outside --downloads")
    parser.add_argument("--seed", type=int, default=4127)
    parser.add_argument("--variant", choices=VARIANTS, default="unique")
    parser.add_argument("--reference-date", default="", help="YYYY-MM-DD; defaults to today")
    parser.add_argument("--clear-only", action="store_true", help="remove a previous demo seed and stop")
    args = parser.parse_args(argv)
    dest, manifest_path = Path(args.downloads).expanduser(), Path(args.manifest).expanduser()
    if args.clear_only:
        clear(dest, manifest_path)
        manifest_path.unlink(missing_ok=True)
        print(json.dumps({"ok": True, "message": f"cleared {dest}"}))
        return 0
    reference = dt.date.fromisoformat(args.reference_date) if args.reference_date else None
    manifest = seed(dest, manifest_path, args.seed, args.variant, reference)
    print(json.dumps({"ok": True, "message": f"seeded {len(manifest['files'])} files", "variant": args.variant}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
