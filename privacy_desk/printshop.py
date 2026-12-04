"""印制席 (print shop): paper, plates, printed leaves and foldouts.

This module is deliberately *physical*.  It knows nothing about privacy; it
only tracks real objects and real work-station capacity:

* ``PaperLot``   -- 纸型: a lot of sheets of one page size (页幅/纸幅)
* ``Plate``      -- 印版: a manuscript must be proofed (校印) before it can print
* ``PrintedLeaf``-- 实存物件: one physical inner leaf (内叶) made from a plate
* ``Foldout``    -- 合订成品: leaves imposed (拼版) into one expandable foldout
* ``Workstation``-- 工台: which page sizes it supports and a slot (格) clock

Two fulfilment services sit on top of the same physical primitives:

``LooseLeafService`` (内叶分别更换)
    Every page version has its own plate.  A replaced inner page needs a
    *single-page proof* (1 slot).  Revoking one page quarantines only that
    page's leaves; every other leaf keeps supplying the loan cabinet.

``WholePlateService`` (整版备货)
    One edition plate covers the whole foldout.  Any content change forces a
    *full re-proof* (2 slots) and one inner page losing its licence retires
    the edition, quarantining every leaf printed from it -- the safe pages
    lose their supply too.

Every state change appends an event to the shop journal (the 印制记录).  There
is no delete: leaves move to ``quarantined`` and plates to ``retired`` so the
isolated-cabinet can always show what was withdrawn and why.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Tuple

# -- proofing cost in work slots (格) -------------------------------------
SINGLE_PAGE_PROOF_SLOTS = 1
WHOLE_PLATE_PROOF_SLOTS = 2


class ProductionError(Exception):
    """A physical/production rule cannot be satisfied.

    Carries a stable ``code`` so the loan cabinet can record *why* a product
    never reached the counter instead of merely flipping a status.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# -- physical objects ------------------------------------------------------
@dataclass(frozen=True)
class PaperLot:
    """A stock of sheets of one page size (纸型)."""

    lot_id: str
    size: str
    sheets: int  # sheets remaining in the lot

    def to_dict(self) -> dict:
        return {"lot_id": self.lot_id, "size": self.size, "sheets": self.sheets}


@dataclass
class Plate:
    """An available (or retired) print plate for one page version / edition."""

    plate_id: str
    page_key: str
    version: str
    group: str
    size: str
    service: str  # "loose_leaf" | "whole_plate"
    slots_to_proof: int
    edition_id: str = ""  # whole-plate: one id shared by every page of the edition
    status: str = "manuscript"  # "manuscript" | "proofed" | "retired"
    proofed_at_slot: Optional[int] = None
    retire_reason: str = ""

    @property
    def ref(self) -> Tuple[str, str]:
        return (self.page_key, self.version)

    def to_dict(self) -> dict:
        return {
            "plate_id": self.plate_id,
            "page_key": self.page_key,
            "version": self.version,
            "group": self.group,
            "size": self.size,
            "service": self.service,
            "slots_to_proof": self.slots_to_proof,
            "edition_id": self.edition_id,
            "status": self.status,
            "proofed_at_slot": self.proofed_at_slot,
            "retire_reason": self.retire_reason,
        }


@dataclass
class PrintedLeaf:
    """One physical inner leaf in stock, bound, loaned out, or quarantined."""

    leaf_id: str
    page_key: str
    version: str
    group: str
    size: str
    plate_id: str
    paper_lot_id: str
    basis_receipt_id: str
    status: str = "in_stock"  # in_stock | bound | loaned | quarantined
    quarantine_reason: str = ""
    quarantined_at_slot: Optional[int] = None

    @property
    def ref(self) -> Tuple[str, str]:
        return (self.page_key, self.version)

    def available(self) -> bool:
        return self.status == "in_stock"

    def to_dict(self) -> dict:
        return {
            "leaf_id": self.leaf_id,
            "page_key": self.page_key,
            "version": self.version,
            "group": self.group,
            "size": self.size,
            "plate_id": self.plate_id,
            "paper_lot_id": self.paper_lot_id,
            "basis_receipt_id": self.basis_receipt_id,
            "status": self.status,
            "quarantine_reason": self.quarantine_reason,
            "quarantined_at_slot": self.quarantined_at_slot,
        }


