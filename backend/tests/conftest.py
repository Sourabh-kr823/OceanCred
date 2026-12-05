import os
import sys
from datetime import datetime, timedelta

import pytest

# Test settings must be in place before the app is imported.
os.environ["JWT_SECRET_KEY"] = "test-secret"
# Tests use SQLite by default. Set TEST_DATABASE_URL to run them against PostgreSQL, e.g.
#   TEST_DATABASE_URL=postgresql+psycopg://seacred:seacred@localhost:5432/seacred_test pytest
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", "sqlite:///./test_oceancred.db")
os.environ.pop("ADMIN_EMAIL", None)
os.environ.pop("ADMIN_PASSWORD", None)
os.environ.pop("REDIS_URL", None)  # Celery runs tasks inline during tests
os.environ.pop("SMTP_HOST", None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from app import dependencies, models  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def make_user(db, email, role, balance=10_000.0):
    user = models.User(
        email=email,
        hashed_password=dependencies.get_password_hash("pw"),
        role=role,
        name=email.split("@")[0],
        wallet_balance=balance,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def token_for(user):
    return dependencies.create_access_token({"sub": user.email, "role": user.role})


@pytest.fixture
def auction():
    """An active listing (min price 1000, so the first bid must beat 1100) and two users."""
    db = SessionLocal()
    fisherman = make_user(db, "fisher@test.com", "fisherman")
    company = make_user(db, "acme@test.com", "company", balance=5_000)
    poor = make_user(db, "poor@test.com", "company", balance=500)
    admin = make_user(db, "admin@test.com", "admin", balance=0)
    credit = models.Credit(fisherman_id=fisherman.id, weight=2.0, status="listed")
    db.add(credit)
    db.commit()
    listing = models.Listing(
        credit_id=credit.id,
        min_price=1000,
        status="active",
        closes_at=datetime.utcnow() + timedelta(hours=1),
    )
    db.add(listing)
    db.commit()
    data = {
        "listing_id": listing.id,
        "company": token_for(company),
        "poor": token_for(poor),
        "fisherman": token_for(fisherman),
        "admin": token_for(admin),
        "ids": {"fisherman": fisherman.id, "company": company.id,
                "poor": poor.id, "admin": admin.id},
    }
    db.close()
    return data
