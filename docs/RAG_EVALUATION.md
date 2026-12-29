# Plan suggestions over the MoH price list: evaluation

Cases: `tests/rag_eval_cases.json`. Run: `python -m services_guide.evaluate --failures`.
All notes are synthetic. The expected codes were chosen by the developer and **not reviewed by a clinician**.

## Result

| split | cases | top-1 before → after | top-5 recall before → after | wrong candidates after | "nothing to refer" cases showing something |
|---|---|---|---|---|---|
| dev (tuned on) | 41 | 36% → 100% | 28% → 98% | 0 of 49 | 0 of 8 |
| holdout | 18 | 29% → 100% | 25% → 100% | 0 of 23 | 0 of 4 |
| **fresh** (written after tuning) | 24 | 11% → **74%** | 9% → **70%** | 5 of 24 | 0 of 5 |

"Before" is matching of the 12 curated services only (no wrong candidates, because it offered very little).

**Read the `fresh` row.** The dev and holdout numbers are flattering: the same author wrote the cases and the
synonym list, so holdout was never really blind. `fresh` is small (24) and was also written by that author; it is
a better estimate, not a measurement of real clinical use.

## Effect of each step (all 59 dev + holdout cases)

| step | top-1 | recall@5 | wrong / shown | kept |
|---|---|---|---|---|
| whole statement to the index | 64% | 58% | 41/84 | reference |
| 1. split into requests, alone | 70% | 69% | 48/103 | not alone: more wrong |
| 2. synonym list | 89% | 76% | 35/92 | yes |
| 3. re-rank (similarity, words, share of the name, curated boost) | 89% | 76% | 35/92 | yes: no effect until step 4 |
| 4. relative cut-off (0.12) | 89% | 76% | 17/74 | yes |
| 1 again, with the cut-off tightened to 0.05 | 100% | 98% | 5/77 | yes |
| 5. filter by request type | 100% | 98% | one more wrong | no, removed |
| similarity-only candidates | 100% | 98% | no change | off |
| no look-alikes when an exact curated match covers the request | 100% | 98% | 0/72 | yes |

A cut-off of 0.03 gave fewer wrong candidates still (2 instead of 4 at that stage) with the same recall; 0.05 was
kept so that real variants are not hidden on so little evidence.

## Still wrong

| plan | problem |
|---|---|
| بדיקת אשלגן ונתרן בדם | potassium and sodium missed; offers the combined electrolytes code L4298 (may be fine: ask a clinician) |
| משטח מצוואר הרחם | Pap smear (88141) not found: the words differ from the official name |
| צילום קרקעית העין | fundus photography (92250, L2250) not found: "צילום" is translated to "radiologic" |
| سونار للخصيتين | scrotum ultrasound (76870) not found: no synonym for the organ |
| זריעת דם | blood culture (87040) not found: other wording than "תרבית" |
| ריפוי בדיבור | right code, plus three child-development variants |
| فحص حمض اليوريك بالدم | right code, plus "other fluids, excluding blood" |
| فحص ساحة الرؤية | one of the two visual field codes is cut by the relative cut-off |

The pattern: **what the synonym list does not say in the doctor's words is often not found.** It is empty rather
than wrong, and manual search remains. `fresh` was not used to fix these; after fixing them it stops being fresh.

## For a clinician

Cases marked `needs_human_check` are not scored:

| plan | question | proposed code |
|---|---|---|
| فحص نظر | an ophthalmologist visit, or a specific test? | L9275 |
| colonoscopy screening, high risk patient | who counts as "population at risk"? | 45378 |
| فحص سكر صائم | is the general blood glucose code right for fasting? | 82947 |
| כליות US | no kidney ultrasound found by name; abdominal US? | 76700 |
| stress echo | no code identified | none |
| استشارة تغذية | adult nutrition counselling? | 97802 |

Also to review: `services_guide/synonyms.json` (every line), the negation and "not a request" word lists in
`plan_search_config.json`, and every `expected` / `also_ok` code in the cases.
