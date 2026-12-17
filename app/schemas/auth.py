from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.schemas.common import RequestModel


class RegisterRequest(RequestModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8)

    @field_validator('password')
    @classmethod
    def _bcrypt_limit(cls, value: str) -> str:
        # bcrypt only looks at the first 72 bytes; refuse longer passwords instead of truncating them.
        if len(value.encode()) > 72:
            raise ValueError('password must be at most 72 bytes')
        return value


class LoginRequest(RequestModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class UserOut(BaseModel):
    user_id: UUID
    email: str
    name: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = 'bearer'  # noqa: S105 (not a secret)
    expires_in: int
