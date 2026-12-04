import json
from typing import Dict, List, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status

from .. import dependencies, models
from ..database import SessionLocal
from ..services.bidding import BidError, bid_event, create_bid, notify_fisherman

router = APIRouter(tags=["Live Bidding WebSockets"])


class ConnectionManager:
    def __init__(self):
        # Maps listing_id to a list of active websocket connections
        self.active_connections: Dict[int, List[WebSocket]] = {}

    async def connect(self, websocket: WebSocket, listing_id: int):
        await websocket.accept()
        self.active_connections.setdefault(listing_id, []).append(websocket)

    def disconnect(self, websocket: WebSocket, listing_id: int):
        if listing_id not in self.active_connections:
            return
        try:
            self.active_connections[listing_id].remove(websocket)
        except ValueError:
            return
        if not self.active_connections[listing_id]:
            del self.active_connections[listing_id]

    async def broadcast(self, message: str, listing_id: int):
        """Send to all subscribers; drop stale sockets so one closed tab does not break others."""
        if listing_id not in self.active_connections:
            return
        stale: List[WebSocket] = []
        for connection in list(self.active_connections[listing_id]):
            try:
                await connection.send_text(message)
            except Exception:
                stale.append(connection)
        for ws in stale:
            self.disconnect(ws, listing_id)


manager = ConnectionManager()


async def send_error(websocket: WebSocket, detail: str):
    try:
        await websocket.send_text(json.dumps({"event": "error", "detail": detail}))
    except Exception:
        pass  # client already gone


@router.websocket("/ws/bidding/{listing_id}")
async def websocket_endpoint(websocket: WebSocket, listing_id: int, token: Optional[str] = None):
    """
    Live auction feed for one listing.

    - Anyone can connect to watch bids arrive.
    - To place a bid over the socket, connect with ?token=<JWT> from a company
      account and send {"amount": 1500}. The bid goes through the same checks
      as POST /marketplace/{id}/bid and is saved before it is broadcast.
    """
    company_id: Optional[int] = None
    if token:
        db = SessionLocal()
        try:
            user = dependencies.get_user_from_token(token, db)
        finally:
            db.close()
        if user is None:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        company_id = user.id if user.role == "company" else None

    await manager.connect(websocket, listing_id)
    try:
        while True:
            raw = await websocket.receive_text()

            if company_id is None:
                await send_error(websocket, "Log in with a company account to place bids.")
                continue

            try:
                amount = json.loads(raw)["amount"]
            except (ValueError, KeyError, TypeError):
                await send_error(websocket, 'Send bids as JSON: {"amount": <number>}')
                continue

            db = SessionLocal()
            try:
                # Re-load the company so the wallet balance is current.
                company = db.get(models.User, company_id)
                bid = create_bid(db, listing_id, company, amount)
                message = bid_event(bid, company.name or f"Company {company.id}")
                notify_fisherman(db, bid)
            except BidError as e:
                await send_error(websocket, str(e))
                continue
            finally:
                db.close()

            await manager.broadcast(message, listing_id)

    except WebSocketDisconnect:
        manager.disconnect(websocket, listing_id)
