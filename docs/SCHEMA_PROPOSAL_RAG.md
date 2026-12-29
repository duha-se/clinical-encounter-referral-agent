# Proposal: referral.schema.json fields for MoH price-list services

**For:** Duha (schema owner). **Status:** proposal only. `schemas/*.schema.json` is unchanged.

## Why

The doctor can now pick any of the 2,319 services of the MoH price list. The screen needs three things that
`referral.schema.json` v1.2 cannot hold (`additionalProperties: false`):

1. The three inter-institution tariffs (A, B, C), shown when Form 17 is needed.
2. Whether the Arabic name is a machine translation.
3. The full name, for the few names longer than 200 characters.

## What the API does until this is agreed

`GET /api/visits/{id}` and every step response carry an extra sibling of `referral`, derived on each read from
the price list and never stored:

```json
"referral_extras": {
  "name_ar_source": "machine_unreviewed",
  "full_name": {"ar": "…", "en": "…", "he": "…"},
  "tariffs": {
    "label": "تعرفات بين المؤسسات، مش دفع المريض",
    "currency": "ILS",
    "effective_date": "2026-12-01",
    "price_A": 100, "price_B": 90, "price_C": 100
  }
}
```

`tariffs` is `null` when Form 17 is not needed. A price that the list leaves empty is `null`. The numbers in the
example are made up.

Limit of this approach: the tariffs shown are those of the price list loaded **now**, not necessarily of the one
in force when the referral was made. Storing them in the referral would fix that.

## Proposed change (v1.3)

All new fields are optional, so v1.2 documents stay valid apart from `schema_version`.

```json
"service": {
  "properties": {
    "name_ar_source": {"enum": ["team_manual", "machine_unreviewed"]}
  }
},
"tariffs": {
  "type": "object",
  "additionalProperties": false,
  "required": ["basis", "currency", "effective_date", "price_A", "price_B", "price_C"],
  "properties": {
    "basis": {"const": "inter_institution"},
    "currency": {"const": "ILS"},
    "effective_date": {"type": "string", "format": "date"},
    "price_A": {"type": ["integer", "null"], "minimum": 0},
    "price_B": {"type": ["integer", "null"], "minimum": 0},
    "price_C": {"type": ["integer", "null"], "minimum": 0}
  }
}
```

`copay` stays as it is (`amount: null`). Tariffs are not a co-payment.

## Questions for Duha

1. Store the tariffs in the referral, or keep them derived in the API?
2. Should the name limit go from 200 to 300 characters (the longest official name is 243)? Today the referral
   holds the name cut with "…" and `full_name` carries the whole one.
3. Price-list services have `service_id = "moh_<code>"`. It fits the current pattern. Is the form acceptable?
