# OceanCred

![Backend tests](https://github.com/Sourabh-kr823/OceanCred/actions/workflows/tests.yml/badge.svg)

OceanCred includes three apps:
- Backend API in backend
- Web app in web
- Mobile app in mobile

## Prerequisites

- Python 3.10+ (python3 command available)
- PostgreSQL 14+ (or just Docker, see below)
- Node.js 18+ and npm
- npx available (comes with npm)

## Environment Configuration

Before running the application, you must set up the necessary environment variables for the backend. Create a `.env` file in the `backend` directory (`backend/.env`) with the following required parameters (replace the dummy values with your actual credentials):

```env
# Auth (required) - generate the key with:
#   python -c "import secrets; print(secrets.token_urlsafe(48))"
JWT_SECRET_KEY=your_long_random_secret
ADMIN_EMAIL=you@example.com
ADMIN_PASSWORD=choose_a_strong_password

# Gemini API Key for AI Image Analysis
GEMINI_API_KEY=your_gemini_api_key_here

# Database - PostgreSQL (falls back to a local SQLite file if not set)
DATABASE_URL=postgresql+psycopg://seacred:seacred@localhost:5432/seacred

# Background jobs (optional) - leave empty to run tasks inside the API
REDIS_URL=redis://localhost:6379/0
AUCTION_SWEEP_SECONDS=60

# SMTP Configuration for Email Notifications
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your_email@gmail.com
SMTP_PASSWORD=your_app_password
SMTP_FROM_EMAIL=your_email@gmail.com
SMTP_USE_TLS=true
```

## First-Time Setup

### 1) Backend setup

From project root:

```bash
cd backend
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cd ..
```

Note:
- The root launcher automatically uses backend/venv/bin/python if it exists.

### 2) Web dependencies

From project root:

```bash
cd web
npm install
cd ..
```

### 3) Mobile dependencies

From project root:

```bash
cd mobile
npm install
cd ..
```

## Run Entire Project (Recommended)

From project root, you can start all services together. 

**For macOS/Linux:**
```bash
python3 run.py
```

**For Windows:**
You can either run the Python launcher:
```cmd
python run.py
```
Or simply use the provided batch script:
```cmd
start.bat
```
*(Alternatively, you can run `.\start.ps1` in PowerShell)*

This starts all services:
- Backend API on http://0.0.0.0:8080
- Web app on http://localhost:5173
- Mobile app with Expo via npx expo start

Stop all with Ctrl+C.

## Run Services Individually

### Backend only

```bash
cd backend
source venv/bin/activate
python run.py
```

### Web only

```bash
cd web
npm run dev
```

### Mobile only

```bash
cd mobile
npx expo start
```

## Database (PostgreSQL)

The backend stores its data in PostgreSQL through SQLAlchemy. Tables are created automatically when the API starts.

**With Docker:** `docker compose up --build` starts PostgreSQL along with everything else (see below).

**Without Docker:** install PostgreSQL, then create a user and database:

```bash
psql -U postgres -c "CREATE USER seacred WITH PASSWORD 'seacred';"
psql -U postgres -c "CREATE DATABASE seacred OWNER seacred;"
```

and set `DATABASE_URL=postgresql+psycopg://seacred:seacred@localhost:5432/seacred` in `backend/.env`.

**Moving data from the old SQLite database:** start the API once against the new database (or let the script create the tables), then run from `backend/`:

```bash
python scripts/sqlite_to_postgres.py sql_app.db postgresql+psycopg://seacred:seacred@localhost:5432/seacred
```

It copies every row with the same ids and resets the id counters. If `DATABASE_URL` is not set, the backend still runs on a local SQLite file (`sql_app.db`).

## Background Jobs (Celery + Redis)

Slow or scheduled work runs outside the API in Celery workers, with Redis as the message broker:

| Task | Triggered by | What it does |
|------|--------------|--------------|
| `close_expired_auctions` | Celery Beat, every `AUCTION_SWEEP_SECONDS` | Closes every active auction past its `closes_at`: picks the winner, pays the fisherman (90%) and platform (10%), issues the certificate |
| `send_winner_invoice` | an auction closing | Generates the PDF invoice and emails it to the winner |
| `send_outbid_email` | an auction closing | Emails each company that was outbid |
| `send_bid_push` | a new bid | Sends an Expo push notification to the fisherman |

Closing is safe to run from several places at once (Beat, an admin, or the fisherman accepting a bid): the listing is claimed with a single conditional `UPDATE`, so an auction is never paid out twice. Email and push tasks retry up to 3 times with backoff.

**Run with Docker (easiest)** - starts PostgreSQL, Redis, the API, a worker and Beat:

```bash
docker compose up --build
```

**Run by hand** - start Redis, then in three terminals from `backend/`:

```bash
uvicorn app.main:app --port 8080 --reload
celery -A app.worker worker --loglevel=info
celery -A app.worker beat --loglevel=info
```

If `REDIS_URL` is not set, tasks run immediately inside the API process instead, so the app still works without Redis, but auctions are only closed manually (`POST /marketplace/{id}/close`, admin only) or when the fisherman accepts a bid.

## Running the Tests

```bash
cd backend
source venv/bin/activate
pytest                      # on SQLite, no setup needed

# on PostgreSQL (the same database the app uses in production)
TEST_DATABASE_URL=postgresql+psycopg://seacred:seacred@localhost:5432/seacred_test pytest
```

GitHub Actions runs the full suite against PostgreSQL 16 on every push and pull request (`.github/workflows/tests.yml`).

The tests cover the bidding rules (minimum price, highest bid, wallet balance, company-only access) for both the REST endpoint and the live WebSocket, and the Celery tasks: closing expired auctions, payouts, never paying twice, winner and outbid emails, and push notifications. Tasks run inline during tests, so Redis is not needed.

## Expo QR Code

When mobile starts, Expo prints a QR code in the terminal.
- Android: scan with Expo Go
- iOS: scan with Camera app or Expo Go

If QR is not visible, press ? in the Expo terminal to see available commands.

## Screenshots

### Mobile App

| | | | |
|---|---|---|---|
| ![Auction Notification](screenshots/img-auction-notification.jpeg) | ![Upload Waste](screenshots/img-upload-waste.jpeg) | ![Select Area](screenshots/img-select-area.jpeg) | ![Wallet](screenshots/img-wallet.jpeg) |
| **Auction Winner Notification** | **Upload Waste Screen** | **Select Area Screen** | **My Wallet** |
| | | | |
| ![Upload Complete](screenshots/img-upload-complete.jpeg) | ![Marketplace](screenshots/img-marketplace.jpeg) | ![Profile](screenshots/img-profile.jpeg) | |
| **Upload Complete** | **Marketplace** | **Profile Screen** | |

### Web App

**Company Dashboard** - High-level overview with wallet balance, credits purchased, total spent, and wins
![Company Dashboard](screenshots/web-ss-dashboard.jpeg)

## Troubleshooting

- Error: python command not found
	- Use python3 run.py from project root.

- Error: backend venv not found
	- Create it in backend with python3 -m venv venv and install requirements.

- Port conflict (for example 8080 or 5173)
	- Stop conflicting processes, then restart.
