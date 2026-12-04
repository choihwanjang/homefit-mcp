from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import Field, model_validator

from .models import StrictModel

KST = timezone(timedelta(hours=9))
HouseType = Literal["아파트", "오피스텔", "연립다세대"]


class HomeWorkplace(StrictModel):
    query: str = Field(min_length=2, max_length=150)
    label: str = Field(default="", max_length=30)
    arrive_by: str = Field(default="08:30", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    max_min: int = Field(default=60, ge=5, le=180)


class Family(StrictModel):
    kids: str | None = Field(default=None, max_length=30)


class HomeConditions(StrictModel):
    workplaces: list[HomeWorkplace] = Field(min_length=1, max_length=2)
    deal: Literal["전세", "월세"] = "전세"
    deposit_max_man: int | None = Field(default=None, ge=0, le=1000000)
    rent_max_man: int | None = Field(default=None, ge=0, le=10000)
    assets_man: int | None = Field(default=None, ge=0, le=1000000,
                                   description="보증금에 먼저 쓸 모아 둔 돈(만원). 월 부담 계산에만 쓰고 외부로 보내지 않음")
    area_m2: tuple[float, float] | None = None
    house_types: list[HouseType] = Field(default_factory=lambda: ["아파트"], min_length=1, max_length=3)
    priority: str = "both"
    family: Family | None = None
    arrival_date: date | None = None
    region_queries: list[str] | None = Field(default=None, min_length=1, max_length=12)
    top_k: int = Field(default=5, ge=1, le=8)

    @model_validator(mode="after")
    def validate_conditions(self):
        for index, workplace in enumerate(self.workplaces, 1):
            if not workplace.label.strip():
                workplace.label = f"직장{index}"
        labels = [w.label for w in self.workplaces]
        if len(set(labels)) != len(labels):
            raise ValueError("직장 label은 서로 달라야 합니다.")
        if self.priority not in {"both", "fair"} and self.priority not in {f"favor:{label}" for label in labels}:
            raise ValueError("priority는 both, fair 또는 favor:<직장 label>이어야 합니다.")
        if len(set(self.house_types)) != len(self.house_types):
            raise ValueError("house_types를 중복 입력하지 마세요.")
        if self.area_m2 and not (0 < self.area_m2[0] <= self.area_m2[1] <= 1000):
            raise ValueError("면적은 0보다 큰 최소값과 그 이상의 최대값으로 입력하세요.")
        if self.arrival_date and self.arrival_date.weekday() >= 5:
            raise ValueError("출근 검증 날짜는 평일로 입력하세요.")
        return self

    def normalized(self, now: datetime | None = None):
        now = now or datetime.now(KST)
        now = now.astimezone(KST)
        assumptions = []
        area = self.area_m2
        if area is None:
            area = (15, 35) if self.house_types == ["오피스텔"] else (55, 62)
            assumptions.append(f"전용면적 {area[0]}~{area[1]}㎡를 가정했습니다.")
        deposit = self.deposit_max_man
        if deposit is None:
            deposit = 40000 if self.deal == "전세" else 2000
            assumptions.append(f"보증금 상한 {deposit:,}만원을 가정했습니다.")
        rent = self.rent_max_man
        if self.deal == "월세" and rent is None:
            rent = 60
            assumptions.append("월세 상한 60만원(관리비 미포함)을 가정했습니다.")
        target = self.arrival_date
        if target is None:
            target = now.date() + timedelta(days=1)
            while target.weekday() >= 5:
                target += timedelta(days=1)
            assumptions.append(f"출근 날짜는 다음 평일 {target.isoformat()}입니다. 공휴일 여부는 확인하지 않았습니다.")
        arrivals = []
        for workplace in self.workplaces:
            if "arrive_by" not in workplace.model_fields_set:
                assumptions.append(f"{workplace.label}: 08:30 도착을 가정했습니다.")
            if "max_min" not in workplace.model_fields_set:
                assumptions.append(f"{workplace.label}: 편도 상한 60분을 가정했습니다.")
            hour, minute = map(int, workplace.arrive_by.split(":"))
            arrival = datetime(target.year, target.month, target.day, hour, minute, tzinfo=KST)
            if arrival <= now:
                raise ValueError("출근 도착 시각은 현재보다 미래여야 합니다.")
            if arrival > now + timedelta(days=7):
                raise ValueError("출근 날짜는 향후 7일 이내로 입력하세요.")
            arrivals.append(arrival.isoformat())
        result = self.model_copy(update={"area_m2": area, "deposit_max_man": deposit, "rent_max_man": rent,
                                         "arrival_date": target})
        return result, assumptions, arrivals


def recent_months(now: datetime | None = None):
    today = (now or datetime.now(KST)).date()
    month = today.year * 12 + today.month - 1
    return [f"{(month - offset) // 12:04d}{(month - offset) % 12 + 1:02d}" for offset in (3, 2, 1)]


def parse_money(value: str | float | None) -> float | None:
    text = ("" if value is None else str(value)).strip().replace(",", "")
    if not re.fullmatch(r"\d+(?:\.\d+)?", text):
        return None
    return float(text)