@dataclass
class Foldout:
    """An expandable product imposed from leaves that share one page size."""

    foldout_id: str
    leaf_ids: Tuple[str, ...]
    size: str
    service: str
    assembled_at_slot: int
    status: str = "assembled"  # assembled | loaned | broken

    def to_dict(self) -> dict:
        return {
            "foldout_id": self.foldout_id,
            "leaf_ids": list(self.leaf_ids),
            "size": self.size,
            "service": self.service,
            "assembled_at_slot": self.assembled_at_slot,
            "status": self.status,
        }


@dataclass
class Workstation:
    """The work bench: supported page sizes and a monotonic slot clock."""

    supported_sizes: Tuple[str, ...]
    current_slot: int = 0

    def supports(self, size: str) -> bool:
        return size in self.supported_sizes

    def free_slots_before(self, deadline_slot: int) -> int:
        return deadline_slot - self.current_slot

    def advance(self, slots: int) -> None:
        if slots < 0:
            raise ProductionError("bad_slot", "the slot clock only moves forward")
        self.current_slot += slots


# -- the shop --------------------------------------------------------------
class PrintShop:
    def __init__(self, workstation: Workstation) -> None:
        self.workstation = workstation
        self.paper: Dict[str, PaperLot] = {}
        self.plates: Dict[str, Plate] = {}
        self.leaves: Dict[str, PrintedLeaf] = {}
        self.foldouts: Dict[str, Foldout] = {}
        self.journal: List[dict] = []
        self._leaf_seq = 0
        self._fold_seq = 0

    # -- journal ----------------------------------------------------------
    def _log(self, event: str, at_slot: int, **payload) -> None:
        self.journal.append({"event": event, "slot": at_slot, **payload})

    def journal_events(self, event: Optional[str] = None) -> List[dict]:
        if event is None:
            return [dict(e) for e in self.journal]
        return [dict(e) for e in self.journal if e["event"] == event]

    # -- 入库: paper ------------------------------------------------------
    def stock_paper(self, lot_id: str, size: str, sheets: int, *, at_slot: int) -> PaperLot:
        if lot_id in self.paper:
            raise ProductionError("duplicate_lot", f"paper lot {lot_id!r} already stocked")
        if sheets <= 0:
            raise ProductionError("bad_paper", "a paper lot needs at least one sheet")
        lot = PaperLot(lot_id=lot_id, size=size, sheets=sheets)
        self.paper[lot_id] = lot
        self._log("paper_stocked", at_slot, lot=lot.to_dict())
        return lot

    def _take_paper(self, size: str, sheets: int) -> PaperLot:
        for lot in self.paper.values():
            if lot.size == size and lot.sheets >= sheets:
                self.paper[lot.lot_id] = replace(lot, sheets=lot.sheets - sheets)
                return lot
        raise ProductionError(
            "out_of_paper",
            f"no lot has {sheets} sheet(s) of size {size!r} in stock",
        )

    # -- 入库 / 校印: plates ----------------------------------------------
    def register_plate(
        self,
        *,
        plate_id: str,
        page_key: str,
        version: str,
        group: str,
        size: str,
        service: str,
        slots_to_proof: int,
        at_slot: int,
        edition_id: str = "",
    ) -> Plate:
        if plate_id in self.plates:
            raise ProductionError("duplicate_plate", f"plate {plate_id!r} already registered")
        if service not in ("loose_leaf", "whole_plate"):
            raise ProductionError("bad_service", f"unknown service {service!r}")
        if slots_to_proof <= 0:
            raise ProductionError("bad_plate", "a plate needs a positive proofing cost")
        plate = Plate(
            plate_id=plate_id,
            page_key=page_key,
            version=version,
            group=group,
            size=size,
            service=service,
            slots_to_proof=slots_to_proof,
            edition_id=edition_id,
        )
        self.plates[plate_id] = plate
        self._log("plate_registered", at_slot, plate=plate.to_dict())
        return plate

    def mark_proofed(self, plate_id: str, *, at_slot: int) -> Plate:
        """Record a plate that was proofed before the tracked clock starts.

        Used for historical stock that entered the shop before slot 1; no
        current work-station capacity is consumed.
        """
        plate = self._plate(plate_id)
        plate.status = "proofed"
        plate.proofed_at_slot = at_slot
        self._log("plate_proofed", at_slot, plate_id=plate_id, slots_consumed=0,
                  now_slot=self.workstation.current_slot)
        return plate

    def proof_plate(self, plate_id: str, *, deadline_slot: int, at_slot: int) -> Plate:
        """Consume the plate's proofing slots; refuse if the deadline is tight."""
        plate = self._plate(plate_id)
        if plate.status == "retired":
            raise ProductionError("plate_retired", f"plate {plate_id!r} is retired")
        if plate.status == "proofed":
            raise ProductionError("plate_proofed", f"plate {plate_id!r} already proofed")
        if not self.workstation.supports(plate.size):
            raise ProductionError(
                "workstation_size_unsupported",
                f"the workstation has no print position for page size {plate.size!r}",
            )
        free = self.workstation.free_slots_before(deadline_slot)
        if free < plate.slots_to_proof:
            raise ProductionError(
                "insufficient_capacity",
                f"plate {plate_id!r} needs {plate.slots_to_proof} slot(s) to proof but "
                f"only {free} remain before slot {deadline_slot}",
            )
        self.workstation.advance(plate.slots_to_proof)
        plate.status = "proofed"
        plate.proofed_at_slot = self.workstation.current_slot
        self._log(
            "plate_proofed",
            at_slot,
            plate_id=plate_id,
            slots_consumed=plate.slots_to_proof,
            now_slot=self.workstation.current_slot,
        )
        return plate

    def retire_plate(self, plate_id: str, reason: str, *, at_slot: int) -> Plate:
        plate = self._plate(plate_id)
        plate.status = "retired"
        plate.retire_reason = reason
        self._log("plate_retired", at_slot, plate_id=plate_id, reason=reason)
        return plate

    def _plate(self, plate_id: str) -> Plate:
        if plate_id not in self.plates:
            raise ProductionError("unknown_plate", f"unknown plate {plate_id!r}")
        return self.plates[plate_id]

    # -- 印制: leaves -----------------------------------------------------
    def print_leaves(
        self,
        plate_id: str,
        count: int,
        *,
        basis_receipt_id: str,
        at_slot: int,
    ) -> List[PrintedLeaf]:
        plate = self._plate(plate_id)
        if plate.status != "proofed":
            raise ProductionError(
                "plate_not_proofed",
                f"plate {plate_id!r} must be proofed before it can print",
            )
        if count <= 0:
            raise ProductionError("bad_count", "print at least one leaf")
        lot = self._take_paper(plate.size, count)
        made: List[PrintedLeaf] = []
        for _ in range(count):
            self._leaf_seq += 1
            leaf = PrintedLeaf(
                leaf_id=f"LEAF-{self._leaf_seq:03d}",
                page_key=plate.page_key,
                version=plate.version,
                group=plate.group,
                size=plate.size,
                plate_id=plate_id,
                paper_lot_id=lot.lot_id,
                basis_receipt_id=basis_receipt_id,
            )
            self.leaves[leaf.leaf_id] = leaf
            made.append(leaf)
        self._log(
            "leaves_printed",
            at_slot,
            plate_id=plate_id,
            leaf_ids=[l.leaf_id for l in made],
            paper_lot_id=lot.lot_id,
        )
        return made

    # -- 隔离柜 -----------------------------------------------------------
    def quarantine_leaves(
        self,
        *,
        page_key: str,
        version: str,
        reason: str,
        at_slot: int,
    ) -> List[PrintedLeaf]:
        """Withdraw every non-loaned leaf of one page version.

        Leaves already loaned out stay with their borrowers (the loan history
        is append-only); only stock still on the premises can be isolated.
        """
        targets = [
            leaf
            for leaf in self.leaves.values()
            if leaf.page_key == page_key
            and leaf.version == version
            and leaf.status in ("in_stock", "bound")
        ]
        for leaf in targets:
            leaf.status = "quarantined"
            leaf.quarantine_reason = reason
            leaf.quarantined_at_slot = at_slot
            self._break_foldouts_using(leaf.leaf_id, reason, at_slot)
        self._log(
            "leaves_quarantined",
            at_slot,
            page_key=page_key,
            version=version,
            reason=reason,
            leaf_ids=[l.leaf_id for l in targets],
        )
        return targets

    def quarantine_plate_leaves(
        self, plate_id: str, reason: str, *, at_slot: int
    ) -> List[PrintedLeaf]:
        """Whole-plate withdrawal: every leaf the edition ever printed."""
        self._plate(plate_id)  # validate it exists
        targets = [
            leaf
            for leaf in self.leaves.values()
            if leaf.plate_id == plate_id and leaf.status in ("in_stock", "bound")
        ]
        for leaf in targets:
            leaf.status = "quarantined"
            leaf.quarantine_reason = reason
            leaf.quarantined_at_slot = at_slot
            self._break_foldouts_using(leaf.leaf_id, reason, at_slot)
        self._log(
            "leaves_quarantined",
            at_slot,
            plate_id=plate_id,
            reason=reason,
            leaf_ids=[l.leaf_id for l in targets],
        )
        return targets

    def _break_foldouts_using(self, leaf_id: str, reason: str, at_slot: int) -> None:
        for foldout in self.foldouts.values():
            if leaf_id in foldout.leaf_ids and foldout.status == "assembled":
                foldout.status = "broken"
                self._log(
                    "foldout_broken",
                    at_slot,
                    foldout_id=foldout.foldout_id,
                    reason=reason,
                )

    def quarantined_leaves(self) -> List[PrintedLeaf]:
        return [l for l in self.leaves.values() if l.status == "quarantined"]

    # -- 拼版 -------------------------------------------------------------
    def impose(
        self,
        *,
        leaf_ids: List[str],
        service: str,
        at_slot: int,
        foldout_id: Optional[str] = None,
    ) -> Foldout:
        if not leaf_ids:
            raise ProductionError("empty_foldout", "a foldout needs at least one leaf")
        leaves = [self._leaf(lid) for lid in leaf_ids]
        not_available = [l.leaf_id for l in leaves if not l.available()]
        if not_available:
            raise ProductionError(
                "leaf_not_available",
                f"leaves not in stock for imposition: {not_available}",
            )
        sizes = {l.size for l in leaves}
        if len(sizes) != 1:
            raise ProductionError(
                "size_mismatch",
                f"all leaves of one foldout must share a page size, got {sorted(sizes)}",
            )
        self._fold_seq += 1
        foldout_id = foldout_id or f"FOLD-{self._fold_seq:03d}"
        if foldout_id in self.foldouts:
            raise ProductionError("duplicate_foldout", f"foldout {foldout_id!r} exists")
        for leaf in leaves:
            leaf.status = "bound"
        foldout = Foldout(
            foldout_id=foldout_id,
            leaf_ids=tuple(leaf_ids),
            size=next(iter(sizes)),
            service=service,
            assembled_at_slot=at_slot,
        )
        self.foldouts[foldout_id] = foldout
        self._log(
            "foldout_imposed",
            at_slot,
            foldout_id=foldout_id,
            leaf_ids=list(leaf_ids),
            service=service,
        )
        return foldout

    def _leaf(self, leaf_id: str) -> PrintedLeaf:
        if leaf_id not in self.leaves:
            raise ProductionError("unknown_leaf", f"unknown leaf {leaf_id!r}")
        return self.leaves[leaf_id]

    # -- dispatch ---------------------------------------------------------
    def mark_loaned(self, *, leaf_ids: List[str], at_slot: int) -> None:
        for lid in leaf_ids:
            leaf = self._leaf(lid)
            if leaf.status not in ("in_stock", "bound"):
                raise ProductionError(
                    "leaf_not_available",
                    f"leaf {lid!r} is {leaf.status}, cannot leave the cabinet",
                )
            leaf.status = "loaned"
        for foldout in self.foldouts.values():
            if all(lid in leaf_ids for lid in foldout.leaf_ids) and foldout.status == "assembled":
                foldout.status = "loaned"
        self._log("items_loaned", at_slot, leaf_ids=list(leaf_ids))

    # -- queries ----------------------------------------------------------
    def available_leaves(self, page_key: str, version: str) -> List[PrintedLeaf]:
        return [
            leaf
            for leaf in self.leaves.values()
            if leaf.page_key == page_key and leaf.version == version and leaf.available()
        ]

    def leaf(self, leaf_id: str) -> PrintedLeaf:
        return self._leaf(leaf_id)

    def foldout(self, foldout_id: str) -> Foldout:
        if foldout_id not in self.foldouts:
            raise ProductionError("unknown_foldout", f"unknown foldout {foldout_id!r}")
        return self.foldouts[foldout_id]


