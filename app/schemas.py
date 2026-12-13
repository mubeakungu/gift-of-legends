from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=9, max_length=20)
    password: str = Field(min_length=6, max_length=128)
    referral_code: str | None = Field(default=None, max_length=16)


class LoginRequest(BaseModel):
    phone: str
    password: str


class DecisionRequest(BaseModel):
    upgrade: bool
