from app import models
from app.database import SessionLocal


def bid(client, listing_id, token, amount):
    return client.post(
        f"/marketplace/{listing_id}/bid",
        json={"amount": amount},
        headers={"Authorization": f"Bearer {token}"},
    )


def saved_bids():
    db = SessionLocal()
    try:
        return [b.amount for b in db.query(models.Bid).order_by(models.Bid.id)]
    finally:
        db.close()


# ---------- REST endpoint ----------

def test_valid_bid_is_saved(client, auction):
    r = bid(client, auction["listing_id"], auction["company"], 1200)
    assert r.status_code == 200
    assert saved_bids() == [1200]


def test_first_bid_must_beat_min_price_plus_10_percent(client, auction):
    r = bid(client, auction["listing_id"], auction["company"], 1100)
    assert r.status_code == 400
    assert saved_bids() == []


def test_bid_must_beat_current_highest(client, auction):
    bid(client, auction["listing_id"], auction["company"], 1500)
    r = bid(client, auction["listing_id"], auction["company"], 1400)
    assert r.status_code == 400
    assert saved_bids() == [1500]


def test_bid_rejected_when_wallet_too_small(client, auction):
    r = bid(client, auction["listing_id"], auction["poor"], 1200)
    assert r.status_code == 400
    assert "wallet" in r.json()["detail"].lower()


def test_only_companies_can_bid(client, auction):
    r = bid(client, auction["listing_id"], auction["fisherman"], 1200)
    assert r.status_code == 403


def test_bid_requires_login(client, auction):
    r = client.post(f"/marketplace/{auction['listing_id']}/bid", json={"amount": 1200})
    assert r.status_code == 401


def test_rest_bid_is_broadcast_to_watchers(client, auction):
    lid = auction["listing_id"]
    with client.websocket_connect(f"/ws/bidding/{lid}") as watcher:
        bid(client, lid, auction["company"], 1300)
        msg = watcher.receive_json()
    assert msg["event"] == "new_bid"
    assert msg["amount"] == 1300


# ---------- WebSocket ----------

def test_websocket_bid_is_validated_saved_and_broadcast(client, auction):
    lid = auction["listing_id"]
    with client.websocket_connect(f"/ws/bidding/{lid}") as watcher, \
         client.websocket_connect(f"/ws/bidding/{lid}?token={auction['company']}") as bidder:
        bidder.send_json({"amount": 2000})
        assert watcher.receive_json()["amount"] == 2000
        assert bidder.receive_json()["amount"] == 2000
    assert saved_bids() == [2000]


def test_websocket_rejects_low_bid(client, auction):
    lid = auction["listing_id"]
    with client.websocket_connect(f"/ws/bidding/{lid}?token={auction['company']}") as bidder:
        bidder.send_json({"amount": 50})
        msg = bidder.receive_json()
    assert msg["event"] == "error"
    assert saved_bids() == []


def test_websocket_ignores_fake_bids_without_login(client, auction):
    """The old code echoed any message as a bid. Now an anonymous message is refused."""
    lid = auction["listing_id"]
    with client.websocket_connect(f"/ws/bidding/{lid}") as anon:
        anon.send_json({"company_id": 1, "bid_amount": 999999})
        msg = anon.receive_json()
    assert msg["event"] == "error"
    assert saved_bids() == []


def test_websocket_refuses_bad_token(client, auction):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/bidding/{auction['listing_id']}?token=garbage") as ws:
            ws.receive_text()