# -- fulfilment services ---------------------------------------------------
class FulfillmentService:
    """Strategy for how a corrected page works through the shop."""

    name = "base"
    proof_slots = 0

    def revoke(
        self, shop: PrintShop, *, page_key: str, version: str, reason: str, at_slot: int
    ) -> List[PrintedLeaf]:
        raise NotImplementedError

    def replacement(
        self,
        shop: PrintShop,
        *,
        plate_id: str,
        page_key: str,
        version: str,
        group: str,
        size: str,
        basis_receipt_id: str,
        deadline_slot: int,
        at_slot: int,
        copies: int = 1,
    ) -> List[PrintedLeaf]:
        raise NotImplementedError


class LooseLeafService(FulfillmentService):
    """内叶分别更换: one plate per page, single-page proof, local quarantine."""

    name = "loose_leaf"
    proof_slots = SINGLE_PAGE_PROOF_SLOTS

    def revoke(
        self, shop: PrintShop, *, page_key: str, version: str, reason: str, at_slot: int
    ) -> List[PrintedLeaf]:
        for plate in shop.plates.values():
            if plate.page_key == page_key and plate.version == version and plate.status != "retired":
                shop.retire_plate(plate.plate_id, reason, at_slot=at_slot)
        return shop.quarantine_leaves(
            page_key=page_key, version=version, reason=reason, at_slot=at_slot
        )

    def replacement(
        self,
        shop: PrintShop,
        *,
        plate_id: str,
        page_key: str,
        version: str,
        group: str,
        size: str,
        basis_receipt_id: str,
        deadline_slot: int,
        at_slot: int,
        copies: int = 1,
        edition_id: str = "",
    ) -> List[PrintedLeaf]:
        shop.register_plate(
            plate_id=plate_id,
            page_key=page_key,
            version=version,
            group=group,
            size=size,
            service=self.name,
            slots_to_proof=self.proof_slots,
            at_slot=at_slot,
            edition_id=edition_id,
        )
        shop.proof_plate(plate_id, deadline_slot=deadline_slot, at_slot=at_slot)
        return shop.print_leaves(
            plate_id, copies, basis_receipt_id=basis_receipt_id, at_slot=at_slot
        )


