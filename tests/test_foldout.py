"""Scenario-level tests for the statistic-foldout loan story."""

from privacy_desk.foldout import (
    DEADLINE_SLOT,
    PAGE_A,
    PAGE_B,
    V1,
    V2,
    SIZE_FOLIO,
    build_world,
    mail_correction,
    provide_new_manuscript,
    run_cohold_block_demo,
    run_foldout_demo,
    run_unmailed_correction_case,
    run_unsupported_size_case,
    run_whole_plate_counterfactual,
)


def test_main_story_loose_leaf_every_ticket_accounted_for():
    result = run_foldout_demo()
    data = result.data

    # exactly the one available slot is used; nothing remains before slot 8
    assert data["workstation_slot"] == DEADLINE_SLOT

    # old A leaves really stopped issue and are in the isolated cabinet
    quarantined_ids = {q["leaf_id"] for q in data["quarantined"]}
    assert data["withdrawn_leaf_ids"] and set(data["withdrawn_leaf_ids"]) <= quarantined_ids
    assert all(q["page_key"] == PAGE_A and q["version"] == V1 for q in data["quarantined"])

    # 甲 really takes the new foldout; each page expands to its real basis
    jia = data["jia_loan"]
    assert jia["approved"] and jia["taken_foldout_id"] == data["foldout_id"]
    pages = {(row["page_key"], row["version"]) for row in jia["basis_chain"]}
    assert pages == {(PAGE_A, V2), (PAGE_B, V1)}
    origins = {row["basis_origin"] for row in jia["basis_chain"]}
    assert origins <= {"mailed", "published", "correction"}

    # 乙 takes only B; B supply survived the A revocation
    yi = data["yi_loan"]
    assert yi["approved"] and len(yi["taken_leaf_ids"]) == 1

    # 丙's old booklet still resolves on its original receipt
    bing = data["bing_receipt"]
    assert bing["approved"] and bing["taken_leaf_ids"]

    # the slot-6 packet can no longer be used to leave after the correction
    assert not data["stale_attempt"]["approved"]
    assert "stale_review_packet" in data["stale_attempt"]["reason_codes"]


def test_main_story_new_combination_is_privately_safe():
    result = run_foldout_demo()
    packet_new = result.data["packet_new"]
    assert packet_new["approved"]
    assert packet_new["cohold"]["forced"] == {}
    packet_7 = result.data["packet_7"]
    assert not packet_7["approved"]
    assert any("unlicensed" in c for c in packet_7["reason_codes"])


def test_whole_plate_misses_deadline_and_starves_safe_b_page():
    result = run_whole_plate_counterfactual()
    data = result.data
    assert data["capacity_code"] == "insufficient_capacity"
    # the whole edition, including compliant B leaves, is isolated
    assert len(data["quarantined"]) == 5
    assert data["in_stock"] == []
    assert data["workstation_slot"] == 7  # no work could even start


def test_cohold_block_demo_flags_forced_household():
    result = run_cohold_block_demo()
    data = result.data
    assert data["alone_a"] and data["alone_b"]
    assert not data["together"]
    assert data["forced"] == {"丙": 0}


def test_unsupported_size_keeps_licences_but_blocks_release_then_recovers():
    result = run_unsupported_size_case()
    data = result.data
    assert data["review_approved"]
    assert data["size_block_code"] == "workstation_size_unsupported"
    assert "unknown_product" in data["ghost_attempt_codes"]
    assert data["released"] and len(data["released_leaf_ids"]) == 2


def test_unmailed_correction_does_not_retract_anything():
    result = run_unmailed_correction_case()
    data = result.data
    assert data["approved"] and data["loan_approved"]
    assert data["correction_receipts"] == []


def test_parameterised_materials_size_and_application_swap():
    # same world, different loan application shape: single B leaf, then foldout
    world = build_world(prior_loan=False)
    packet_b = world.review.review([(PAGE_B, V1)], at_slot=6)
    b_leaf = world.shop.available_leaves(PAGE_B, V1)[0]
    single = world.cabinet.lend(
        requester="乙",
        requested_refs=[(PAGE_B, V1)],
        leaf_ids=[b_leaf.leaf_id],
        packet_id=packet_b.packet_id,
        deadline_slot=8,
        at_slot=6,
    )
    assert single.approved

    # after correction + replacement, the foldout application uses new refs
    mail_correction(world)
    world.service.revoke(
        world.shop, page_key=PAGE_A, version=V1, reason="correction", at_slot=7
    )
    receipt_a2, _ = provide_new_manuscript(world)
    new_leaves = world.service.replacement(
        world.shop,
        plate_id="PL-A-v2", page_key=PAGE_A, version=V2, group="北翼",
        size=SIZE_FOLIO, basis_receipt_id=receipt_a2.receipt_id,
        deadline_slot=8, at_slot=7,
    )
    packet_fold = world.review.review([(PAGE_A, V2), (PAGE_B, V1)], at_slot=7)
    remaining_b = world.shop.available_leaves(PAGE_B, V1)[0]
    foldout = world.shop.impose(
        leaf_ids=[new_leaves[0].leaf_id, remaining_b.leaf_id],
        service="loose_leaf", at_slot=7,
    )
    folded = world.cabinet.lend(
        requester="甲",
        requested_refs=[(PAGE_A, V2), (PAGE_B, V1)],
        foldout_id=foldout.foldout_id,
        packet_id=packet_fold.packet_id,
        deadline_slot=8,
        at_slot=7,
    )
    assert folded.approved
    # two distinct applications, both on the same append-only history
    assert [r.application_id for r in world.cabinet.history()] == [
        single.application_id,
        folded.application_id,
    ]


def test_world_construction_documents_real_basis_for_every_leaf():
    world = build_world()
    for leaf in world.shop.leaves.values():
        receipt = world.ledger.get(leaf.basis_receipt_id)
        assert receipt.origin in ("mailed", "correction", "published")
        assert world.review.page(leaf.page_key, leaf.version)
