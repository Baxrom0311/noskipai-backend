from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select

from dependencies import DbSession
from models import User
from response_utils import serialize_user
from schemas.user import UserCreate, UserLogin
from services.auth_service import create_access_token, hash_password, verify_password
from services.rate_limiter import login_ip_limiter, login_phone_limiter


router = APIRouter(prefix="/auth", tags=["Auth"])


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(payload: UserCreate, db: DbSession):
    """Register a new user and return an access token."""
    existing = db.scalar(select(User).where(User.phone == payload.phone))
    if existing is not None:
        raise _http_error(status.HTTP_400_BAD_REQUEST, "PHONE_ALREADY_EXISTS", "Bu telefon raqam allaqachon ro'yxatdan o'tgan")

    user = User(
        full_name=payload.full_name,
        phone=payload.phone,
        password_hash=hash_password(payload.password),
        role=payload.role,
        age=payload.age,
        gender=payload.gender,
        language=payload.language,
        timezone=payload.timezone,
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token(user.id, user.role)
    return {"data": {"user": serialize_user(user), "access_token": token, "token_type": "bearer"}}


@router.post("/login")
def login(payload: UserLogin, request: Request, db: DbSession):
    """Authenticate a user and return an access token."""
    if request.client is not None:
        login_ip_limiter.check(request.client.host)
    login_phone_limiter.check(payload.phone)

    user = db.scalar(select(User).where(User.phone == payload.phone))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise _http_error(status.HTTP_401_UNAUTHORIZED, "INVALID_CREDENTIALS", "Telefon yoki parol noto'g'ri")

    token = create_access_token(user.id, user.role)
    return {"data": {"user": serialize_user(user), "access_token": token, "token_type": "bearer"}}