class WholePlateService(FulfillmentService):
    """整版备货: one edition plate, full re-proof, edition-wide quarantine."""

    name = "whole_plate"
    proof_slots = WHOLE_PLATE_PROOF_SLOTS

    def revoke(
        self, shop: PrintShop, *, page_key: str, version: str, reason: str, at_slot: int
    ) -> List[PrintedLeaf]:
        # The revoked leaf shares its edition plate with every sibling page,
        # so the whole edition is retired and every leaf is isolated.
        seed_plates = [
            leaf.plate_id
            for leaf in shop.leaves.values()
            if leaf.page_key == page_key and leaf.version == version
        ]
        edition_ids = {
            shop.plates[plate_id].edition_id
            for plate_id in seed_plates
            if shop.plates[plate_id].edition_id
        }
        edition_plates = {
            plate.plate_id
            for plate in shop.plates.values()
            if plate.edition_id in edition_ids and plate.status != "retired"
        }
        withdrawn: List[PrintedLeaf] = []
        for plate_id in sorted(edition_plates):
            shop.retire_plate(plate_id, reason, at_slot=at_slot)
            withdrawn.extend(
                shop.quarantine_plate_leaves(plate_id, reason, at_slot=at_slot)
            )
        return withdrawn

    def replacement(
        self,
        shop: PrintShop,
        *,
        plate_id: str,
        page_key: str,
        version: str,
        group: str,
        size: str,
        basis_receipt_id: str,
        deadline_slot: int,
        at_slot: int,
        copies: int = 1,
        edition_id: str = "",
    ) -> List[PrintedLeaf]:
        shop.register_plate(
            plate_id=plate_id,
            page_key=page_key,
            version=version,
            group=group,
            size=size,
            service=self.name,
            slots_to_proof=self.proof_slots,
            at_slot=at_slot,
            edition_id=edition_id,
        )
        # Raises ProductionError("insufficient_capacity") when the deadline is
        # tighter than two slots -- nothing is printed or mutated.
        shop.proof_plate(plate_id, deadline_slot=deadline_slot, at_slot=at_slot)
        return shop.print_leaves(
            plate_id, copies, basis_receipt_id=basis_receipt_id, at_slot=at_slot
        )
