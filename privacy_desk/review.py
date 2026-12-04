"""审版席 (review desk): sign out which statistic pages may be printed together.

The review desk answers the headline question -- *两张统计页合成外借折页时，
哪些内页真能出柜?* -- with two independent checks that mirror the publishing
desk's privacy standard:

1. **Licence (使用许可)**.  A page version is usable only while it is backed by
   a real document in the append-only :class:`~privacy_desk.ledger.Ledger`
   (周报/已寄出的纸报/更正).  A correction only changes a licence once it has
   actually been *mailed and appended*; a draft correction that never left the
   building is not recorded and therefore changes nothing.  A mailed
   correction can retire an older version of its page, but it can never erase
   the old receipt -- it stays in the ledger and in the provenance chain.

2. **Co-hold safety (同持视图)**.  A visitor may hold several pages in one
   hand, so the pages are judged as a union: every constraint printed on the
   selected pages is pooled together and run through the same enumeration
   engine as the publishing desk.  Two pages that are each legal alone can
   still force a unique answer for some protected household when combined;
   that combination is refused even though every constituent page is licensed.

A :class:`ReviewPacket` is the signed verdict the print shop and loan cabinet
act on.  Packets are immutable history: when a correction arrives the desk
signs a *new* packet, it never rewrites the old one.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .ledger import Ledger
from .model import Constraint, PrivacyError, Receipt, WeekConfig
from .privacy import forced_answers, is_safe


@dataclass(frozen=True)
class PageVersion:
    """One printable version of a statistic page (一张统计页的一个版次)."""

    page_key: str
    version: str
    group: str
    constraint: Constraint
    basis_receipt_id: str

    def to_dict(self) -> dict:
        return {
            "page_key": self.page_key,
            "version": self.version,
            "group": self.group,
            "constraint": self.constraint.to_dict(),
            "basis_receipt_id": self.basis_receipt_id,
        }


@dataclass
class PageLicense:
    """The current licence verdict for one page version."""

    page_key: str
    version: str
    licensed: bool
    basis_receipt_id: str
    basis_origin: str
    reason: str
    superseded_by: Optional[str] = None  # receipt id of the mailed correction

    def to_dict(self) -> dict:
        return {
            "page_key": self.page_key,
            "version": self.version,
            "licensed": self.licensed,
            "basis_receipt_id": self.basis_receipt_id,
            "basis_origin": self.basis_origin,
            "reason": self.reason,
            "superseded_by": self.superseded_by,
        }


@dataclass
class CoHoldVerdict:
    """Whether a set of pages is safe to be held together in one hand."""

    page_refs: Tuple[Tuple[str, str], ...]
    safe: bool
    forced: Dict[str, int]
    reason: str

    def to_dict(self) -> dict:
        return {
            "page_refs": [list(ref) for ref in self.page_refs],
            "safe": self.safe,
            "forced": dict(self.forced),
            "reason": self.reason,
        }


@dataclass
class ReviewPacket:
    """A signed review verdict: the basis on which a product may leave."""

    packet_id: str
    week: str
    signed_at_slot: int
    requested_refs: Tuple[Tuple[str, str], ...]
    licenses: Dict[Tuple[str, str], PageLicense]
    cohold: CoHoldVerdict
    approved: bool
    reason_codes: Tuple[str, ...]
    signature: str = ""

    def refs(self) -> Tuple[Tuple[str, str], ...]:
        return tuple(sorted(self.licenses.keys()))

    def to_dict(self) -> dict:
        return {
            "packet_id": self.packet_id,
            "week": self.week,
            "signed_at_slot": self.signed_at_slot,
            "requested_refs": [list(ref) for ref in self.requested_refs],
            "licenses": {f"{k[0]}@{k[1]}": v.to_dict() for k, v in self.licenses.items()},
            "cohold": self.cohold.to_dict(),
            "approved": self.approved,
            "reason_codes": list(self.reason_codes),
            "signature": self.signature,
        }


def _sign(payload: dict) -> str:
    body = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


class ReviewDesk:
    def __init__(
        self,
        *,
        ledger: Ledger,
        config: WeekConfig,
        pages: Sequence[PageVersion],
    ) -> None:
        self.ledger = ledger
        self.config = config
        self._pages: Dict[Tuple[str, str], PageVersion] = {}
        for page in pages:
            ref = (page.page_key, page.version)
            if ref in self._pages:
                raise PrivacyError(f"duplicate page version {ref}")
            self._pages[ref] = page
        self.packets: List[ReviewPacket] = []
        self._seq = 0

    # -- look-ups ---------------------------------------------------------
    def add_page(self, page: PageVersion) -> None:
        """Register a newly provided compliant manuscript as a printable page."""
        ref = (page.page_key, page.version)
        if ref in self._pages:
            raise PrivacyError(f"duplicate page version {ref}")
        receipt = self.ledger.get(page.basis_receipt_id)
        if receipt.week != self.config.week_id:
            raise PrivacyError(
                f"page {ref} cites a week-{receipt.week!r} document; review is "
                f"scoped to week {self.config.week_id!r}"
            )
        self._pages[ref] = page

    @property
    def pages(self) -> Dict[Tuple[str, str], PageVersion]:
        return dict(self._pages)

    def page(self, page_key: str, version: str) -> PageVersion:
        ref = (page_key, version)
        if ref not in self._pages:
            raise PrivacyError(f"unknown page version {ref}")
        return self._pages[ref]

    def latest_packet_id(self) -> Optional[str]:
        return self.packets[-1].packet_id if self.packets else None

    def get_packet(self, packet_id: str) -> ReviewPacket:
        for packet in self.packets:
            if packet.packet_id == packet_id:
                return packet
        raise PrivacyError(f"unknown review packet {packet_id!r}")

    def packet_for_refs(
        self, refs: Sequence[Tuple[str, str]]
    ) -> Optional[ReviewPacket]:
        want = tuple(sorted(refs))
        for packet in reversed(self.packets):
            if packet.refs() == want:
                return packet
        return None

    # -- licence check ----------------------------------------------------
    def _basis_receipt(self, page: PageVersion) -> Receipt:
        try:
            return self.ledger.get(page.basis_receipt_id)
        except PrivacyError:
            raise PrivacyError(
                f"page {page.page_key}@{page.version} cites receipt "
                f"{page.basis_receipt_id!r} that is not in the ledger of real "
                "mailed/issued documents"
            )

    def licence_for(self, page: PageVersion) -> PageLicense:
        """Decide whether ``page`` still holds a printing licence right now."""
        receipt = self._basis_receipt(page)
        if receipt.week != self.config.week_id:
            return PageLicense(
                page_key=page.page_key,
                version=page.version,
                licensed=False,
                basis_receipt_id=receipt.receipt_id,
                basis_origin=receipt.origin,
                reason=f"basis receipt belongs to week {receipt.week!r}, not this week",
            )

        # A correction that was really mailed and appended to the ledger
        # retires earlier versions of the *same group's* page.  The old
        # receipt itself stays append-only public history; only the printing
        # licence of the old page version ends.
        later_corrections = [
            r
            for r in self.ledger.for_week(self.config.week_id)
            if r.origin == "correction"
            and r.group == page.group
            and r.issued_at > receipt.issued_at
        ]
        if later_corrections:
            correction = later_corrections[-1]
            return PageLicense(
                page_key=page.page_key,
                version=page.version,
                licensed=False,
                basis_receipt_id=receipt.receipt_id,
                basis_origin=receipt.origin,
                reason=(
                    f"mailed correction {correction.receipt_id} retired this "
                    f"version of page {page.page_key}"
                ),
                superseded_by=correction.receipt_id,
            )

        # The printed logical content must still match the document it cites
        # (labels are annotations, not part of the published constraint).
        same_covers = receipt.constraint.covers == page.constraint.covers
        same_content = (
            receipt.constraint.kind == page.constraint.kind
            and receipt.constraint.value == page.constraint.value
            and receipt.constraint.lo == page.constraint.lo
            and receipt.constraint.hi == page.constraint.hi
        )
        if not (same_covers and same_content):
            return PageLicense(
                page_key=page.page_key,
                version=page.version,
                licensed=False,
                basis_receipt_id=receipt.receipt_id,
                basis_origin=receipt.origin,
                reason="page content no longer matches its basis document",
            )

        return PageLicense(
            page_key=page.page_key,
            version=page.version,
            licensed=True,
            basis_receipt_id=receipt.receipt_id,
            basis_origin=receipt.origin,
            reason="backed by a real document in the ledger; no later correction retires it",
        )

    # -- co-hold check ----------------------------------------------------
    def cohold_review(
        self, refs: Sequence[Tuple[str, str]]
    ) -> CoHoldVerdict:
        refs = tuple(sorted(refs))
        if not refs:
            raise PrivacyError("a review packet must cover at least one page")
        pages = [self.page(*ref) for ref in refs]
        constraints = [page.constraint for page in pages]
        forced = forced_answers(self.config, constraints)
        safe = is_safe(self.config, constraints)
        if safe:
            reason = (
                "pooling every page in the visitor's hand leaves each protected "
                "household with at least two possible answers"
            )
        else:
            shown = ", ".join(f"{h}={v}" for h, v in sorted(forced.items())) or "no admissible assignment"
            reason = (
                "co-hold composition forces a unique answer: "
                f"{shown}; the pages must not leave together"
            )
        return CoHoldVerdict(page_refs=refs, safe=safe, forced=forced, reason=reason)

    # -- signing ----------------------------------------------------------
    def review(
        self,
        refs: Sequence[Tuple[str, str]],
        *,
        at_slot: int,
        packet_id: Optional[str] = None,
    ) -> ReviewPacket:
        """Sign a verdict for one requested combination of page versions."""
        refs = tuple(sorted(refs))
        pages = [self.page(*ref) for ref in refs]
        licenses = {(p.page_key, p.version): self.licence_for(p) for p in pages}
        cohold = self.cohold_review(refs)

        codes: List[str] = []
        unlicensed = [ref for ref, lic in licenses.items() if not lic.licensed]
        for ref in unlicensed:
            lic = licenses[ref]
            codes.append(
                "unlicensed:"
                + ("mailed_correction" if lic.superseded_by else "no_valid_basis")
                + f":{ref[0]}@{ref[1]}"
            )
        if not cohold.safe:
            households = ",".join(sorted(cohold.forced)) or "inconsistent"
            codes.append(f"cohold_unsafe:{households}")

        approved = not codes
        self._seq += 1
        packet_id = packet_id or f"RVP-{self._seq:03d}"
        packet = ReviewPacket(
            packet_id=packet_id,
            week=self.config.week_id,
            signed_at_slot=at_slot,
            requested_refs=refs,
            licenses=licenses,
            cohold=cohold,
            approved=approved,
            reason_codes=tuple(codes),
        )
        packet.signature = _sign(
            {
                "packet_id": packet.packet_id,
                "week": packet.week,
                "signed_at_slot": packet.signed_at_slot,
                "requested_refs": [list(ref) for ref in refs],
                "approved": approved,
                "reason_codes": list(codes),
                "cohold": cohold.to_dict(),
                "licenses": {f"{k[0]}@{k[1]}": v.to_dict() for k, v in licenses.items()},
            }
        )
        self.packets.append(packet)
        return packet

    def history(self) -> List[ReviewPacket]:
        return list(self.packets)
