from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import models, schemas, dependencies
from ..database import get_db
from ..services.bidding import BidError, bid_event, create_bid, notify_fisherman
from .live_bidding import manager
from ..services.auctions import AuctionError, settle_auction
from ..worker import queue_auction_notifications

router = APIRouter(prefix="/marketplace", tags=["Marketplace"])


@router.get("", response_model=list[schemas.ListingResponse])
def get_all_listings(db: Session = Depends(get_db)):
    return db.query(models.Listing).filter(models.Listing.status == "active").all()


@router.get("/{listing_id}", response_model=schemas.ListingResponse)
def get_listing(listing_id: int, db: Session = Depends(get_db)):
    listing = db.query(models.Listing).filter(models.Listing.id == listing_id).first()
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    return listing


@router.post("/{listing_id}/bid", response_model=schemas.BidResponse)
def place_bid(
    listing_id: int,
    bid: schemas.BidCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_company: models.User = Depends(dependencies.require_company),
):
    try:
        new_bid = create_bid(db, listing_id, current_company, bid.amount)
    except BidError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Tell everyone watching this auction, after the bid is safely saved.
    background_tasks.add_task(
        manager.broadcast,
        bid_event(new_bid, current_company.name or f"Company {current_company.id}"),
        listing_id,
    )
    notify_fisherman(new_bid)

    return new_bid


@router.post("/{listing_id}/close", tags=["System Task"])
def close_auction(
    listing_id: int,
    db: Session = Depends(get_db),
    current_admin: models.User = Depends(dependencies.require_admin),
):
    """
    Close an auction now. Normally the Celery Beat job closes auctions
    automatically when closes_at passes; this lets an admin do it early.
    """
    return close_and_notify(db, listing_id)


def close_and_notify(db: Session, listing_id: int) -> dict:
    """Settle the auction, then queue the result emails as Celery tasks."""
    try:
        result = settle_auction(db, listing_id)
    except AuctionError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    queue_auction_notifications(result)
    return result.as_response()


@router.get("/verify/{credit_key}")
def verify_credit(credit_key: str, db: Session = Depends(get_db)):
    cert = (
        db.query(models.Certificate)
        .filter(models.Certificate.credit_key == credit_key)
        .first()
    )
    if not cert:
        raise HTTPException(
            status_code=404, detail="Invalid Credit Key. No certificate found."
        )

    credit = (
        db.query(models.Credit).filter(models.Credit.unique_key == credit_key).first()
    )
    if not credit:
        raise HTTPException(status_code=404, detail="Credit data missing for this key.")

    company = db.query(models.User).filter(models.User.id == cert.company_id).first()
    fisherman = (
        db.query(models.User).filter(models.User.id == credit.fisherman_id).first()
    )

    return {
        "status": "success",
        "data": {
            "credit_key": credit_key,
            "weight_kg": credit.weight,
            "waste_type": credit.waste_type,
            "gps_location": credit.gps_location,
            "collection_date": credit.collection_date,
            "allotted_to_company": company.name if company else "Unknown",
            "collected_by": fisherman.name if fisherman else "Verified Fisherman",
            "issue_date": cert.issue_date,
        },
    }
