"""The Ministry of Health price list (CSV), loaded read-only into memory.

The CSV is committed (``services_guide/data/moh_services_ar.csv``, see MOH_DATA.md). Without
it the Services Guide works as before, on the 12 curated services only.

Facts about the file that the code must respect:

* A code is text (``01996``, ``L5378``). It is never turned into a number.
* ``name_ar`` is a machine translation that nobody reviewed
  (``name_ar_source = machine_unreviewed``). The screen says so.
* ``price_A`` / ``price_B`` / ``price_C`` are tariffs between institutions, not
  what the patient pays. Nothing here computes a co-payment or picks a tariff.
* An empty price stays empty (``None``). It is never guessed or filled in.

Report on the loaded file::

    python -m services_guide.moh_catalog
"""
from __future__ import annotations

import csv
import functools
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

DATA_DIR = Path(__file__).resolve().parent / "data"
CSV_PATHS = (DATA_DIR / "moh" / "moh_services_ar.csv", DATA_DIR / "moh_services_ar.csv")
CSV_ENV = "RAFIQ_MOH_CSV"
EXPECTED_ROWS = 2319  # the list effective 01/12/2026; a different count is reported, not hidden

SERVICE_ID_PREFIX = "moh_"
MOH_SOURCE_NAME = (
    "Ministry of Health Price List for Ambulatory and Hospitalization Services, effective 01/12/2026"
)
MACHINE_TRANSLATED = "machine_unreviewed"
TARIFF_FIELDS = ("price_A", "price_B", "price_C")
PRICE_FIELDS = TARIFF_FIELDS + ("price_abroad",)
COLUMNS = ("code", "name_he", "name_en", "name_ar") + PRICE_FIELDS + ("name_ar_source", "effective_date")

_CODE_RE = re.compile(r"[A-Za-z0-9]{1,16}")
_PRICE_RE = re.compile(r"[0-9]{1,9}")


class MohTableError(RuntimeError):
    """The price list exists but cannot be trusted (wrong columns, duplicate code, bad value)."""


@dataclass(frozen=True)
class MohService:
    code: str
    name: Mapping[str, str]                  # ar, he, en
    prices: Mapping[str, int | None]         # PRICE_FIELDS, in shekels as published
    name_ar_source: str
    effective_date: str

    @property
    def service_id(self) -> str:
        return SERVICE_ID_PREFIX + self.code

    def code_entry(self) -> dict[str, Any]:
        """Same shape as a curated catalog code. The file carries no URL or check date: ``unverified``."""
        return {"authority": "MOH", "code": self.code, "verification_status": "unverified",
                "source_name": MOH_SOURCE_NAME, "source_url": None, "verified_on": None}


@dataclass(frozen=True)
class MohTable:
    services: tuple[MohService, ...]
    by_code: Mapping[str, MohService]

    def get(self, code: str) -> MohService | None:
        return self.by_code.get(code)


def find_csv() -> Path | None:
    configured = os.environ.get(CSV_ENV)
    if configured is not None:
        path = Path(configured)
        return path if path.is_file() else None
    return next((p for p in CSV_PATHS if p.is_file()), None)


def load_table(path: str | Path) -> MohTable:
    """Read and check the whole file. Any doubtful row refuses the whole table."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = [c for c in COLUMNS if c not in (reader.fieldnames or ())]
            if missing:
                raise MohTableError(f"missing columns: {', '.join(missing)}")
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise MohTableError(f"cannot read the price list ({type(exc).__name__})") from None

    services: list[MohService] = []
    by_code: dict[str, MohService] = {}
    for number, row in enumerate(rows, start=2):
        if any(row[c] is None for c in COLUMNS):
            raise MohTableError(f"line {number}: too few fields")
        code = row["code"].strip()
        if not _CODE_RE.fullmatch(code):
            raise MohTableError(f"line {number}: invalid code")
        if code in by_code:
            raise MohTableError(f"line {number}: duplicate code {code}")
        names = {lang: row[f"name_{lang}"].strip() for lang in ("ar", "he", "en")}
        if not all(names.values()):
            raise MohTableError(f"line {number}: empty name")
        prices: dict[str, int | None] = {}
        for field in PRICE_FIELDS:
            value = row[field].strip()
            if value and not _PRICE_RE.fullmatch(value):
                raise MohTableError(f"line {number}: {field} is not a whole number")
            prices[field] = int(value) if value else None
        service = MohService(code, MappingProxyType(names), MappingProxyType(prices),
                             row["name_ar_source"].strip(), row["effective_date"].strip())
        services.append(service)
        by_code[code] = service
    if not services:
        raise MohTableError("the price list is empty")
    return MohTable(tuple(services), MappingProxyType(by_code))


@functools.lru_cache(maxsize=4)
def _cached(path: str, mtime_ns: int, size: int) -> MohTable:
    return load_table(path)


def default_table() -> MohTable | None:
    """The local price list, or ``None`` when the file is not there. A damaged file raises ``MohTableError``."""
    path = find_csv()
    if path is None:
        return None
    stat = path.stat()
    return _cached(str(path), stat.st_mtime_ns, stat.st_size)


def available_table() -> MohTable | None:
    """Like ``default_table`` but a damaged file also gives ``None`` (no MoH code is then accepted)."""
    try:
        return default_table()
    except MohTableError:
        return None


def report(table: MohTable) -> str:
    """Row count, code uniqueness, and every empty or zero price, by code."""
    lines = [f"rows: {len(table.services)} (expected {EXPECTED_ROWS}: "
             f"{'OK' if len(table.services) == EXPECTED_ROWS else 'DIFFERENT'})",
             f"unique codes: {len(table.by_code)}"]
    for field in PRICE_FIELDS:
        empty = [s.code for s in table.services if s.prices[field] is None]
        zero = [s.code for s in table.services if s.prices[field] == 0]
        lines.append(f"{field}: {len(empty)} empty {' '.join(empty)}".rstrip())
        lines.append(f"{field}: {len(zero)} zero {' '.join(zero)}".rstrip())
    sources = sorted({s.name_ar_source for s in table.services})
    dates = sorted({s.effective_date for s in table.services})
    lines.append(f"name_ar_source: {', '.join(sources)}")
    lines.append(f"effective_date: {', '.join(dates)}")
    return "\n".join(lines)


def main() -> int:
    path = find_csv()
    if path is None:
        print("price list not found (services_guide/data/)", file=sys.stderr)
        return 1
    print(report(load_table(path)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
