"""Tests for the loan cabinet (外借柜): evidence-gated dispatch."""

import pytest

from privacy_desk.cabinet import (
    REASON_LEAF_QUARANTINED,
    REASON_PACKET_MISSING,
    REASON_PACKET_NOT_APPROVED,
    REASON_PACKET_STALE,
)
from privacy_desk.foldout import (
    PAGE_A,
    PAGE_B,
    V1,
    V2,
    SIZE_FOLIO,
    SIZE_TABLOID,
    build_world,
    mail_correction,
    provide_new_manuscript,
)
from privacy_desk.model import Constraint
from privacy_desk.printshop import ProductionError
from privacy_desk.review import PageVersion


def test_b_only_loan_releases_real_leaf_with_basis_chain():
    world = build_world(prior_loan=False)
    packet = world.review.review([(PAGE_B, V1)], at_slot=6)
    leaf = world.shop.available_leaves(PAGE_B, V1)[0]
    record = world.cabinet.lend(
        requester="乙",
        requested_refs=[(PAGE_B, V1)],
        leaf_ids=[leaf.leaf_id],
        packet_id=packet.packet_id,
        deadline_slot=8,
        at_slot=7,
    )
    assert record.approved
    assert record.taken_leaf_ids == (leaf.leaf_id,)
    assert world.shop.leaf(leaf.leaf_id).status == "loaned"
    assert record.basis_chain[0]["basis_receipt_id"] == leaf.basis_receipt_id
    assert record.basis_chain[0]["basis_origin"] == "mailed"


def test_unsafe_combination_is_refused_and_stock_untouched():
    world = build_world(prior_loan=False)
    # swap B for an exact mailed basis: A exact + B exact now forces 丙=0
    r_b_exact = world.ledger.record(
        week=world.config.week_id, group="整层",
        constraint=Constraint.exact(world.config.group_covers("整层"), 1),
        origin="mailed",
    )
    world.review.add_page(
        PageVersion(PAGE_B, "vexact", "整层", r_b_exact.constraint, r_b_exact.receipt_id)
    )
    bad_packet = world.review.review([(PAGE_A, V1), (PAGE_B, "vexact")], at_slot=7)
    assert not bad_packet.approved
    leaves = [
        world.shop.available_leaves(PAGE_A, V1)[0],
        world.shop.available_leaves(PAGE_B, V1)[0],
    ]
    record = world.cabinet.lend(
        requester="甲",
        requested_refs=[(PAGE_A, V1), (PAGE_B, "vexact")],
        leaf_ids=[l.leaf_id for l in leaves],
        packet_id=bad_packet.packet_id,
        deadline_slot=8,
        at_slot=7,
    )
    assert not record.approved
    assert REASON_PACKET_NOT_APPROVED in record.reason_codes
    assert all(l.status == "in_stock" for l in leaves)


def test_stale_packet_after_correction_is_refused():
    world = build_world(prior_loan=False)
    old_packet = world.review.review([(PAGE_A, V1), (PAGE_B, V1)], at_slot=6)
    mail_correction(world)
    world.review.review([(PAGE_A, V1), (PAGE_B, V1)], at_slot=7)
    leaves = [
        world.shop.available_leaves(PAGE_A, V1)[0],
        world.shop.available_leaves(PAGE_B, V1)[0],
    ]
    record = world.cabinet.lend(
        requester="甲",
        requested_refs=[(PAGE_A, V1), (PAGE_B, V1)],
        leaf_ids=[l.leaf_id for l in leaves],
        packet_id=old_packet.packet_id,
        deadline_slot=8,
        at_slot=7,
    )
    assert REASON_PACKET_STALE in record.reason_codes
    # the slot-6 packet was honest when signed; what blocks release now is
    # that a newer (refusing) verdict for the same refs exists
    assert not record.approved


def test_quarantined_leaf_cannot_leave():
    world = build_world(prior_loan=False)
    mail_correction(world)
    world.service.revoke(
        world.shop, page_key=PAGE_A, version=V1,
        reason="correction", at_slot=7,
    )
    packet = world.review.review([(PAGE_A, V1)], at_slot=7)
    leaf = next(
        l for l in world.shop.leaves.values()
        if l.page_key == PAGE_A and l.version == V1
    )
    record = world.cabinet.lend(
        requester="甲",
        requested_refs=[(PAGE_A, V1)],
        leaf_ids=[leaf.leaf_id],
        packet_id=packet.packet_id,
        deadline_slot=8,
        at_slot=7,
    )
    assert not record.approved
    assert any(c.startswith(REASON_LEAF_QUARANTINED) for c in record.reason_codes)


