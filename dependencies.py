from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from config import get_settings
from database import get_db
from models import User
from services.auth_service import decode_token


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login")

DbSession = Annotated[Session, Depends(get_db)]


def _http_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message, "details": {}})


def get_current_user(db: DbSession, token: Annotated[str, Depends(oauth2_scheme)]) -> User:
    try:
        payload = decode_token(token)
    except ValueError as exc:
        raise _http_error(status.HTTP_401_UNAUTHORIZED, "INVALID_TOKEN", "Token yaroqsiz") from exc

    user_id = payload.get("sub")
    if user_id is None:
        raise _http_error(status.HTTP_401_UNAUTHORIZED, "INVALID_TOKEN", "Token yaroqsiz")

    user = db.get(User, int(user_id))
    if user is None:
        raise _http_error(status.HTTP_401_UNAUTHORIZED, "USER_NOT_FOUND", "Foydalanuvchi topilmadi")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_role(role: str):
    def dependency(current_user: CurrentUser) -> User:
        if current_user.role != role:
            raise _http_error(status.HTTP_403_FORBIDDEN, "FORBIDDEN", "Bu amal uchun ruxsat yo'q")
        return current_user

    return dependency


def require_internal_token(x_internal_token: Annotated[str | None, Header()] = None) -> None:
    settings = get_settings()
    if x_internal_token != settings.internal_api_token:
        raise _http_error(status.HTTP_403_FORBIDDEN, "INVALID_INTERNAL_TOKEN", "Internal token noto'g'ri")

