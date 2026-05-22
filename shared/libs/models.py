from dataclasses import dataclass
from typing import Optional
from pydantic import BaseModel


@dataclass
class TenantConfig:
    id: str
    name: str
    industry: str
    model_type: str = "lightgbm"
    retrain_frequency_hours: int = 24


class PredictionRequest(BaseModel):
    tenant_id: str
    target_date: str
    model_type: Optional[str] = "lightgbm"


class PredictionResult(BaseModel):
    prediction_id: int
    tenant_id: str
    target_date: str
    predicted_load: float
    confidence_lower: float
    confidence_upper: float
    model_type: str


@dataclass
class ModelMetadata:
    tenant_id: str
    model_type: str
    accuracy: float
    trained_at: str
    model_version: str


FEATURE_COLUMNS = [
    "hour_of_day", "day_of_week", "day_of_month", "month",
    "is_holiday", "temperature", "humidity",
    "lag_1", "lag_7", "lag_24", "lag_168", "lag_336", "lag_720",
    "rolling_mean_24", "rolling_std_24", "rolling_mean_168", "rolling_mean_720",
    "day_of_year", "week_of_year", "is_weekend",
    "hour_sin", "hour_cos", "dow_sin", "dow_cos",
    "month_sin", "month_cos", "doy_sin", "doy_cos"
]