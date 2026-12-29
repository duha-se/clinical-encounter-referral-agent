# The Ministry of Health price list (`data/moh_services_ar.csv`)

## Source

The Israeli Ministry of Health price list, public data, **effective from 1 December 2026** (`effective_date`
2026-12-01 on every row). The Ministry publishes it in a Hebrew and an English version (the two `.xlsx` files, which
are not in git). `name_he` and `name_en` come from those; `name_ar` was added by machine translation.

A newer price list replaces this file; check the date before relying on a price or a code.

## Columns

UTF-8 with a BOM, one header line, 2,319 services. Codes are text and unique (`01996`, `L5378`): do not open and
save the file in a spreadsheet program, which drops leading zeros.

| Column | Meaning |
| --- | --- |
| `code` | the Ministry's service code |
| `name_he`, `name_en` | the service name as published |
| `name_ar` | Arabic name, **machine translated** |
| `price_A`, `price_B`, `price_C` | tariffs in whole shekels |
| `price_abroad` | the list's fourth tariff; read and checked, not shown by the application |
| `name_ar_source` | `machine_unreviewed` on every row |
| `effective_date` | 2026-12-01 |

## What to know before using it

- **The Arabic names are not medically reviewed.** The screen marks them as machine translation. The Hebrew and
  English names are the reference.
- **Tariffs A, B and C are rates between institutions, not what the patient pays.** Nothing computes a copay from
  them.
- 7 codes have a missing A/B/C tariff (empty field, shown as "not in the file"): J0582, J0622, J0652, L8268, L0552,
  G0024, G0026.
- 23 codes have tariffs of 0 (shown as "no tariff / free according to the file", never as a price).

## Loading and the search index

The loader (`moh_catalog.py`) reads `data/moh/moh_services_ar.csv` or `data/moh_services_ar.csv`, or the file named
by `RAFIQ_MOH_CSV`, and refuses the whole file if a row is doubtful. Without a file only the 12 curated services are
searched.

```
python -m services_guide.moh_catalog   # report: rows, unique codes, empty and zero prices
python -m services_guide.moh_index     # once: download multilingual-e5-small, build the vectors (minutes on a CPU)
```

The vectors are cached in `data/cache/` (or `RAFIQ_RAG_CACHE`), which is not in git. Without them search matches
words only. Git ignores everything under `data/` except this one CSV.
