"""Closing an auction: pick the winner, move the money, issue the certificate.

Used by the admin "close" endpoint, the fisherman "accept bid" endpoint and the
Celery Beat job that closes expired auctions. Emails and push notifications are
NOT sent here; the caller queues them as Celery tasks after this returns.
"""
import uuid
from dataclasses import dataclass, field
from typing import List, Optional

from sqlalchemy.orm import Session

from .. import models

PLATFORM_FEE = 0.10  # 10% of the winning bid goes to the platform admin


class AuctionError(Exception):
    """The auction cannot be closed. `status_code` says which HTTP error fits."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class AuctionResult:
    status: str  # "success", "no_bids" or "failed_payment"
    message: str
    listing_id: int
    transaction_id: Optional[int] = None
    winner_id: Optional[int] = None
    loser_ids: List[int] = field(default_factory=list)

    def as_response(self) -> dict:
        return {"status": "success" if self.status != "failed_payment" else "failed",
                "message": self.message}


def _claim(db: Session, listing_id: int) -> None:
    """
    Atomically move the listing from "active" to "closing".

    This is a single UPDATE ... WHERE status = 'active', so if the Beat job and an
    admin try to close the same auction at the same moment, only one of them
    wins and the money is never paid out twice.
    """
    claimed = (
        db.query(models.Listing)
        .filter(models.Listing.id == listing_id, models.Listing.status == "active")
        .update({"status": "closing"}, synchronize_session=False)
    )
    db.commit()
    if claimed:
        return
    exists = db.query(models.Listing.id).filter(models.Listing.id == listing_id).first()
    if not exists:
        raise AuctionError("Listing not found", status_code=404)
    raise AuctionError("Listing is already closed or cancelled")


def settle_auction(db: Session, listing_id: int) -> AuctionResult:
    _claim(db, listing_id)
    try:
        return _settle(db, listing_id)
    except Exception:
        # Something broke half-way: undo it and put the auction back to active.
        db.rollback()
        db.query(models.Listing).filter(models.Listing.id == listing_id).update(
            {"status": "active"}, synchronize_session=False
        )
        db.commit()
        raise


def _settle(db: Session, listing_id: int) -> AuctionResult:
    listing = db.query(models.Listing).filter(models.Listing.id == listing_id).first()
    db.refresh(listing)

    highest_bid = (
        db.query(models.Bid)
        .filter(models.Bid.listing_id == listing_id)
        .order_by(models.Bid.amount.desc())
        .first()
    )

    if not highest_bid:
        listing.status = "closed"
        db.commit()
        return AuctionResult("no_bids", "Auction closed with no bids.", listing_id)

    winner = db.query(models.User).filter(models.User.id == highest_bid.company_id).first()
    fisherman = listing.credit.fisherman

    if winner.wallet_balance < highest_bid.amount:
        listing.status = "failed_payment"
        db.commit()
        return AuctionResult(
            "failed_payment",
            "Company doesn't have sufficient balance to pay.",
            listing_id,
        )

    # Move the money: winner pays, fisherman gets 90%, platform admin gets 10%.
    admin_cut = highest_bid.amount * PLATFORM_FEE
    winner.wallet_balance -= highest_bid.amount
    fisherman.wallet_balance += highest_bid.amount - admin_cut
    admin_user = db.query(models.User).filter(models.User.role == "admin").first()
    if admin_user:
        admin_user.wallet_balance += admin_cut

    listing.status = "closed"
    listing.credit.status = "sold"

    transaction = models.Transaction(
        listing_id=listing.id,
        winner_id=winner.id,
        final_price=highest_bid.amount,
        status=True,
    )
    db.add(transaction)
    db.add(
        models.Notification(
            user_id=winner.id,
            message=(
                f"You won the auction for Listing #{listing.id}! "
                f"{highest_bid.amount} deducted from your wallet."
            ),
        )
    )
    db.flush()  # gives the transaction its id

    credit_key = uuid.uuid4().hex.upper()[:12]
    listing.credit.unique_key = credit_key
    db.add(
        models.Certificate(
            transaction_id=transaction.id, credit_key=credit_key, company_id=winner.id
        )
    )
    db.commit()  # everything above is saved together, or not at all

    bidder_ids = {
        company_id
        for (company_id,) in db.query(models.Bid.company_id)
        .filter(models.Bid.listing_id == listing_id)
        .distinct()
    }
    return AuctionResult(
        status="success",
        message=f"Auction closed. Credit Key {credit_key} awarded to {winner.name}.",
        listing_id=listing_id,
        transaction_id=transaction.id,
        winner_id=winner.id,
        loser_ids=sorted(bidder_ids - {winner.id}),
    )
