"""Tests for the print shop (印制席): paper, plates, leaves, services."""

import pytest

from privacy_desk.printshop import (
    LooseLeafService,
    PrintShop,
    ProductionError,
    WholePlateService,
    Workstation,
)


def _shop(current_slot=1, sizes=("对开",)):
    # tests prepare historical stock from an early slot; deadline is generous
    return PrintShop(Workstation(supported_sizes=sizes, current_slot=current_slot))


def _prepare(shop, *, service, page="A", version="v1", group="北翼",
             size="对开", plate_id=None, proof=1, edition_id=""):
    plate_id = plate_id or f"PL-{page}-{version}"
    lot_id = f"PAPER-{size}-{plate_id}"
    shop.stock_paper(lot_id, size, sheets=6, at_slot=1)
    shop.register_plate(
        plate_id=plate_id, page_key=page, version=version, group=group,
        size=size, service=service, slots_to_proof=proof, at_slot=2,
        edition_id=edition_id,
    )
    shop.proof_plate(plate_id, deadline_slot=20, at_slot=3)
    return shop.print_leaves(plate_id, 2, basis_receipt_id="R-1", at_slot=4)


def test_paper_consumed_and_out_of_paper_refuses():
    shop = _shop()
    shop.stock_paper("P1", "对开", sheets=1, at_slot=1)
    shop.register_plate(plate_id="P", page_key="A", version="v1", group="北翼",
                        size="对开", service="loose_leaf", slots_to_proof=1, at_slot=2)
    shop.proof_plate("P", deadline_slot=20, at_slot=3)
    shop.print_leaves("P", 1, basis_receipt_id="R", at_slot=4)
    with pytest.raises(ProductionError, match="no lot has"):
        shop.print_leaves("P", 1, basis_receipt_id="R", at_slot=4)


def test_unproofed_plate_cannot_print():
    shop = _shop()
    shop.stock_paper("P1", "对开", sheets=2, at_slot=1)
    shop.register_plate(plate_id="P", page_key="A", version="v1", group="北翼",
                        size="对开", service="loose_leaf", slots_to_proof=1, at_slot=2)
    with pytest.raises(ProductionError, match="must be proofed before"):
        shop.print_leaves("P", 1, basis_receipt_id="R", at_slot=4)


def test_proof_consumes_slots_and_deadline_is_enforced():
    shop = _shop(current_slot=7)
    shop.stock_paper("P1", "对开", sheets=2, at_slot=1)
    shop.register_plate(plate_id="P", page_key="A", version="v1", group="北翼",
                        size="对开", service="whole_plate", slots_to_proof=2, at_slot=2)
    with pytest.raises(ProductionError, match="only 1 remain"):
        shop.proof_plate("P", deadline_slot=8, at_slot=7)
    # nothing advanced on a refusal
    assert shop.workstation.current_slot == 7


def test_unsupported_size_blocked_at_proofing():
    shop = _shop(sizes=("对开",))
    shop.stock_paper("P1", "小报", sheets=2, at_slot=1)
    shop.register_plate(plate_id="P", page_key="A", version="v1", group="北翼",
                        size="小报", service="loose_leaf", slots_to_proof=1, at_slot=2)
    with pytest.raises(ProductionError, match="no print position"):
        shop.proof_plate("P", deadline_slot=20, at_slot=7)


def test_loose_leaf_revoke_isolates_only_named_page():
    shop = _shop()
    leaves_a = _prepare(shop, service="loose_leaf", page="A")
    leaves_b = _prepare(shop, service="loose_leaf", page="B",
                        group="整层", plate_id="PL-B-v1")
    service = LooseLeafService()
    gone = service.revoke(shop, page_key="A", version="v1",
                          reason="correction", at_slot=7)
    assert sorted(l.leaf_id for l in gone) == sorted(l.leaf_id for l in leaves_a)
    assert all(l.status == "quarantined" for l in leaves_a)
    assert all(l.status == "in_stock" for l in leaves_b)
    assert shop.plates["PL-A-v1"].status == "retired"
    assert shop.plates["PL-B-v1"].status == "proofed"


def test_whole_plate_revoke_quarantines_entire_edition():
    shop = _shop()
    leaves_a = _prepare(shop, service="whole_plate", page="A",
                        proof=2, plate_id="PL-E1-A", edition_id="E1")
    leaves_b = _prepare(shop, service="whole_plate", page="B", group="整层",
                        proof=2, plate_id="PL-E1-B", edition_id="E1")
    service = WholePlateService()
    gone = service.revoke(shop, page_key="A", version="v1",
                          reason="correction", at_slot=7)
    ids = {l.leaf_id for l in gone}
    assert ids == {l.leaf_id for l in leaves_a + leaves_b}
    assert shop.plates["PL-E1-A"].status == "retired"
    assert shop.plates["PL-E1-B"].status == "retired"


def test_loose_leaf_replacement_costs_one_slot_and_prints():
    shop = _shop(current_slot=7)
    shop.stock_paper("PAPER-FOLIO", "对开", sheets=4, at_slot=1)
    service = LooseLeafService()
    leaves = service.replacement(
        shop, plate_id="PL-A-v2", page_key="A", version="v2", group="北翼",
        size="对开", basis_receipt_id="R2", deadline_slot=8, at_slot=7, copies=2,
    )
    assert shop.workstation.current_slot == 8
    assert len(leaves) == 2 and all(l.version == "v2" for l in leaves)


def test_whole_plate_replacement_needs_two_slots():
    shop = _shop(current_slot=7)
    service = WholePlateService()
    with pytest.raises(ProductionError, match="only 1 remain"):
        service.replacement(
            shop, plate_id="PL-E2", page_key="A", version="v2", group="北翼",
            size="对开", basis_receipt_id="R2", deadline_slot=8, at_slot=7,
            edition_id="E2",
        )
    # no plate leaked as proofed, no leaves exist
    assert shop.plates["PL-E2"].status == "manuscript"
    assert not [l for l in shop.leaves.values()]


def test_impose_requires_available_same_size_leaves():
    shop = _shop()
    leaves = _prepare(shop, service="loose_leaf")
    shop.impose(leaf_ids=[l.leaf_id for l in leaves],
                service="loose_leaf", at_slot=5)
    with pytest.raises(ProductionError, match="not in stock"):
        shop.impose(leaf_ids=[l.leaf_id for l in leaves],
                    service="loose_leaf", at_slot=5)


def test_quarantine_breaks_assembled_foldout_but_keeps_history():
    shop = _shop()
    leaves = _prepare(shop, service="loose_leaf")
    foldout = shop.impose(leaf_ids=[l.leaf_id for l in leaves],
                          service="loose_leaf", at_slot=5)
    LooseLeafService().revoke(shop, page_key="A", version="v1",
                              reason="correction", at_slot=7)
    assert shop.foldout(foldout.foldout_id).status == "broken"
    events = [e["event"] for e in shop.journal_events()]
    assert "foldout_broken" in events and "leaves_quarantined" in events


def test_journal_is_append_only_record_of_every_change():
    shop = _shop()
    _prepare(shop, service="loose_leaf")
    events = [e["event"] for e in shop.journal_events()]
    assert events[:3] == ["paper_stocked", "plate_registered", "plate_proofed"]
    assert "leaves_printed" in events
