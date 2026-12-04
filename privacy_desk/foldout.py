"""统计折页外借场景 (statistic-foldout loan scenarios).

This module wires the three new desks -- review desk (审版席), print shop
(印制席) and loan cabinet (外借柜) -- onto the existing append-only ledger and
privacy engine, and plays the brief's story:

* 甲 pre-books, before slot 8, an expandable foldout holding pages A and B
  together; 乙 only takes statistic page B;
* at the start of slot 7 a correction that was *really mailed* arrives: the
  old A page may no longer be issued while B stays usable; a compliant new A
  manuscript is available for plate-making; paper and a suitable print
  position exist;
* a full whole-plate re-proof costs two slots, a single-page proof costs one,
  and only one slot remains before the deadline;
* 丙 previously borrowed an old booklet that contains none of the corrected
  pages; the original receipt must still resolve.

The selected fulfilment service is the loose-leaf (内叶分别更换) one; the
whole-plate policy is implemented too and the counterfactual shows why it
cannot meet the deadline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Sequence, Tuple

from .cabinet import LoanCabinet
from .ledger import Ledger
from .model import Constraint, WeekConfig
from .printshop import (
    LooseLeafService,
    PrintShop,
    ProductionError,
    WholePlateService,
    Workstation,
)
from .review import PageVersion, ReviewDesk
from .scenarios import JIA, YI, ScenarioResult

# -- canonical names ------------------------------------------------------
PAGE_A = "A"          # 北翼统计页
PAGE_B = "B"          # 整层统计页
NORTH = "北翼"
FLOOR = "整层"
V1, V2 = "v1", "v2"
SIZE_FOLIO = "对开"      # the supported foldout page size
SIZE_TABLOID = "小报"    # a size the workstation cannot handle
DEADLINE_SLOT = 8
SLOT_CORRECTION = 7

BORROWER_BING = "丙"
BORROWER_DING = "丁"


# ---------------------------------------------------------------------------
# world construction
# ---------------------------------------------------------------------------
@dataclass
class FoldoutWorld:
    config: WeekConfig
    answers: Dict[str, int]
    ledger: Ledger
    review: ReviewDesk
    shop: PrintShop
    service: object
    cabinet: LoanCabinet
    refs: Dict[str, Tuple[str, str]]
    receipt_ids: Dict[str, str]
    deadline_slot: int = DEADLINE_SLOT


def _base_config(week_id: str = "F1") -> Tuple[WeekConfig, Dict[str, int]]:
    config = WeekConfig(
        week_id=week_id,
        households=(JIA, YI, BORROWER_BING),
        groups={NORTH: (JIA, YI), FLOOR: (JIA, YI, BORROWER_BING)},
        protected=(JIA, YI, BORROWER_BING),
    )
    answers = {JIA: 1, YI: 0, BORROWER_BING: 0}  # 北翼=1, 整层=1
    return config, answers


def build_world(
    *,
    service_name: str = "loose_leaf",
    workstation_sizes: Sequence[str] = (SIZE_FOLIO,),
    current_slot: int = SLOT_CORRECTION,
    prior_loan: bool = True,
    week_id: str = "F1",
) -> FoldoutWorld:
    """Build the physical + documentary world as it stands early in slot 7.

    The ledger already holds the two genuinely-mailed paper reports; the shop
    holds proofed plates and in-stock leaves; 丙's earlier legal loan (if any)
    is already on the cabinet's books.
    """
    config, answers = _base_config(week_id)
    ledger = Ledger()

    # real mailed paper reports (the only documents a page may be based on)
    r_a1 = ledger.record(
        week=week_id, group=NORTH,
        constraint=Constraint.exact(config.group_covers(NORTH), 1, label="mailed-A-v1"),
        origin="mailed",
    )
    r_b1 = ledger.record(
        week=week_id, group=FLOOR,
        constraint=Constraint.range(config.group_covers(FLOOR), 1, 2, label="mailed-B-v1"),
        origin="mailed",
    )

    pages = [
        PageVersion(PAGE_A, V1, NORTH, r_a1.constraint, r_a1.receipt_id),
        PageVersion(PAGE_B, V1, FLOOR, r_b1.constraint, r_b1.receipt_id),
    ]
    review = ReviewDesk(ledger=ledger, config=config, pages=pages)
    workstation = Workstation(
        supported_sizes=tuple(workstation_sizes), current_slot=current_slot
    )
    shop = PrintShop(workstation)
    service = LooseLeafService() if service_name == "loose_leaf" else WholePlateService()

    # paper and suitable print positions are stocked
    shop.stock_paper("PAPER-FOLIO", SIZE_FOLIO, sheets=12, at_slot=1)

    # historical proofed plates and real leaves
    if service_name == "loose_leaf":
        shop.register_plate(
            plate_id="PL-A-v1", page_key=PAGE_A, version=V1, group=NORTH,
            size=SIZE_FOLIO, service="loose_leaf", slots_to_proof=1, at_slot=2,
        )
        shop.register_plate(
            plate_id="PL-B-v1", page_key=PAGE_B, version=V1, group=FLOOR,
            size=SIZE_FOLIO, service="loose_leaf", slots_to_proof=1, at_slot=2,
        )
        shop.mark_proofed("PL-A-v1", at_slot=3)
        shop.mark_proofed("PL-B-v1", at_slot=3)
        shop.print_leaves("PL-A-v1", 2, basis_receipt_id=r_a1.receipt_id, at_slot=4)
        shop.print_leaves("PL-B-v1", 3, basis_receipt_id=r_b1.receipt_id, at_slot=4)
    else:
        # one edition plate shared by both pages of the whole-plate edition
        shop.register_plate(
            plate_id="PL-ED1-A", page_key=PAGE_A, version=V1, group=NORTH,
            size=SIZE_FOLIO, service="whole_plate", slots_to_proof=2, at_slot=2,
            edition_id="ED1",
        )
        shop.register_plate(
            plate_id="PL-ED1-B", page_key=PAGE_B, version=V1, group=FLOOR,
            size=SIZE_FOLIO, service="whole_plate", slots_to_proof=2, at_slot=2,
            edition_id="ED1",
        )
        shop.mark_proofed("PL-ED1-A", at_slot=3)
        shop.mark_proofed("PL-ED1-B", at_slot=3)
        shop.print_leaves("PL-ED1-A", 2, basis_receipt_id=r_a1.receipt_id, at_slot=4)
        shop.print_leaves("PL-ED1-B", 3, basis_receipt_id=r_b1.receipt_id, at_slot=4)

    cabinet = LoanCabinet(shop=shop, review_desk=review)

    # 丙 previously borrowed a B-only booklet: no corrected page involved.
    if prior_loan:
        packet_b = review.review([(PAGE_B, V1)], at_slot=5)
        b_leaf = shop.available_leaves(PAGE_B, V1)[0]
        cabinet.lend(
            requester=BORROWER_BING,
            requested_refs=[(PAGE_B, V1)],
            leaf_ids=[b_leaf.leaf_id],
            packet_id=packet_b.packet_id,
            deadline_slot=6,
            at_slot=5,
        )

    return FoldoutWorld(
        config=config,
        answers=answers,
        ledger=ledger,
        review=review,
        shop=shop,
        service=service,
        cabinet=cabinet,
        refs={
            "A1": (PAGE_A, V1), "B1": (PAGE_B, V1),
            "A2": (PAGE_A, V2),
        },
        receipt_ids={"A1": r_a1.receipt_id, "B1": r_b1.receipt_id},
    )


def mail_correction(world: FoldoutWorld, *, at_slot: int = SLOT_CORRECTION):
    """Append the really-mailed correction that retires the old A page."""
    corrected_constraint = Constraint.range(
        world.config.group_covers(NORTH), 0, 1, label="mailed-correction-A"
    )
    return world.ledger.record(
        week=world.config.week_id,
        group=NORTH,
        constraint=corrected_constraint,
        origin="correction",
        requested_exact=False,
        requester="correction",
    )


def provide_new_manuscript(world: FoldoutWorld, *, at_slot: int = SLOT_CORRECTION):
    """The compliant new A manuscript: accepted as a new printed receipt."""
    corrected_constraint = Constraint.range(
        world.config.group_covers(NORTH), 0, 1, label="A-v2-manuscript"
    )
    receipt = world.ledger.record(
        week=world.config.week_id,
        group=NORTH,
        constraint=corrected_constraint,
        origin="published",
        requested_exact=False,
        requester="审版席",
    )
    page = PageVersion(PAGE_A, V2, NORTH, corrected_constraint, receipt.receipt_id)
    world.review.add_page(page)
    return receipt, page


# ---------------------------------------------------------------------------
# main story: loose-leaf service handles every ticket before slot 8
# ---------------------------------------------------------------------------
def run_foldout_demo() -> ScenarioResult:
    res = ScenarioResult(name="foldout/loose-leaf-main-story")
    world = build_world()
    review, shop, cabinet, service = world.review, world.shop, world.cabinet, world.service
    res.add("=== 统计折页外借：内叶分别更换成品服务 ===")
    res.add(f"第7格刚开始，截止第{DEADLINE_SLOT}格，剩余工位 = "
            f"{shop.workstation.free_slots_before(DEADLINE_SLOT)} 格")

    # -- slot 6: pre-correction review of the requested combination -------
    packet_6 = review.review([world.refs["A1"], world.refs["B1"]], at_slot=6)
    res.add(f"\n第6格审版 A(v1)+B(v1): approved={packet_6.approved}  "
            f"({packet_6.cohold.reason})")
    packet_b_only = review.review([world.refs["B1"]], at_slot=6)
    res.add(f"第6格审版 B(v1) 单页: approved={packet_b_only.approved}")

    # -- slot 7: the really-mailed correction arrives --------------------
    correction = mail_correction(world)
    res.add(f"\n第7格收到已寄出更正并追加进台账: {correction.receipt_id} "
            f"({correction.constraint.describe()})")

    packet_7 = review.review([world.refs["A1"], world.refs["B1"]], at_slot=7)
    res.add(f"第7格重审旧组合 A(v1)+B(v1): approved={packet_7.approved}")
    for code in packet_7.reason_codes:
        res.add(f"  拦截依据: {code}")
    b_packet_7 = review.review([world.refs["B1"]], at_slot=7)
    res.add(f"第7格重审 B(v1) 单页: approved={b_packet_7.approved} (B 未被更正触及)")

    # trying to leave with the stale slot-6 packet is refused at the counter
    a1_leaf = shop.available_leaves(PAGE_A, V1)[0]
    b1_leaf = shop.available_leaves(PAGE_B, V1)[0]
    stale_attempt = cabinet.lend(
        requester=JIA,
        requested_refs=[world.refs["A1"], world.refs["B1"]],
        leaf_ids=[a1_leaf.leaf_id, b1_leaf.leaf_id],
        packet_id=packet_6.packet_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=7,
    )
    res.add(f"\n甲持第6格旧审版包试图出柜: approved={stale_attempt.approved} "
            f"codes={stale_attempt.reason_codes}")

    # -- revoke old A: quarantine only A leaves, B supply survives -------
    withdrawn = service.revoke(
        shop, page_key=PAGE_A, version=V1,
        reason=f"mailed correction {correction.receipt_id} retired A v1",
        at_slot=SLOT_CORRECTION,
    )
    res.add(f"\n撤下旧 A 内叶 {len(withdrawn)} 张进入隔离柜；B 内叶状态未变:")
    for leaf in withdrawn:
        res.add(f"  隔离 {leaf.leaf_id}: {leaf.status} ({leaf.quarantine_reason})")
    b_stock = shop.available_leaves(PAGE_B, V1)
    res.add(f"  B(v1) 仍可发放的在库叶: {[l.leaf_id for l in b_stock]}")

    # -- new compliant A manuscript -> single-page proof (1 slot) --------
    receipt_a2, _ = provide_new_manuscript(world)
    new_leaves = service.replacement(
        shop,
        plate_id="PL-A-v2",
        page_key=PAGE_A,
        version=V2,
        group=NORTH,
        size=SIZE_FOLIO,
        basis_receipt_id=receipt_a2.receipt_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=SLOT_CORRECTION,
        copies=1,
    )
    res.add(f"\nA(v2) 单页校印耗 1 格，工台现在第 {shop.workstation.current_slot} 格；"
            f"新印内叶: {[l.leaf_id for l in new_leaves]}")

    packet_new = review.review([world.refs["A2"], world.refs["B1"]], at_slot=7)
    res.add(f"审版新组合 A(v2)+B(v1): approved={packet_new.approved} "
            f"forced={packet_new.cohold.forced or 'none'}")

    # -- real imposition and dispatch ------------------------------------
    a2_leaf = new_leaves[0]
    b_for_jia = shop.available_leaves(PAGE_B, V1)[0]
    foldout = shop.impose(
        leaf_ids=[a2_leaf.leaf_id, b_for_jia.leaf_id],
        service="loose_leaf",
        at_slot=7,
    )
    jia_loan = cabinet.lend(
        requester=JIA,
        requested_refs=[world.refs["A2"], world.refs["B1"]],
        foldout_id=foldout.foldout_id,
        packet_id=packet_new.packet_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=7,
    )
    res.add(f"\n甲取走折页 {foldout.foldout_id}: approved={jia_loan.approved}")
    for row in jia_loan.basis_chain:
        res.add(f"  依据 {row['leaf_id']}: 页 {row['page_key']}@{row['version']} "
                f"<- 单据 {row['basis_receipt_id']} ({row['basis_origin']}) "
                f"纸 {row['paper_lot_id']} 版 {row['plate_id']}")

    b_for_yi = shop.available_leaves(PAGE_B, V1)[0]
    yi_loan = cabinet.lend(
        requester=YI,
        requested_refs=[world.refs["B1"]],
        leaf_ids=[b_for_yi.leaf_id],
        packet_id=b_packet_7.packet_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=7,
    )
    res.add(f"乙只取统计页 B: approved={yi_loan.approved} "
            f"物件={yi_loan.taken_leaf_ids}")

    # -- 丙's old booklet still resolves on its original receipt ----------
    bing_record = cabinet.receipt_for(cabinet.history()[0].application_id)
    bing_leaf = shop.leaf(bing_record.taken_leaf_ids[0])
    res.add(f"\n丙旧册回执 {bing_record.application_id} 仍可查: "
            f"approved={bing_record.approved}, 叶 {bing_leaf.leaf_id} "
            f"状态={bing_leaf.status} (外借中的物件不进隔离柜)")

    res.data = _snapshot(world, {
        "packet_6": packet_6,
        "packet_7": packet_7,
        "packet_new": packet_new,
        "stale_attempt": stale_attempt,
        "withdrawn_leaf_ids": [l.leaf_id for l in withdrawn],
        "jia_loan": jia_loan,
        "yi_loan": yi_loan,
        "bing_receipt": bing_record,
        "foldout_id": foldout.foldout_id,
    })
    return res


def _snapshot(world: FoldoutWorld, extra: dict) -> dict:
    data = {
        "workstation_slot": world.shop.workstation.current_slot,
        "quarantined": [l.to_dict() for l in world.shop.quarantined_leaves()],
        "available": {
            f"{leaf.page_key}@{leaf.version}": leaf.leaf_id
            for leaf in world.shop.leaves.values()
            if leaf.status == "in_stock"
        },
        "loan_history": [r.to_dict() for r in world.cabinet.history()],
        "packets": [p.to_dict() for p in world.review.history()],
        "shop_journal": world.shop.journal_events(),
    }
    data.update({k: v.to_dict() if hasattr(v, "to_dict") else v for k, v in extra.items()})
    return data


# ---------------------------------------------------------------------------
# counterfactual: whole-plate service misses the deadline and starves B
# ---------------------------------------------------------------------------
def run_whole_plate_counterfactual() -> ScenarioResult:
    res = ScenarioResult(name="foldout/whole-plate-counterfactual")
    world = build_world(service_name="whole_plate", prior_loan=False)
    review, shop, cabinet, service = world.review, world.shop, world.cabinet, world.service
    res.add("=== 反例：整版备货成品服务 ===")
    mail_correction(world)
    review.review([world.refs["A1"], world.refs["B1"]], at_slot=7)

    withdrawn = service.revoke(
        shop, page_key=PAGE_A, version=V1,
        reason="mailed correction retired A v1; whole edition affected",
        at_slot=SLOT_CORRECTION,
    )
    res.add(f"更正撤版：整版 ED1 全部 {len(withdrawn)} 张内叶进隔离柜（含仍合规的 B）")

    receipt_a2, _ = provide_new_manuscript(world)
    capacity_error = None
    try:
        service.replacement(
            shop,
            plate_id="PL-ED2-A",
            page_key=PAGE_A,
            version=V2,
            group=NORTH,
            size=SIZE_FOLIO,
            basis_receipt_id=receipt_a2.receipt_id,
            deadline_slot=DEADLINE_SLOT,
            at_slot=SLOT_CORRECTION,
            copies=1,
            edition_id="ED2",
        )
    except ProductionError as exc:
        capacity_error = exc
    res.add(f"完整重校整版需 2 格，仅余 {shop.workstation.free_slots_before(DEADLINE_SLOT)} 格: "
            f"拒绝码={capacity_error.code if capacity_error else 'unexpected'}")

    # nothing physical exists for the counter, so the cabinet refuses too
    packet = review.review([world.refs["A2"], world.refs["B1"]], at_slot=7)
    res.add(f"审版本身 approved={packet.approved}，但无物可拼：在库 A/B 叶均为 0")
    res.add("结论：整版服务下甲的折页与乙的 B 页在截止前都待印，无法出柜。")
    res.data = {
        "capacity_code": capacity_error.code if capacity_error else None,
        "quarantined": [l.leaf_id for l in shop.quarantined_leaves()],
        "in_stock": [l.leaf_id for l in shop.leaves.values() if l.status == "in_stock"],
        "workstation_slot": shop.workstation.current_slot,
    }
    return res


# ---------------------------------------------------------------------------
# headline mechanism: two legal pages compose into a forced answer
# ---------------------------------------------------------------------------
def run_cohold_block_demo() -> ScenarioResult:
    res = ScenarioResult(name="foldout/cohold-block")
    config, answers = _base_config("F2")
    ledger = Ledger()
    r_a = ledger.record(
        week="F2", group=NORTH,
        constraint=Constraint.exact(config.group_covers(NORTH), 1), origin="mailed",
    )
    r_b = ledger.record(
        week="F2", group=FLOOR,
        constraint=Constraint.exact(config.group_covers(FLOOR), 1), origin="mailed",
    )
    review = ReviewDesk(
        ledger=ledger,
        config=config,
        pages=[
            PageVersion(PAGE_A, V1, NORTH, r_a.constraint, r_a.receipt_id),
            PageVersion(PAGE_B, V1, FLOOR, r_b.constraint, r_b.receipt_id),
        ],
    )
    alone_a = review.review([(PAGE_A, V1)], at_slot=6)
    alone_b = review.review([(PAGE_B, V1)], at_slot=6)
    together = review.review([(PAGE_A, V1), (PAGE_B, V1)], at_slot=6)
    res.add("=== 各自合法的两页，合持时逼出唯一答案 ===")
    res.add(f"A 单页审版: approved={alone_a.approved}")
    res.add(f"B 单页审版: approved={alone_b.approved}")
    res.add(f"A+B 同持审版: approved={together.approved} codes={together.reason_codes}")
    res.add(f"  {together.cohold.reason}")
    res.data = {
        "alone_a": alone_a.approved,
        "alone_b": alone_b.approved,
        "together": together.approved,
        "forced": dict(together.cohold.forced),
        "reason_codes": list(together.reason_codes),
    }
    return res


# ---------------------------------------------------------------------------
# paper-size swap: same privacy licences, but the workstation cannot release
# ---------------------------------------------------------------------------
def run_unsupported_size_case() -> ScenarioResult:
    res = ScenarioResult(name="foldout/unsupported-size-swap")
    world = build_world(workstation_sizes=(SIZE_FOLIO,))
    review, shop, cabinet, service = world.review, world.shop, world.cabinet, world.service
    res.add("=== 还原审版依据，仅把纸幅换成工位不支持的尺寸 ===")
    mail_correction(world)
    service.revoke(
        shop, page_key=PAGE_A, version=V1,
        reason="mailed correction retired A v1", at_slot=SLOT_CORRECTION,
    )
    receipt_a2, _ = provide_new_manuscript(world)

    # paper exists, but the workstation has no print position for this size
    shop.stock_paper("PAPER-TABLOID", SIZE_TABLOID, sheets=4, at_slot=7)
    size_error = None
    try:
        service.replacement(
            shop,
            plate_id="PL-A-v2-TAB",
            page_key=PAGE_A,
            version=V2,
            group=NORTH,
            size=SIZE_TABLOID,
            basis_receipt_id=receipt_a2.receipt_id,
            deadline_slot=DEADLINE_SLOT,
            at_slot=SLOT_CORRECTION,
            copies=1,
        )
    except ProductionError as exc:
        size_error = exc
    res.add(f"不支持纸幅在单页校印处即被挡: 拒绝码="
            f"{size_error.code if size_error else 'unexpected'}（无实物产生，工台不耗格）")

    # the privacy review on the same documents is unchanged
    packet = review.review([world.refs["A2"], world.refs["B1"]], at_slot=7)
    res.add(f"审版结论不变: approved={packet.approved}（许可与同持安全都通过，与纸幅无关）")

    # a counter attempt with no real object is refused on evidence, not status
    ghost_attempt = cabinet.lend(
        requester=JIA,
        requested_refs=[world.refs["A2"], world.refs["B1"]],
        leaf_ids=["LEAF-DOES-NOT-EXIST"],
        packet_id=packet.packet_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=7,
    )
    res.add(f"无实物强出柜被拒: codes={ghost_attempt.reason_codes}")

    # swap back to the supported size: identical licences now really release
    good_leaves = service.replacement(
        shop,
        plate_id="PL-A-v2-FOLIO",
        page_key=PAGE_A,
        version=V2,
        group=NORTH,
        size=SIZE_FOLIO,
        basis_receipt_id=receipt_a2.receipt_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=SLOT_CORRECTION,
        copies=1,
    )
    b_leaf = shop.available_leaves(PAGE_B, V1)[0]
    foldout_ok = shop.impose(
        leaf_ids=[good_leaves[0].leaf_id, b_leaf.leaf_id],
        service="loose_leaf", at_slot=7,
    )
    released = cabinet.lend(
        requester=JIA,
        requested_refs=[world.refs["A2"], world.refs["B1"]],
        foldout_id=foldout_ok.foldout_id,
        packet_id=packet.packet_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=7,
    )
    res.add(f"换回支持纸幅后出柜: approved={released.approved} "
            f"物件={released.taken_leaf_ids}，依据链可逐页展开")
    res.data = {
        "review_approved": packet.approved,
        "size_block_code": size_error.code if size_error else None,
        "ghost_attempt_codes": list(ghost_attempt.reason_codes),
        "released": released.approved,
        "released_leaf_ids": list(released.taken_leaf_ids),
    }
    return res


# ---------------------------------------------------------------------------
# a correction that was never mailed changes no licence
# ---------------------------------------------------------------------------
def run_unmailed_correction_case() -> ScenarioResult:
    res = ScenarioResult(name="foldout/unmailed-correction-ignored")
    world = build_world(prior_loan=False)
    review, cabinet, shop = world.review, world.cabinet, world.shop
    res.add("=== 更正稿存在但从未寄出：台账无记录，旧 A 许可不变 ===")
    # the draft lives only outside the ledger; nothing is appended
    draft = Constraint.range(world.config.group_covers(NORTH), 0, 1, label="draft-only")
    assert not any(r.origin == "correction" for r in world.ledger.for_week("F1"))

    packet = review.review([world.refs["A1"], world.refs["B1"]], at_slot=7)
    res.add(f"未寄出更正后审版旧组合: approved={packet.approved} "
            f"codes={packet.reason_codes or 'none'}")
    a_leaf = shop.available_leaves(PAGE_A, V1)[0]
    b_leaf = shop.available_leaves(PAGE_B, V1)[0]
    foldout = shop.impose(
        leaf_ids=[a_leaf.leaf_id, b_leaf.leaf_id], service="loose_leaf", at_slot=7
    )
    loan = cabinet.lend(
        requester=BORROWER_DING,
        requested_refs=[world.refs["A1"], world.refs["B1"]],
        foldout_id=foldout.foldout_id,
        packet_id=packet.packet_id,
        deadline_slot=DEADLINE_SLOT,
        at_slot=7,
    )
    res.add(f"丁正常借出: approved={loan.approved} 物件={loan.taken_leaf_ids}")
    res.add(f"（草稿约束 {draft.label} 从未进入任何依据链）")
    res.data = {
        "approved": packet.approved,
        "loan_approved": loan.approved,
        "correction_receipts": [
            r.receipt_id for r in world.ledger.for_week("F1") if r.origin == "correction"
        ],
    }
    return res
