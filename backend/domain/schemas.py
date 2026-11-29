from typing import Annotated, Literal

from pydantic import BaseModel, Field

Code = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9-]{2,38}$")]
Force = Annotated[float, Field(ge=0, le=40, allow_inf_nan=False)]


class ScreenInput(BaseModel):
    accession: Code
    edition: int = Field(ge=1)
    workshop: str = Field(min_length=2, max_length=90)
    construction: Literal["washi", "mulberry"]


class CouponInput(BaseModel):
    code: Code
    side: Literal["left", "right"]
    cycle: int = Field(ge=1, le=50)
    resistance: list[Force] = Field(min_length=8, max_length=8)


class StudyInput(BaseModel):
    left_coupon: Code
    right_coupon: Code


class DossierInput(BaseModel):
    study_id: int = Field(gt=0)
    catalog_ref: Code


class LoanRequest(BaseModel):
    accession: Code
    planned_folds: int = Field(ge=1, le=100000)
    idempotency_key: Code


class LoanReturnItem(BaseModel):
    side: Literal["left", "right"]
    actual_folds: int = Field(ge=0, le=100000)


class LoanReturnInput(BaseModel):
    returns: list[LoanReturnItem] = Field(min_length=1, max_length=2)
    idempotency_key: Code
    note: str = Field(default="", max_length=300)


class StopLineInput(BaseModel):
    construction: Literal["washi", "mulberry"]
    stop_force: float = Field(gt=0, le=40, allow_inf_nan=False)


class HingeSwitchInput(BaseModel):
    workshop: str = Field(min_length=2, max_length=90)
