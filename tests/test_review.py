"""Tests for the review desk (审版席): licences and co-hold safety."""

import pytest

from privacy_desk.ledger import Ledger
from privacy_desk.model import Constraint, PrivacyError, WeekConfig
from privacy_desk.review import PageVersion, ReviewDesk


def _config(week_id="T"):
    return WeekConfig(
        week_id=week_id,
        households=("甲", "乙", "丙"),
        groups={"北翼": ("甲", "乙"), "整层": ("甲", "乙", "丙")},
        protected=("甲", "乙", "丙"),
    )


def _desk(*, correction=False, exact_b=True):
    config = _config()
    ledger = Ledger()
    ra = ledger.record(
        week="T", group="北翼",
        constraint=Constraint.exact(("甲", "乙"), 1), origin="mailed",
    )
    b_con = (
        Constraint.exact(("甲", "乙", "丙"), 1)
        if exact_b
        else Constraint.range(("甲", "乙", "丙"), 1, 2)
    )
    rb = ledger.record(week="T", group="整层", constraint=b_con, origin="mailed")
    if correction:
        ledger.record(
            week="T", group="北翼",
            constraint=Constraint.range(("甲", "乙"), 0, 1), origin="correction",
        )
    pages = [
        PageVersion("A", "v1", "北翼", ra.constraint, ra.receipt_id),
        PageVersion("B", "v1", "整层", rb.constraint, rb.receipt_id),
    ]
    return ReviewDesk(ledger=ledger, config=config, pages=pages), config, ledger


def test_legal_pages_alone_and_together_range_b():
    review, _, _ = _desk(exact_b=False)
    assert review.review([("A", "v1")], at_slot=5).approved
    assert review.review([("B", "v1")], at_slot=5).approved
    packet = review.review([("A", "v1"), ("B", "v1")], at_slot=5)
    assert packet.approved
    assert packet.cohold.forced == {}
    assert packet.signature and len(packet.signature) == 16


def test_cohold_forces_household_even_when_each_page_legal():
    review, _, _ = _desk(exact_b=True)
    assert review.review([("A", "v1")], at_slot=5).approved
    assert review.review([("B", "v1")], at_slot=5).approved
    packet = review.review([("A", "v1"), ("B", "v1")], at_slot=5)
    assert not packet.approved
    assert packet.cohold.forced == {"丙": 0}
    assert any(code.startswith("cohold_unsafe") for code in packet.reason_codes)


def test_mailed_correction_retires_old_licence_but_keeps_receipt():
    review, _, ledger = _desk(correction=True, exact_b=False)
    packet = review.review([("A", "v1"), ("B", "v1")], at_slot=7)
    assert not packet.approved
    lic_a = packet.licenses[("A", "v1")]
    assert not lic_a.licensed and lic_a.superseded_by is not None
    assert packet.licenses[("B", "v1")].licensed
    # append-only: the old mailed receipt still exists and is still public
    assert len(ledger.for_week("T")) == 3


def test_unmailed_correction_changes_nothing():
    review, _, ledger = _desk(exact_b=False)
    # a draft that never leaves the building is never appended
    assert not any(r.origin == "correction" for r in ledger.for_week("T"))
    packet = review.review([("A", "v1"), ("B", "v1")], at_slot=7)
    assert packet.approved


def test_new_page_needs_real_basis_receipt():
    review, _, _ = _desk()
    ghost = PageVersion(
        "A", "v9", "北翼",
        Constraint.range(("甲", "乙"), 0, 1),
        basis_receipt_id="T-mailed-999",
    )
    # a manuscript citing a document absent from the ledger cannot register
    with pytest.raises(PrivacyError):
        review.add_page(ghost)


def test_packets_are_immutable_history():
    review, _, _ = _desk(exact_b=False)
    first = review.review([("A", "v1"), ("B", "v1")], at_slot=5)
    review.review([("A", "v1"), ("B", "v1")], at_slot=6)
    assert first.signed_at_slot == 5
    assert len(review.history()) == 2
    assert review.latest_packet_id() != first.packet_id


def test_duplicate_page_registration_rejected():
    review, _, _ = _desk()
    with pytest.raises(PrivacyError):
        review.add_page(
            PageVersion("A", "v1", "北翼",
                        Constraint.exact(("甲", "乙"), 1), "x")
        )


def test_cross_week_page_registration_rejected():
    review, _, _ = _desk()
    other = PageVersion(
        "A", "v2", "北翼",
        Constraint.range(("甲", "乙"), 0, 1),
        basis_receipt_id="OTHER-mailed-001",
    )
    # the receipt does not even exist in this ledger
    with pytest.raises(PrivacyError):
        review.add_page(other)


def test_content_mismatch_with_basis_unlicensed():
    config = _config()
    ledger = Ledger()
    receipt = ledger.record(
        week="T", group="北翼",
        constraint=Constraint.exact(("甲", "乙"), 1), origin="mailed",
    )
    # page claims a different constraint than the document it cites
    lying = PageVersion(
        "A", "v1", "北翼",
        Constraint.exact(("甲", "乙"), 0),
        basis_receipt_id=receipt.receipt_id,
    )
    review = ReviewDesk(ledger=ledger, config=config, pages=[lying])
    licence = review.licence_for(lying)
    assert not licence.licensed
    assert "no longer matches" in licence.reason
