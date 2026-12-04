import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from contextlib import asynccontextmanager

from . import models, database, dependencies
from .routers import auth, admin, company, marketplace, live_bidding, mobile_api

models.Base.metadata.create_all(bind=database.engine)


def create_admin_seed(db: Session):
    """Create the first admin account from ADMIN_EMAIL / ADMIN_PASSWORD in .env."""
    admin_email = os.getenv("ADMIN_EMAIL")
    admin_password = os.getenv("ADMIN_PASSWORD")
    if not admin_email or not admin_password:
        print("ADMIN_EMAIL / ADMIN_PASSWORD not set; skipping admin seed.")
        return
    if db.query(models.User).filter(models.User.email == admin_email).first():
        return
    db.add(
        models.User(
            email=admin_email,
            hashed_password=dependencies.get_password_hash(admin_password),
            role="admin",
            name="Platform Admin",
        )
    )
    db.commit()
    print(f"Seed data: admin user created ({admin_email})")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Setup - runs on startup
    db = database.SessionLocal()
    try:
        create_admin_seed(db)
    finally:
        db.close()
    yield
    # Cleanup - runs on shutdown


app = FastAPI(title="SeaCred API", lifespan=lifespan)

# Allow CORS for frontend calls
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(company.router)
app.include_router(marketplace.router)
app.include_router(live_bidding.router)
app.include_router(mobile_api.router, prefix="/v1")


@app.get("/")
def root():
    return {
        "message": "Welcome to SeaCred API. Check out /docs for interactive documentation."
    }
