"""外借柜 (loan cabinet): real objects leave only on a signed basis.

The cabinet is the last gate before an object reaches a borrower.  It holds no
privacy knowledge of its own; it verifies, for every application, a chain of
real evidence:

1. **product**        -- a foldout that was genuinely imposed, or a single
   available in-stock leaf (never a status flag written by hand);
2. **review packet**  -- the *current* signed :class:`ReviewPacket` for exactly
   the page versions in the object, marked approved;
3. **physical state** -- every leaf is in stock or bound (quarantined, loaned
   or broken objects never leave);
4. **workstation**    -- every leaf's page size is one the workstation supports
   (a paper size the bench cannot handle is a separate, non-privacy refusal).

Every application is recorded.  An approved application records the actual
objects taken and the full basis chain; a refused one records a stable reason
code and changes nothing in the shop.  Nothing can be deleted: loans are
append-only history and already-loaned objects stay traceable even after their
page version is later withdrawn from new issue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from .model import PrivacyError
from .printshop import Foldout, PrintShop, ProductionError
from .review import ReviewDesk, ReviewPacket


# stable refusal reason codes (拒绝依据, not just a wall status)
REASON_PACKET_MISSING = "no_review_packet"
REASON_PACKET_NOT_APPROVED = "review_packet_refused"
REASON_PACKET_STALE = "stale_review_packet"
REASON_LEAF_QUARANTINED = "leaf_quarantined"
REASON_LEAF_LOANED = "leaf_already_loaned"
REASON_FOLDOUT_BROKEN = "foldout_broken"
REASON_UNKNOWN_PRODUCT = "unknown_product"
REASON_SIZE_UNSUPPORTED = "workstation_size_unsupported"
REASON_MISMATCHED_REF = "packet_product_mismatch"


@dataclass
class LoanApplication:
    """One external loan request (外借申请)."""

    application_id: str
    requester: str
    foldout_id: Optional[str]
    leaf_ids: Tuple[str, ...]
    requested_refs: Tuple[Tuple[str, str], ...]
    packet_id: Optional[str]
    deadline_slot: int
    at_slot: int


@dataclass
class LoanRecord:
    """The append-only record of what happened to one application."""

    application_id: str
    requester: str
    at_slot: int
    approved: bool
    reason_codes: Tuple[str, ...]
    taken_foldout_id: Optional[str]
    taken_leaf_ids: Tuple[str, ...]
    basis_packet_id: Optional[str]
    basis_chain: List[dict] = field(default_factory=list)
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "application_id": self.application_id,
            "requester": self.requester,
            "at_slot": self.at_slot,
            "approved": self.approved,
            "reason_codes": list(self.reason_codes),
            "taken_foldout_id": self.taken_foldout_id,
            "taken_leaf_ids": list(self.taken_leaf_ids),
            "basis_packet_id": self.basis_packet_id,
            "basis_chain": list(self.basis_chain),
            "detail": self.detail,
        }


class LoanCabinet:
    def __init__(self, *, shop: PrintShop, review_desk: ReviewDesk) -> None:
        self.shop = shop
        self.review_desk = review_desk
        self.records: List[LoanRecord] = []
        self._seq = 0

    # -- helpers ----------------------------------------------------------
    def _next_id(self) -> str:
        self._seq += 1
        return f"LOAN-{self._seq:03d}"

    def _resolve_object(
        self, *, foldout_id: Optional[str], leaf_ids: Sequence[str]
    ) -> Tuple[Optional[Foldout], List, List[str]]:
        """Return (foldout, leaves, errors) for the requested object."""
        errors: List[str] = []
        foldout = None
        if foldout_id is not None:
            try:
                foldout = self.shop.foldout(foldout_id)
            except ProductionError:
                return None, [], [REASON_UNKNOWN_PRODUCT]
            if foldout.status == "broken":
                errors.append(REASON_FOLDOUT_BROKEN)
            leaves = [self.shop.leaf(lid) for lid in foldout.leaf_ids]
        else:
            try:
                leaves = [self.shop.leaf(lid) for lid in leaf_ids]
            except ProductionError:
                return None, [], [REASON_UNKNOWN_PRODUCT]

        for leaf in leaves:
            if leaf.status == "quarantined":
                errors.append(f"{REASON_LEAF_QUARANTINED}:{leaf.leaf_id}")
            elif leaf.status == "loaned":
                errors.append(f"{REASON_LEAF_LOANED}:{leaf.leaf_id}")
        return foldout, leaves, errors

    def _check_packet(
        self,
        *,
        packet_id: Optional[str],
        product_refs: List[Tuple[str, str]],
        at_slot: int,
    ) -> Tuple[Optional[ReviewPacket], List[str]]:
        errors: List[str] = []
        if packet_id is None:
            # Look for the latest packet covering exactly these refs.
            packet = self.review_desk.packet_for_refs(product_refs)
            if packet is None:
                return None, [REASON_PACKET_MISSING]
        else:
            try:
                packet = self.review_desk.get_packet(packet_id)
            except PrivacyError:  # type: ignore[name-defined]
                return None, [REASON_PACKET_MISSING]
            if tuple(sorted(packet.requested_refs)) != tuple(sorted(product_refs)):
                errors.append(REASON_MISMATCHED_REF)
        if packet is not None:
            if not packet.approved:
                errors.append(REASON_PACKET_NOT_APPROVED)
            # A packet older than a newer verdict for the same refs is stale:
            # the latest review is the only current release basis.
            latest = self.review_desk.packet_for_refs(product_refs)
            if latest is not None and latest.packet_id != packet.packet_id:
                errors.append(REASON_PACKET_STALE)
        return packet, errors

    def _basis_chain(self, leaves, packet: ReviewPacket) -> List[dict]:
        """Expand a finished product into the document behind every page."""
        chain: List[dict] = []
        for leaf in leaves:
            page = self.review_desk.page(leaf.page_key, leaf.version)
            receipt = self.review_desk.ledger.get(leaf.basis_receipt_id)
            licence = packet.licenses[(leaf.page_key, leaf.version)]
            chain.append(
                {
                    "leaf_id": leaf.leaf_id,
                    "page_key": leaf.page_key,
                    "version": leaf.version,
                    "group": leaf.group,
                    "plate_id": leaf.plate_id,
                    "paper_lot_id": leaf.paper_lot_id,
                    "size": leaf.size,
                    "basis_receipt_id": leaf.basis_receipt_id,
                    "basis_origin": receipt.origin,
                    "basis_issued_at": receipt.issued_at,
                    "licence_reason": licence.reason,
                }
            )
        return chain

    # -- the actual counter operation ------------------------------------
    def lend(
        self,
        *,
        requester: str,
        requested_refs: Sequence[Tuple[str, str]],
        foldout_id: Optional[str] = None,
        leaf_ids: Optional[Sequence[str]] = None,
        packet_id: Optional[str] = None,
        deadline_slot: int,
        at_slot: int,
    ) -> LoanRecord:
        app_id = self._next_id()
        leaf_ids = tuple(leaf_ids or ())

        foldout, leaves, object_errors = self._resolve_object(
            foldout_id=foldout_id, leaf_ids=leaf_ids
        )
        product_refs = sorted((leaf.page_key, leaf.version) for leaf in leaves)
        packet, packet_errors = self._check_packet(
            packet_id=packet_id, product_refs=product_refs, at_slot=at_slot
        )

        size_errors: List[str] = []
        for leaf in leaves:
            if not self.shop.workstation.supports(leaf.size):
                size_errors.append(f"{REASON_SIZE_UNSUPPORTED}:{leaf.size}:{leaf.leaf_id}")

        errors = tuple(object_errors + packet_errors + size_errors)
        if errors:
            record = LoanRecord(
                application_id=app_id,
                requester=requester,
                at_slot=at_slot,
                approved=False,
                reason_codes=errors,
                taken_foldout_id=None,
                taken_leaf_ids=(),
                basis_packet_id=packet.packet_id if packet else None,
                basis_chain=(
                    self._basis_chain(leaves, packet)
                    if packet and set(packet.licenses) == set(product_refs)
                    else []
                ),
                detail="no object leaves the cabinet; physical stock is untouched",
            )
            self.records.append(record)
            self.shop.journal.append(
                {
                    "event": "loan_refused",
                    "slot": at_slot,
                    "application_id": app_id,
                    "requester": requester,
                    "reason_codes": list(errors),
                }
            )
            return record

        # All gates pass: the object really leaves.
        assert packet is not None
        actual_leaf_ids = [leaf.leaf_id for leaf in leaves]
        self.shop.mark_loaned(leaf_ids=actual_leaf_ids, at_slot=at_slot)
        record = LoanRecord(
            application_id=app_id,
            requester=requester,
            at_slot=at_slot,
            approved=True,
            reason_codes=(),
            taken_foldout_id=foldout.foldout_id if foldout else None,
            taken_leaf_ids=tuple(actual_leaf_ids),
            basis_packet_id=packet.packet_id,
            basis_chain=self._basis_chain(leaves, packet),
            detail="released against the current approved review packet",
        )
        self.records.append(record)
        self.shop.journal.append(
            {
                "event": "loan_released",
                "slot": at_slot,
                "application_id": app_id,
                "requester": requester,
                "foldout_id": record.taken_foldout_id,
                "leaf_ids": actual_leaf_ids,
                "packet_id": packet.packet_id,
            }
        )
        return record

    # -- queries ----------------------------------------------------------
    def history(self) -> List[LoanRecord]:
        return list(self.records)

    def receipt_for(self, application_id: str) -> LoanRecord:
        """Re-issue an original receipt (回执) for a previously handled item."""
        for record in self.records:
            if record.application_id == application_id:
                return record
        raise KeyError(f"no application {application_id!r} on record")