def test_unknown_and_missing_packet_refused():
    world = build_world(prior_loan=False)
    leaf = world.shop.available_leaves(PAGE_B, V1)[0]
    no_packet = world.cabinet.lend(
        requester="乙",
        requested_refs=[(PAGE_B, V1)],
        leaf_ids=[leaf.leaf_id],
        packet_id=None,
        deadline_slot=8,
        at_slot=7,
    )
    # no packet exists yet for B-only in this world
    assert REASON_PACKET_MISSING in no_packet.reason_codes

    ghost = world.cabinet.lend(
        requester="乙",
        requested_refs=[(PAGE_B, V1)],
        leaf_ids=["NOPE"],
        packet_id=None,
        deadline_slot=8,
        at_slot=7,
    )
    assert "unknown_product" in ghost.reason_codes


def test_prior_loan_receipt_still_resolves_after_withdrawal():
    world = build_world(prior_loan=True)
    first = world.cabinet.history()[0]
    mail_correction(world)
    world.service.revoke(
        world.shop, page_key=PAGE_A, version=V1,
        reason="correction", at_slot=7,
    )
    again = world.cabinet.receipt_for(first.application_id)
    assert again.approved
    leaf = world.shop.leaf(again.taken_leaf_ids[0])
    assert leaf.status == "loaned"  # borrower-held objects are not isolated


def test_end_to_end_loose_leaf_replacement_then_foldout_releases():
    world = build_world(prior_loan=False)
    mail_correction(world)
    world.service.revoke(
        world.shop, page_key=PAGE_A, version=V1,
        reason="correction", at_slot=7,
    )
    receipt_a2, _ = provide_new_manuscript(world)
    new_leaves = world.service.replacement(
        world.shop,
        plate_id="PL-A-v2", page_key=PAGE_A, version=V2, group="北翼",
        size=SIZE_FOLIO, basis_receipt_id=receipt_a2.receipt_id,
        deadline_slot=8, at_slot=7,
    )
    packet = world.review.review([(PAGE_A, V2), (PAGE_B, V1)], at_slot=7)
    assert packet.approved
    b_leaf = world.shop.available_leaves(PAGE_B, V1)[0]
    foldout = world.shop.impose(
        leaf_ids=[new_leaves[0].leaf_id, b_leaf.leaf_id],
        service="loose_leaf", at_slot=7,
    )
    record = world.cabinet.lend(
        requester="甲",
        requested_refs=[(PAGE_A, V2), (PAGE_B, V1)],
        foldout_id=foldout.foldout_id,
        packet_id=packet.packet_id,
        deadline_slot=8,
        at_slot=7,
    )
    assert record.approved
    assert record.taken_foldout_id == foldout.foldout_id
    assert {row["page_key"] for row in record.basis_chain} == {PAGE_A, PAGE_B}
    assert world.shop.foldout(foldout.foldout_id).status == "loaned"


def test_size_swap_blocks_even_when_licences_identical():
    world = build_world(workstation_sizes=(SIZE_FOLIO,), prior_loan=False)
    mail_correction(world)
    world.service.revoke(
        world.shop, page_key=PAGE_A, version=V1, reason="correction", at_slot=7
    )
    receipt_a2, _ = provide_new_manuscript(world)
    world.shop.stock_paper("P-TAB", SIZE_TABLOID, sheets=3, at_slot=7)
    with pytest.raises(ProductionError, match="no print position") as exc_info:
        world.service.replacement(
            world.shop,
            plate_id="PL-A-v2-TAB", page_key=PAGE_A, version=V2, group="北翼",
            size=SIZE_TABLOID, basis_receipt_id=receipt_a2.receipt_id,
            deadline_slot=8, at_slot=7,
        )
    assert exc_info.value.code == "workstation_size_unsupported"
    # the same licences pass review; release becomes possible on supported size
    packet = world.review.review([(PAGE_A, V2), (PAGE_B, V1)], at_slot=7)
    assert packet.approved
    good = world.service.replacement(
        world.shop,
        plate_id="PL-A-v2-FOLIO", page_key=PAGE_A, version=V2, group="北翼",
        size=SIZE_FOLIO, basis_receipt_id=receipt_a2.receipt_id,
        deadline_slot=8, at_slot=7,
    )
    b_leaf = world.shop.available_leaves(PAGE_B, V1)[0]
    foldout = world.shop.impose(
        leaf_ids=[good[0].leaf_id, b_leaf.leaf_id],
        service="loose_leaf", at_slot=7,
    )
    record = world.cabinet.lend(
        requester="甲",
        requested_refs=[(PAGE_A, V2), (PAGE_B, V1)],
        foldout_id=foldout.foldout_id,
        packet_id=packet.packet_id,
        deadline_slot=8,
        at_slot=7,
    )
    assert record.approved
