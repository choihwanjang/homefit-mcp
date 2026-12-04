from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Amenity = Literal["마트", "편의점", "병원", "약국", "공원", "운동시설", "어린이집"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Location(StrictModel):
    name: str = Field(min_length=1, max_length=100, description="주소 또는 '서울 사당역'처럼 구체적인 장소명")
    longitude: float | None = Field(default=None, ge=124, le=132)
    latitude: float | None = Field(default=None, ge=33, le=39)

    @model_validator(mode="after")
    def coordinate_pair(self):
        if (self.longitude is None) != (self.latitude is None):
            raise ValueError("경도와 위도를 함께 입력하세요.")
        return self


class Workplace(StrictModel):
    location: Location
    max_commute_minutes: int = Field(default=40, ge=5, le=180)
    days_per_week: int = Field(default=5, ge=1, le=7)


class RecommendationRequest(StrictModel):
    household_type: Literal["1인가구", "신혼부부"]
    workplaces: list[Workplace] = Field(min_length=1, max_length=2)
    candidates: list[Location] | None = Field(
        default=None, min_length=1, max_length=12,
        description="비워 두면 서울의 기본 역세권 8곳을 탐색합니다. 동네 전체가 아닌 대표 지점 비교입니다.",
    )
    amenities: list[Amenity] = Field(default_factory=lambda: ["마트", "병원", "공원"], max_length=5)
    radius_m: int = Field(default=800, ge=100, le=2000)
    commute_weight: float = Field(default=0.7, ge=0, le=1)
    top_k: int = Field(default=3, ge=1, le=5)

    @model_validator(mode="after")
    def validate_household(self):
        expected = 2 if self.household_type == "신혼부부" else 1
        if len(self.workplaces) != expected:
            raise ValueError(f"{self.household_type}는 직장 조건 {expected}개가 필요합니다.")
        if len(self.amenities) != len(set(self.amenities)):
            raise ValueError("생활 인프라 항목을 중복 입력하지 마세요.")
        if self.candidates and len({p.name for p in self.candidates}) != len(self.candidates):
            raise ValueError("후보 이름을 중복 입력하지 마세요.")
        return self


class ResolvedLocation(StrictModel):
    name: str
    longitude: float
    latitude: float
    address: str = ""
    source_url: str | None = None
    resolution: str


def haversine_m(a: ResolvedLocation, b: ResolvedLocation) -> float:
    lat1, lat2 = math.radians(a.latitude), math.radians(b.latitude)
    dlat = lat2 - lat1
    dlon = math.radians(b.longitude - a.longitude)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371000 * 2 * math.asin(min(1, math.sqrt(h)))
