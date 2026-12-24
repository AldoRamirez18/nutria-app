from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AccountCredentials(BaseModel):
    username: str = Field(
        min_length=3,
        max_length=32,
        pattern=r"^[a-zA-Z0-9_.-]+$",
    )
    password: str = Field(min_length=12, max_length=128)

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip().lower()


class AuthResponse(BaseModel):
    username: str
    role: Literal["user", "admin"]


class AdminUserResponse(BaseModel):
    username: str
    registered_at: str
    last_login_at: str | None
    login_count: int


class AdminLoginEventResponse(BaseModel):
    username: str
    occurred_at: str


class AdminUsersResponse(BaseModel):
    users: list[AdminUserResponse]
    logins: list[AdminLoginEventResponse]


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    height_cm: float = Field(gt=0, le=250)


class WeightCreate(BaseModel):
    weight_kg: float = Field(gt=0, le=500)
    logged_at: date = Field(default_factory=date.today)


class PantryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    quantity: float = Field(gt=0, le=100000)
    unit: Literal["g", "kg"]


class MealCreate(BaseModel):
    fdc_id: int = Field(gt=0)
    portion_grams: float = Field(gt=0, le=10000)


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    height_cm: float | None


class WeightResponse(BaseModel):
    id: int
    weight_kg: float
    logged_at: date


class PantryResponse(BaseModel):
    id: int
    name: str
    quantity_grams: float
    added_at: str


class MealResponse(BaseModel):
    id: int
    fdc_id: int | None
    data_source: str
    name: str
    calories: int
    protein_g: float
    carbs_g: float
    fat_g: float
    portion_grams: float | None
    eaten_at: str