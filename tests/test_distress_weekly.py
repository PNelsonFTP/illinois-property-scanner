"""Whole-building condition and vacancy regressions from the weekly review."""

import pytest

from scanner.distress import calculate_score, detect_distress_signals, meets_publish_composite


@pytest.mark.parametrize("text", [
    "Redevelopment opportunity. The existing building requires rehab or demolition.",
    "This house needs a full rehab.",
    "STRUCTURE REQUIRES DEMOLITION!",
    "The entire home needs rehabilitation",
])
def test_required_building_work_is_a_condition_signal(text):
    record = {"description": {"text": text}, "dom": 6}
    result = detect_distress_signals(record)
    assert result["tags"] == ["needs-work"]
    assert result["meets_publish_composite"]
    assert calculate_score(record) == result["score_preview"] == 2
    assert meets_publish_composite([], text=text, score=2)


@pytest.mark.parametrize("text", [
    "Beautiful 2026 rehab. The home requires no rehabilitation.",
    "The building needs a rehab loan.",
    "Home requires demolition of the detached shed.",
    "The neighboring building requires rehab or demolition.",
    "If the house needs rehab, check with your lender.",
    "Home needs rehab?",
    "The garage needs demolition.",
])
def test_rehab_or_demolition_in_other_contexts_does_not_publish(text):
    result = detect_distress_signals({"notes": text})
    assert not result["meets_publish_composite"]
    assert "needs-work" not in result["tags"]


@pytest.mark.parametrize("text", [
    "Freshly remodeled, move-in ready home with a 2026 rehab, currently vacant.",
    "MOVE-IN READY AND QUICK CLOSE AVAILABLE! Beautifully maintained. Now vacant.",
    "Vacant, fully renovated home.",
    "Move in ready. Vacant for a quick close.",
])
def test_vacancy_cannot_override_turnkey_exclusion(text):
    result = detect_distress_signals({
        "notes": text, "list_price": 365900, "original_list_price": 369900,
        "price_reductions": 1,
    })
    assert result["excluded_as_flip"]
    assert not result["meets_publish_composite"]


@pytest.mark.parametrize("text", [
    "Vacant home.",
    "Vacant and not move-in ready.",
    "Vacant, isn't turnkey.",
    "Vacant and fully renovated. Foreclosure.",
    "Move-in ready, vacant, sold AS-IS.",
])
def test_vacancy_without_turnkey_claim_or_with_harder_evidence_still_publishes(text):
    assert detect_distress_signals({"notes": text})["meets_publish_composite"]


def test_price_cut_still_subject_to_turnkey_exclusion():
    record = {"list_price": 260000, "original_list_price": 300000}
    assert detect_distress_signals(record)["meets_publish_composite"]
    for text in ("Turnkey home.", "Vacant turnkey home."):
        result = detect_distress_signals({**record, "notes": text})
        assert result["excluded_as_flip"]
        assert not result["meets_publish_composite"]
