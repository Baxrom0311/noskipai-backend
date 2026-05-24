import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Ensure backend package is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from models.base import Base
from models import *  # noqa: F401,F403
from models.user import User
from services.auth_service import create_access_token, hash_password


@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def test_client(db):
    """FastAPI TestClient with in-memory DB override."""
    from database import get_db
    from main import app

    def _override_get_db():
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture()
def doctor_user(db):
    user = User(
        full_name="Dr. Test",
        phone="+998901234567",
        password_hash=hash_password("test123"),
        role="doctor",
        language="uz",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture()
def patient_user(db):
    user = User(
        full_name="Patient Test",
        phone="+998907654321",
        password_hash=hash_password("test123"),
        role="patient",
        language="uz",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture()
def doctor_token(doctor_user):
    return create_access_token(doctor_user.id, "doctor")


@pytest.fixture()
def patient_token(patient_user):
    return create_access_token(patient_user.id, "patient")
