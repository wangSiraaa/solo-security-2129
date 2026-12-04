"""End-to-end walk-through of the statistic-foldout loan desks.

Run with::

    PYTHONPATH=/workspace python3 examples/foldout_walkthrough.py

It exercises real stock-in, plate proofing, imposition, the mailed correction,
quarantine and cabinet dispatch -- no mocks.
"""

from privacy_desk.foldout import (
    DEADLINE_SLOT,
    PAGE_A,
    PAGE_B,
    V1,
    V2,
    build_world,
    mail_correction,
    provide_new_manuscript,
    run_cohold_block_demo,
    run_whole_plate_counterfactual,
)


def banner(title: str) -> None:
    print()
    print("=" * 68)
    print(title)
    print("=" * 68)


def main() -> None:
    banner("Slot 7 state: two mailed pages, loose-leaf fulfilment selected")
    world = build_world()
    review, shop, cabinet, service = world.review, world.shop, world.cabinet, world.service
    print(f"free slots before slot {DEADLINE_SLOT}: "
          f"{shop.workstation.free_slots_before(DEADLINE_SLOT)}")
    print("in-stock leaves:",
          [(l.leaf_id, l.page_key, l.version) for l in shop.leaves.values()
           if l.status == "in_stock"])

    banner("The correction that really was mailed arrives")
    correction = mail_correction(world)
    print("appended correction receipt:", correction.receipt_id)
    old_packet = review.review([(PAGE_A, V1), (PAGE_B, V1)], at_slot=7)
    print("re-review old A(v1)+B(v1):", old_packet.reason_codes or "approved")
    b_packet = review.review([(PAGE_B, V1)], at_slot=7)
    print("re-review B(v1) alone: approved =", b_packet.approved)

    withdrawn = service.revoke(
        shop, page_key=PAGE_A, version=V1,
        reason=f"mailed correction {correction.receipt_id}", at_slot=7,
    )
    print("quarantined leaves:", [l.leaf_id for l in withdrawn])

    banner("New compliant A manuscript: one-slot single-page proof")
    receipt_a2, _ = provide_new_manuscript(world)
    new_leaves = service.replacement(
        shop,
        plate_id="PL-A-v2", page_key=PAGE_A, version=V2, group="北翼",
        size="对开", basis_receipt_id=receipt_a2.receipt_id,
        deadline_slot=DEADLINE_SLOT, at_slot=7,
    )
    print("new leaves:", [l.leaf_id for l in new_leaves],
          "workstation now at slot", shop.workstation.current_slot)
    packet = review.review([(PAGE_A, V2), (PAGE_B, V1)], at_slot=7)
    print("new co-hold verdict: approved =", packet.approved,
          "forced =", packet.cohold.forced or "none")

    banner("Real imposition and dispatch with an expandable basis chain")
    b_leaf = shop.available_leaves(PAGE_B, V1)[0]
    foldout = shop.impose(
        leaf_ids=[new_leaves[0].leaf_id, b_leaf.leaf_id],
        service="loose_leaf", at_slot=7,
    )
    record = cabinet.lend(
        requester="甲",
        requested_refs=[(PAGE_A, V2), (PAGE_B, V1)],
        foldout_id=foldout.foldout_id,
        packet_id=packet.packet_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=7,
    )
    print("released:", record.approved, "foldout:", record.taken_foldout_id)
    for row in record.basis_chain:
        print("  ", row["leaf_id"], row["page_key"] + "@" + row["version"],
              "<-", row["basis_receipt_id"], row["basis_origin"],
              "| plate", row["plate_id"], "| paper", row["paper_lot_id"])

    banner("丙's prior legal loan still resolves on its original receipt")
    prior = cabinet.receipt_for(cabinet.history()[0].application_id)
    print(prior.application_id, prior.requester, prior.taken_leaf_ids, prior.approved)

    banner("Counterfactuals")
    print(run_cohold_block_demo().render())
    print()
    print(run_whole_plate_counterfactual().render())


if __name__ == "__main__":
    main()
