from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.domain import USER_WALLET
from app.errors import ApiError
from app.models import Account, User
from app.schemas.auth import LoginRequest, RegisterRequest, TokenOut, UserOut
from app.security import create_access_token, current_user, hash_password, verify_password
from app.services.rate_limiter import limit_account_logins, limit_logins, limit_signups

router = APIRouter(prefix='/auth', tags=['auth'])

DEFAULT_CURRENCY = 'INR'


def user_out(user: User) -> UserOut:
    return UserOut(user_id=user.id, email=user.email, name=user.name)


@router.post('/register', status_code=201, response_model=UserOut, dependencies=[Depends(limit_signups)])
async def register(body: RegisterRequest, session: AsyncSession = Depends(get_session)) -> UserOut:
    """Create a user and their first (INR) wallet in one database transaction."""
    user = User(email=body.email.lower(), name=body.name, password_hash=await hash_password(body.password))
    session.add(user)
    try:
        await session.flush()  # assigns user.id and surfaces a duplicate email right here
    except IntegrityError:
        await session.rollback()
        raise ApiError(409, 'EMAIL_TAKEN', 'An account with this email already exists') from None
    session.add(Account(owner_id=user.id, account_type=USER_WALLET, currency=DEFAULT_CURRENCY))
    await session.commit()
    return user_out(user)


@router.post('/login', response_model=TokenOut, dependencies=[Depends(limit_logins)])
async def login(body: LoginRequest, session: AsyncSession = Depends(get_session)) -> TokenOut:
    await limit_account_logins(body.email)
    user = await session.scalar(select(User).where(User.email == body.email.lower()))
    # verify_password runs even when the user does not exist, so timing does not reveal that.
    if not await verify_password(body.password, user.password_hash if user else None) or user is None:
        raise ApiError(401, 'INVALID_CREDENTIALS', 'Email or password is incorrect')
    token, expires_in = create_access_token(user.id)
    return TokenOut(access_token=token, expires_in=expires_in)


@router.get('/me', response_model=UserOut)
async def me(user: User = Depends(current_user)) -> UserOut:
    return user_out(user)
