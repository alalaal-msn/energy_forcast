import os
from fastapi import FastAPI, BackgroundTasks
from pydantic import BaseModel
from typing import List, Optional
import httpx
import structlog
from datetime import datetime, timedelta
import time
import threading

logger = structlog.get_logger()

ORACLE_CONNECTOR_URL = os.getenv("ORACLE_CONNECTOR_URL", "http://host.docker.internal:8010")
DATA_SERVICE_URL = os.getenv("DATA_SERVICE_URL", "http://data-service:8001")

app = FastAPI(title="Scheduler Service", version="1.0.0")


class Tenant(BaseModel):
    id: str
    name: str
    industry: str


MODEL_TYPE_MAP = {
    "hourly": "lightgbm",
    "daily": "lightgbm_daily",
}


TRAIN_SERVICE_URL = os.getenv("TRAIN_SERVICE_URL", "http://train-service:8002")


def check_model_ready(tenant_id: str, model_type: str) -> bool:
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(f"{TRAIN_SERVICE_URL}/api/v1/models")
            if resp.status_code == 200:
                models = resp.json()
                for m in models:
                    if m.get("tenant_id") == tenant_id and m.get("model_type") == model_type and m.get("status") == "ready":
                        return True
    except Exception:
        pass
    return False


def wait_for_model(tenant_id: str, model_type_suffix: str, timeout: int = 300, interval: int = 15) -> bool:
    model_type = MODEL_TYPE_MAP.get(model_type_suffix, model_type_suffix)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check_model_ready(tenant_id, model_type):
            return True
        time.sleep(interval)
    return False


def get_all_tenants() -> List[Tenant]:
    try:
        with httpx.Client(timeout=10.0) as client:
            response = client.get("http://data-service:8001/api/v1/tenants")
            if response.status_code == 200:
                return [Tenant(**t) for t in response.json()]
    except Exception as e:
        logger.error(f"Failed to get tenants: {e}")
    return []


def sync_data(tenant_id: str, hours: int = 48) -> bool:
    try:
        with httpx.Client(timeout=120.0) as client:
            response = client.post(
                f"{ORACLE_CONNECTOR_URL}/sync",
                params={"tenant_id": tenant_id, "hours": hours}
            )
            logger.info(f"Data synced for {tenant_id}", status=response.status_code, result=response.text)
            if response.status_code == 200:
                try:
                    result = response.json()
                    return result.get("status") != "no_data" and result.get("records", 0) > 0
                except Exception:
                    return True
    except Exception as e:
        logger.error(f"Failed to sync data for {tenant_id}: {e}")
    return False


def trigger_training(tenant_id: str, model_type: str = "lightgbm"):
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                "http://train-service:8002/api/v1/train",
                json={
                    "tenant_id": tenant_id,
                    "model_type": model_type,
                    "force_retrain": True
                }
            )
            logger.info(f"Training triggered for {tenant_id}", status=response.status_code)
    except Exception as e:
        logger.error(f"Failed to trigger training: {e}")


def generate_prediction(tenant_id: str):
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                "http://predict-service:8003/api/v1/predict/24h",
                json={
                    "tenant_id": tenant_id,
                    "model_type": "lightgbm"
                }
            )
            logger.info(f"24h prediction generated for {tenant_id}", status=response.status_code)
    except Exception as e:
        logger.error(f"Failed to generate 24h prediction: {e}")


def trigger_daily_training(tenant_id: str, model_type: str = "lightgbm"):
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                "http://train-service:8002/api/v1/train/daily",
                json={
                    "tenant_id": tenant_id,
                    "model_type": model_type,
                    "force_retrain": True
                }
            )
            logger.info(f"Daily training triggered for {tenant_id}", status=response.status_code)
    except Exception as e:
        logger.error(f"Failed to trigger daily training: {e}")


def generate_daily_prediction(tenant_id: str):
    try:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                "http://predict-service:8003/api/v1/predict/7d/daily",
                json={
                    "tenant_id": tenant_id,
                    "model_type": "lightgbm"
                }
            )
            logger.info(f"Daily 7d prediction generated for {tenant_id}", status=response.status_code)
    except Exception as e:
        logger.error(f"Failed to generate daily prediction: {e}")


def sync_daily_data(tenant_id: str, days: int = 365) -> bool:
    try:
        with httpx.Client(timeout=120.0) as client:
            response = client.post(
                f"{ORACLE_CONNECTOR_URL}/sync-daily",
                params={"tenant_id": tenant_id, "days": days}
            )
            logger.info(f"Daily data synced for {tenant_id}", status=response.status_code, result=response.text)
            if response.status_code == 200:
                try:
                    result = response.json()
                    return result.get("status") != "no_data" and result.get("records", 0) > 0
                except Exception:
                    return True
    except Exception as e:
        logger.error(f"Failed to sync daily data for {tenant_id}: {e}")
    return False


def has_existing_model(tenant_id: str, model_type_suffix: str) -> bool:
    model_type = MODEL_TYPE_MAP.get(model_type_suffix, model_type_suffix)
    return check_model_ready(tenant_id, model_type)


def _process_tenant(tenant_id: str, is_daily: bool = False):
    if is_daily:
        has_data = sync_daily_data(tenant_id)
    else:
        has_data = sync_data(tenant_id)

    already_trained = has_existing_model(tenant_id, "daily" if is_daily else "hourly")

    if not has_data and not already_trained:
        logger.warning(f"Skipping {tenant_id}: no data synced and no existing model")
        return

    if is_daily:
        if has_data:
            trigger_daily_training(tenant_id)
            if not wait_for_model(tenant_id, "daily", timeout=300, interval=15):
                logger.warning(f"Daily model not ready for {tenant_id}, skipping prediction")
                return
        generate_daily_prediction(tenant_id)
    else:
        if has_data:
            trigger_training(tenant_id)
            if not wait_for_model(tenant_id, "hourly", timeout=300, interval=15):
                logger.warning(f"Hourly model not ready for {tenant_id}, skipping prediction")
                return
        generate_prediction(tenant_id)


def daily_training_job():
    logger.info("Starting daily training job")
    for tenant in get_all_tenants():
        _process_tenant(tenant.id, is_daily=False)
    logger.info("Daily training job completed")


def daily_daily_job():
    logger.info("Starting daily prediction job")
    for tenant in get_all_tenants():
        _process_tenant(tenant.id, is_daily=True)
    logger.info("Daily prediction job completed")


def run_scheduler():
    import schedule
    schedule.every().day.at("02:00").do(daily_training_job)
    schedule.every().day.at("02:05").do(daily_daily_job)
    schedule.every().day.at("02:30").do(daily_training_job)
    schedule.every().day.at("02:35").do(daily_daily_job)

    while True:
        schedule.run_pending()
        time.sleep(60)


@app.on_event("startup")
def startup_event():
    thread = threading.Thread(target=run_scheduler, daemon=True)
    thread.start()


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "scheduler"}


@app.post("/api/v1/scheduler/trigger")
async def trigger_now(background_tasks: BackgroundTasks):
    background_tasks.add_task(daily_training_job)
    background_tasks.add_task(daily_daily_job)
    return {"status": "triggered"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8004)
