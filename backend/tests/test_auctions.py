from datetime import datetime, timedelta

import pytest

from app import models, worker
from app.database import SessionLocal
from tests.conftest import make_user, token_for


@pytest.fixture
def sent_emails(monkeypatch):
    """Capture emails instead of sending them."""
    outbox = []

    def fake_send_email(to, subject, body, attachment_path=None):
        outbox.append({"to": to, "subject": subject, "attachment": attachment_path})
        return {"sent": True, "mode": "test"}

    monkeypatch.setattr("app.email_utils.send_email", fake_send_email)
    monkeypatch.setattr("app.email_utils.generate_invoice_pdf", lambda **kw: "invoice.pdf")
    return outbox


def place(client, listing_id, token, amount):
    r = client.post(
        f"/marketplace/{listing_id}/bid",
        json={"amount": amount},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text


def expire(listing_id):
    db = SessionLocal()
    db.get(models.Listing, listing_id).closes_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    db.close()


def balance(user_id):
    db = SessionLocal()
    try:
        return db.get(models.User, user_id).wallet_balance
    finally:
        db.close()


def listing_status(listing_id):
    db = SessionLocal()
    try:
        return db.get(models.Listing, listing_id).status
    finally:
        db.close()


# ---------- Celery Beat job ----------

def test_beat_job_closes_expired_auction_and_pays_out(client, auction, sent_emails):
    lid, ids = auction["listing_id"], auction["ids"]
    place(client, lid, auction["company"], 2000)
    expire(lid)

    assert worker.close_expired_auctions() == 1

    assert listing_status(lid) == "closed"
    assert balance(ids["company"]) == 5000 - 2000
    assert balance(ids["fisherman"]) == 10_000 + 1800  # 90%
    assert balance(ids["admin"]) == 200                 # 10% platform fee
    assert [e["subject"] for e in sent_emails] == [f"You Won Listing #{lid}!"]
    assert sent_emails[0]["attachment"] == "invoice.pdf"


def test_beat_job_leaves_running_auctions_alone(client, auction, sent_emails):
    lid = auction["listing_id"]
    place(client, lid, auction["company"], 2000)

    assert worker.close_expired_auctions() == 0
    assert listing_status(lid) == "active"
    assert sent_emails == []


def test_running_beat_job_twice_does_not_pay_twice(client, auction, sent_emails):
    lid, ids = auction["listing_id"], auction["ids"]
    place(client, lid, auction["company"], 2000)
    expire(lid)

    worker.close_expired_auctions()
    worker.close_expired_auctions()

    assert balance(ids["company"]) == 3000
    assert balance(ids["fisherman"]) == 11_800
    assert len(sent_emails) == 1


def test_outbid_companies_get_an_email(client, auction, sent_emails):
    lid = auction["listing_id"]
    db = SessionLocal()
    rival_token = token_for(make_user(db, "rival@test.com", "company", balance=5000))
    db.close()
    place(client, lid, rival_token, 1500)
    place(client, lid, auction["company"], 2000)
    expire(lid)

    worker.close_expired_auctions()

    by_recipient = {e["to"]: e["subject"] for e in sent_emails}
    assert by_recipient["acme@test.com"] == f"You Won Listing #{lid}!"
    assert by_recipient["rival@test.com"] == f"Auction Closed: Outbid on Listing #{lid}"


def test_expired_auction_with_no_bids_closes_without_emails(client, auction, sent_emails):
    lid = auction["listing_id"]
    expire(lid)

    assert worker.close_expired_auctions() == 1
    assert listing_status(lid) == "closed"
    assert sent_emails == []


# ---------- manual close endpoint ----------

def test_only_admin_can_close_manually(client, auction, sent_emails):
    lid = auction["listing_id"]
    r = client.post(f"/marketplace/{lid}/close")
    assert r.status_code == 401
    r = client.post(f"/marketplace/{lid}/close",
                    headers={"Authorization": f"Bearer {auction['company']}"})
    assert r.status_code == 403
    assert listing_status(lid) == "active"


def test_admin_close_then_beat_job_skips_it(client, auction, sent_emails):
    lid = auction["listing_id"]
    place(client, lid, auction["company"], 2000)
    r = client.post(f"/marketplace/{lid}/close",
                    headers={"Authorization": f"Bearer {auction['admin']}"})
    assert r.status_code == 200
    assert r.json()["status"] == "success"

    expire(lid)
    assert worker.close_expired_auctions() == 0
    assert len(sent_emails) == 1


def test_closing_twice_returns_400(client, auction, sent_emails):
    lid = auction["listing_id"]
    headers = {"Authorization": f"Bearer {auction['admin']}"}
    client.post(f"/marketplace/{lid}/close", headers=headers)
    r = client.post(f"/marketplace/{lid}/close", headers=headers)
    assert r.status_code == 400


# ---------- fisherman accepts a bid early (mobile app) ----------

def test_fisherman_can_accept_bid_on_own_listing(client, auction, sent_emails):
    lid = auction["listing_id"]
    place(client, lid, auction["company"], 2000)
    r = client.post(f"/v1/listings/lst_{lid}/accept", json={"bid_id": "x"},
                    headers={"Authorization": f"Bearer {auction['fisherman']}"})
    assert r.status_code == 200, r.text
    assert listing_status(lid) == "closed"


def test_fisherman_cannot_accept_someone_elses_listing(client, auction, sent_emails):
    lid = auction["listing_id"]
    db = SessionLocal()
    other_token = token_for(make_user(db, "other@test.com", "fisherman"))
    db.close()
    r = client.post(f"/v1/listings/lst_{lid}/accept", json={"bid_id": "x"},
                    headers={"Authorization": f"Bearer {other_token}"})
    assert r.status_code == 403
    assert listing_status(lid) == "active"


# ---------- push notification task ----------

def test_new_bid_queues_push_to_fisherman(client, auction, monkeypatch):
    pushed = []
    monkeypatch.setattr("app.expo_push.send_expo_push_notification",
                        lambda token, **kw: pushed.append((token, kw["title"])))
    db = SessionLocal()
    db.get(models.User, auction["ids"]["fisherman"]).expo_push_token = "ExponentPushToken[abcdefghijklmnop]"
    db.commit()
    db.close()

    place(client, auction["listing_id"], auction["company"], 2000)

    assert pushed == [("ExponentPushToken[abcdefghijklmnop]", "New bid on your auction")]
