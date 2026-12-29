"""referral.schema.json v1.2 only adds: every v1.1 document stays valid, and unknown values need no invention."""
from __future__ import annotations

import pytest

from core.validate_schemas import validate
from tests.fixtures import valid_referral


@pytest.mark.parametrize("handoff_type", [1, 2, 3])
def test_a_v11_document_stays_valid(handoff_type):
    assert validate("referral", dict(valid_referral(handoff_type), schema_version="1.1")) == []


def test_unknown_values_and_the_optional_price_list_fields():
    doc = valid_referral()
    doc["copay"] = {"amount": None, "currency": "ILS", "exempt": None}
    doc["service"]["name_ar_source"] = "machine_unreviewed"
    doc["tariffs"] = {"price_A": 10, "price_B": 0, "price_C": None}
    for location in ({"name": "عند السكرتيرة", "languages": []}, {"name": "عند السكرتيرة", "languages": None},
                     {"name": "عند السكرتيرة"}):
        doc["service"]["locations"] = [location]
        assert validate("referral", doc) == [], location


@pytest.mark.parametrize("tariffs", [{"price_A": 1, "price_B": 2}, {"price_A": -1, "price_B": 2, "price_C": 3},
                                     {"price_A": "1", "price_B": 2, "price_C": 3},
                                     {"price_A": 1, "price_B": 2, "price_C": 3, "copay": 4}])
def test_tariffs_are_the_three_prices_or_null(tariffs):
    assert validate("referral", dict(valid_referral(), tariffs=tariffs))
