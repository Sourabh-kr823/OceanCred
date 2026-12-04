"""Bid validation and storage, shared by the REST endpoint and the WebSocket."""
import json
from datetime import datetime

from sqlalchemy.orm import Session

from .. import models

# The first bid must beat the listing's minimum price by this factor.
MIN_PRICE_MULTIPLIER = 1.10


class BidError(Exception):
    """A bid was rejected. The message is safe to show to the client."""


def create_bid(db: Session, listing_id: int, company: models.User, amount: float) -> models.Bid:
    """Validate a bid and save it. Raises BidError if the bid is not allowed."""
    if company.role != "company":
        raise BidError("Only company accounts can place bids.")

    if not isinstance(amount, (int, float)) or amount <= 0:
        raise BidError("Bid amount must be a positive number.")

    listing = db.query(models.Listing).filter(models.Listing.id == listing_id).first()
    if not listing or listing.status != "active":
        raise BidError("Listing is not active or doesn't exist.")

    if listing.closes_at and datetime.utcnow() > listing.closes_at:
        raise BidError("Auction has already closed.")

    highest_bid = (
        db.query(models.Bid)
        .filter(models.Bid.listing_id == listing_id)
        .order_by(models.Bid.amount.desc())
        .first()
    )
    current_highest = (
        highest_bid.amount if highest_bid else listing.min_price * MIN_PRICE_MULTIPLIER
    )
    if amount <= current_highest:
        raise BidError(
            f"Bid must be higher than current highest bid or min price: {current_highest:.2f}"
        )

    if company.wallet_balance < amount:
        raise BidError("Insufficient wallet balance to place this bid.")

    bid = models.Bid(listing_id=listing_id, company_id=company.id, amount=float(amount))
    db.add(bid)
    db.commit()
    db.refresh(bid)
    return bid


def bid_event(bid: models.Bid, company_name: str) -> str:
    """JSON message broadcast to everyone watching the listing."""
    return json.dumps(
        {
            "event": "new_bid",
            "listing_id": bid.listing_id,
            "company_id": bid.company_id,
            "amount": bid.amount,
            "timestamp": bid.timestamp.isoformat() if bid.timestamp else None,
            "message": f"New highest bid: {bid.amount:,.2f} by {company_name}",
        }
    )


def notify_fisherman(db: Session, bid: models.Bid) -> None:
    """Push a 'new bid' alert to the fisherman who owns the listing, if they have the app."""
    try:
        listing = bid.listing
        fisherman = (
            db.query(models.User)
            .filter(models.User.id == listing.credit.fisherman_id)
            .first()
        )
        token = getattr(fisherman, "expo_push_token", None) if fisherman else None
        if token:
            from ..expo_push import send_expo_push_notification

            send_expo_push_notification(
                token,
                title="New bid on your auction",
                body=f"₹{bid.amount:,.0f} on listing #{bid.listing_id}. Open SeaCred to review.",
                data={"type": "bid_received", "listing_id": bid.listing_id},
            )
    except Exception as e:
        print(f"[bidding] expo push skipped: {e}")
