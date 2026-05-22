import os
from typing import Optional

DATABASE_URL: str = os.getenv(
    "DATABASE_URL",
    "postgresql://energy_user:energy_pass@localhost:5432/energy_forecast"
)

REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379")

INFLUXDB_URL: str = os.getenv("INFLUXDB_URL", "http://localhost:8086")
INFLUXDB_TOKEN: str = os.getenv("INFLUXDB_TOKEN", "my-super-secret-token")
INFLUXDB_ORG: str = os.getenv("INFLUXDB_ORG", "energy")
INFLUXDB_BUCKET: str = os.getenv("INFLUXDB_BUCKET", "predictions")

MODEL_DIR: str = os.getenv("MODEL_DIR", "/app/saved_models")

AIRFLOW__CORE__EXECUTOR: str = os.getenv("AIRFLOW__CORE__EXECUTOR", "LocalExecutor")
AIRFLOW__DATABASE__SQL_ALCHEMY_CONN: str = os.getenv(
    "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN",
    "postgresql+psycopg2://energy_user:energy_pass@localhost:5432/airflow"
)

LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

MAX_TENANTS: int = int(os.getenv("MAX_TENANTS", "100"))
DEFAULT_MODEL_TYPE: str = os.getenv("DEFAULT_MODEL_TYPE", "lightgbm")

TRAIN_TIMEOUT_SECONDS: int = int(os.getenv("TRAIN_TIMEOUT_SECONDS", "1800"))
PREDICTION_TIMEOUT_SECONDS: int = int(os.getenv("PREDICTION_TIMEOUT_SECONDS", "30"))
