"""
Celery app and background tasks.

Start Redis, then run (from the backend/ folder):
    celery -A app.worker worker --loglevel=info     # runs queued tasks
    celery -A app.worker beat --loglevel=info       # schedules close_expired_auctions

If REDIS_URL is not set, tasks run immediately inside the API process instead
(handy for local development and tests), and auctions are not closed automatically.
"""
import os
from datetime import datetime

from celery import Celery
from celery.utils.log import get_task_logger
from dotenv import load_dotenv

from . import models
from .database import SessionLocal
from .services.auctions import AuctionError, AuctionResult, settle_auction

load_dotenv()
logger = get_task_logger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "").strip()
AUCTION_SWEEP_SECONDS = float(os.getenv("AUCTION_SWEEP_SECONDS", "60"))

celery_app = Celery("seacred", broker=REDIS_URL or "memory://")
celery_app.conf.update(
    task_always_eager=not REDIS_URL,
    task_ignore_result=True,
    task_acks_late=True,  # a task is only removed from Redis after it finishes
    worker_prefetch_multiplier=1,
    timezone="UTC",
    beat_schedule={
        "close-expired-auctions": {
            "task": "app.worker.close_expired_auctions",
            "schedule": AUCTION_SWEEP_SECONDS,
        }
    },
)

RETRY = dict(autoretry_for=(Exception,), retry_backoff=True, max_retries=3)


# ---------- scheduled job ----------

@celery_app.task(name="app.worker.close_expired_auctions")
def close_expired_auctions() -> int:
    """Close every active auction whose closes_at has passed. Runs on a Beat schedule."""
    db = SessionLocal()
    try:
        expired_ids = [
            listing_id
            for (listing_id,) in db.query(models.Listing.id).filter(
                models.Listing.status == "active",
                models.Listing.closes_at <= datetime.utcnow(),
            )
        ]
        closed = 0
        for listing_id in expired_ids:
            try:
                result = settle_auction(db, listing_id)
            except AuctionError as e:
                # Someone else (an admin, or the fisherman) closed it first.
                logger.info("Skipping listing %s: %s", listing_id, e)
                continue
            except Exception:
                logger.exception("Could not close listing %s", listing_id)
                continue
            queue_auction_notifications(result)
            closed += 1
        if closed:
            logger.info("Closed %d expired auction(s)", closed)
        return closed
    finally:
        db.close()


def queue_auction_notifications(result: AuctionResult) -> None:
    """Queue the winner's invoice email and the outbid emails as separate tasks."""
    if result.status != "success":
        return
    send_winner_invoice.delay(result.transaction_id)
    for loser_id in result.loser_ids:
        send_outbid_email.delay(loser_id, result.listing_id)


# ---------- notification tasks ----------

@celery_app.task(name="app.worker.send_winner_invoice", **RETRY)
def send_winner_invoice(transaction_id: int) -> None:
    from .email_utils import generate_invoice_pdf, send_email

    db = SessionLocal()
    try:
        tx = db.get(models.Transaction, transaction_id)
        winner = tx.winner
        if not winner.email_notifications_enabled:
            return
        pdf_path = generate_invoice_pdf(
            transaction_id=tx.id,
            winner_name=winner.name or "Company",
            final_price=tx.final_price,
            credit_key=tx.listing.credit.unique_key,
            date_str=datetime.utcnow().strftime("%Y-%m-%d"),
        )
        send_email(
            winner.notification_email or winner.email,
            f"You Won Listing #{tx.listing_id}!",
            f"Congratulations {winner.name}!\n\nYou have won the auction for Listing "
            f"#{tx.listing_id}. Please find your ESG certificate invoice attached.\n\n"
            "Thank you for trusting SeaCred.",
            pdf_path,
        )
    finally:
        db.close()


@celery_app.task(name="app.worker.send_outbid_email", **RETRY)
def send_outbid_email(user_id: int, listing_id: int) -> None:
    from .email_utils import send_email

    db = SessionLocal()
    try:
        user = db.get(models.User, user_id)
        if not user or not user.email_notifications_enabled:
            return
        send_email(
            user.notification_email or user.email,
            f"Auction Closed: Outbid on Listing #{listing_id}",
            f"Hello {user.name},\n\nUnfortunately, you were outbid on Listing "
            f"#{listing_id} and the auction has closed.\n\n"
            "Check out the live marketplace for more opportunities!",
        )
    finally:
        db.close()


@celery_app.task(name="app.worker.send_bid_push", **RETRY)
def send_bid_push(bid_id: int) -> None:
    """Push a 'new bid' alert to the fisherman who owns the listing."""
    from .expo_push import send_expo_push_notification

    db = SessionLocal()
    try:
        bid = db.get(models.Bid, bid_id)
        if not bid:
            return
        fisherman = bid.listing.credit.fisherman
        token = getattr(fisherman, "expo_push_token", None)
        if token:
            send_expo_push_notification(
                token,
                title="New bid on your auction",
                body=f"₹{bid.amount:,.0f} on listing #{bid.listing_id}. Open SeaCred to review.",
                data={"type": "bid_received", "listing_id": bid.listing_id},
            )
    finally:
        db.close()
