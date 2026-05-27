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
PREDICT_SERVICE_URL = os.getenv("PREDICT_SERVICE_URL", "http://predict-service:8003")


def log_task(tenant_id: str, task_type: str, status: str, message: str = None, started_at: datetime = None, completed_at: datetime = None, job_type: str = None):
    try:
        with httpx.Client(timeout=5.0) as client:
            client.post(
                f"{DATA_SERVICE_URL}/api/v1/task-logs",
                json={
                    "tenant_id": tenant_id,
                    "task_type": task_type,
                    "status": status,
                    "message": message,
                    "started_at": started_at.isoformat() if started_at else None,
                    "completed_at": completed_at.isoformat() if completed_at else None,
                    "job_type": job_type,
                }
            )
    except Exception:
        pass


def check_model_ready(tenant_id: str, model_type: str) -> bool:
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(f"{TRAIN_SERVICE_URL}/api/v1/models")
            if resp.status_code == 200:
                data = resp.json()
                models = data.get("records", []) if isinstance(data, dict) else data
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
    started_at = datetime.now()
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
                    ok = result.get("status") != "no_data" and result.get("records", 0) > 0
                    log_task(tenant_id, "sync", "success" if ok else "skipped", f"同步{result.get('records', 0)}条", started_at, datetime.now(), "hourly")
                    return ok
                except Exception:
                    log_task(tenant_id, "sync", "success", "同步完成", started_at, datetime.now(), "hourly")
                    return True
            log_task(tenant_id, "sync", "failed", f"HTTP {response.status_code}", started_at, datetime.now(), "hourly")
    except Exception as e:
        logger.error(f"Failed to sync data for {tenant_id}: {e}")
        log_task(tenant_id, "sync", "failed", str(e), started_at, datetime.now(), "hourly")
    return False


def trigger_training(tenant_id: str, model_type: str = "lightgbm"):
    started_at = datetime.now()
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{TRAIN_SERVICE_URL}/api/v1/train",
                json={
                    "tenant_id": tenant_id,
                    "model_type": model_type,
                    "force_retrain": True
                }
            )
            ok = response.status_code == 200
            logger.info(f"Training triggered for {tenant_id}", status=response.status_code)
            log_task(tenant_id, "train_hourly", "started" if ok else "failed", None, started_at, datetime.now(), "hourly")
    except Exception as e:
        logger.error(f"Failed to trigger training: {e}")
        log_task(tenant_id, "train_hourly", "failed", str(e), started_at, datetime.now(), "hourly")


def generate_prediction(tenant_id: str):
    started_at = datetime.now()
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{PREDICT_SERVICE_URL}/api/v1/predict/24h",
                json={
                    "tenant_id": tenant_id,
                    "model_type": "lightgbm"
                }
            )
            ok = response.status_code == 200
            logger.info(f"24h prediction generated for {tenant_id}", status=response.status_code)
            log_task(tenant_id, "predict_24h", "success" if ok else "failed", None, started_at, datetime.now(), "hourly")
    except Exception as e:
        logger.error(f"Failed to generate 24h prediction: {e}")
        log_task(tenant_id, "predict_24h", "failed", str(e), started_at, datetime.now(), "hourly")


def trigger_daily_training(tenant_id: str, model_type: str = "lightgbm"):
    started_at = datetime.now()
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{TRAIN_SERVICE_URL}/api/v1/train/daily",
                json={
                    "tenant_id": tenant_id,
                    "model_type": model_type,
                    "force_retrain": True
                }
            )
            ok = response.status_code == 200
            logger.info(f"Daily training triggered for {tenant_id}", status=response.status_code)
            log_task(tenant_id, "train_daily", "started" if ok else "failed", None, started_at, datetime.now(), "daily")
    except Exception as e:
        logger.error(f"Failed to trigger daily training: {e}")
        log_task(tenant_id, "train_daily", "failed", str(e), started_at, datetime.now(), "daily")


def generate_daily_prediction(tenant_id: str):
    started_at = datetime.now()
    try:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                f"{PREDICT_SERVICE_URL}/api/v1/predict/7d/daily",
                json={
                    "tenant_id": tenant_id,
                    "model_type": "lightgbm"
                }
            )
            ok = response.status_code == 200
            logger.info(f"Daily 7d prediction generated for {tenant_id}", status=response.status_code)
            log_task(tenant_id, "predict_7d_daily", "success" if ok else "failed", None, started_at, datetime.now(), "daily")
    except Exception as e:
        logger.error(f"Failed to generate daily prediction: {e}")
        log_task(tenant_id, "predict_7d_daily", "failed", str(e), started_at, datetime.now(), "daily")


def sync_daily_data(tenant_id: str, days: int = 365) -> bool:
    started_at = datetime.now()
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
                    ok = result.get("status") != "no_data" and result.get("records", 0) > 0
                    log_task(tenant_id, "sync", "success" if ok else "skipped", f"同步{result.get('records', 0)}条", started_at, datetime.now(), "daily")
                    return ok
                except Exception:
                    log_task(tenant_id, "sync", "success", "同步完成", started_at, datetime.now(), "daily")
                    return True
            log_task(tenant_id, "sync", "failed", f"HTTP {response.status_code}", started_at, datetime.now(), "daily")
    except Exception as e:
        logger.error(f"Failed to sync daily data for {tenant_id}: {e}")
        log_task(tenant_id, "sync", "failed", str(e), started_at, datetime.now(), "daily")
    return False


def has_existing_model(tenant_id: str, model_type_suffix: str) -> bool:
    model_type = MODEL_TYPE_MAP.get(model_type_suffix, model_type_suffix)
    return check_model_ready(tenant_id, model_type)


def _process_tenant(tenant_id: str, is_daily: bool = False):
    if is_daily:
        has_data = sync_daily_data(tenant_id, days=365)
    else:
        has_data = sync_data(tenant_id)

    already_trained = has_existing_model(tenant_id, "daily" if is_daily else "hourly")

    if not has_data and not already_trained:
        logger.warning(f"Skipping {tenant_id}: no data synced and no existing model")
        log_task(tenant_id, "sync", "skipped", "无数据且无已有模型", datetime.now(), datetime.now(), "daily" if is_daily else "hourly")
        return

    if is_daily:
        if has_data:
            trigger_daily_training(tenant_id)
            if not wait_for_model(tenant_id, "daily", timeout=300, interval=15):
                logger.warning(f"Daily model not ready for {tenant_id}, skipping prediction")
                log_task(tenant_id, "train_daily", "timeout", "训练超时，跳过预测", datetime.now(), datetime.now(), "daily")
                return
        generate_daily_prediction(tenant_id)
    else:
        if has_data:
            trigger_training(tenant_id)
            if not wait_for_model(tenant_id, "hourly", timeout=300, interval=15):
                logger.warning(f"Hourly model not ready for {tenant_id}, skipping prediction")
                log_task(tenant_id, "train_hourly", "timeout", "训练超时，跳过预测", datetime.now(), datetime.now(), "hourly")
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
