from fastapi import FastAPI, Request, HTTPException, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from typing import Optional, List, Any
import httpx
import os
import structlog

logger = structlog.get_logger()

app = FastAPI(title="Energy Forecast Web UI", version="1.0.0")

templates = Jinja2Templates(directory="templates")

DATA_SERVICE = os.getenv("DATA_SERVICE_URL", "http://data-service:8001")
TRAIN_SERVICE = os.getenv("TRAIN_SERVICE_URL", "http://train-service:8002")
PREDICT_SERVICE = os.getenv("PREDICT_SERVICE_URL", "http://predict-service:8003")
ORACLE_CONNECTOR = os.getenv("ORACLE_CONNECTOR_URL", "http://oracle-connector:8010")


class Tenant(BaseModel):
    id: str
    name: str
    industry: str


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    tenants = []
    models = []
    services = {}
    task_logs = []
    
    async with httpx.AsyncClient() as client:
        try:
            tenants_resp = await client.get(f"{DATA_SERVICE}/api/v1/tenants", timeout=5.0)
            tenants = tenants_resp.json() if tenants_resp.status_code == 200 else []
        except:
            pass

        try:
            models_resp = await client.get(f"{TRAIN_SERVICE}/api/v1/models", params={"limit": 1000}, timeout=5.0)
            if models_resp.status_code == 200:
                mj = models_resp.json()
                models = mj.get("records", []) if isinstance(mj, dict) else mj
            else:
                models = []
        except:
            pass

        try:
            logs_resp = await client.get(f"{DATA_SERVICE}/api/v1/task-logs", params={"limit": 50}, timeout=5.0)
            if logs_resp.status_code == 200:
                lj = logs_resp.json()
                task_logs = lj.get("records", []) if isinstance(lj, dict) else []
        except:
            pass

        # Check each service health
        service_urls = {
            "api-gateway": "http://api-gateway:8000/health",
            "data-service": "http://data-service:8001/health",
            "train-service": "http://train-service:8002/health",
            "predict-service": "http://predict-service:8003/health",
            "scheduler": "http://scheduler:8004/health",
            "oracle-connector": "http://host.docker.internal:8010/health"
        }
        
        for name, url in service_urls.items():
            try:
                resp = await client.get(url, timeout=3.0)
                services[name] = "running" if resp.status_code == 200 else "error"
            except:
                services[name] = "stopped"

    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "tenants": tenants,
        "models": models,
        "services": services,
        "task_logs": task_logs,
        "data_service": DATA_SERVICE,
        "train_service": TRAIN_SERVICE,
        "predict_service": PREDICT_SERVICE
    })


@app.get("/tenants", response_class=HTMLResponse)
async def tenants_page(request: Request):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(f"{DATA_SERVICE}/api/v1/tenants", timeout=10.0)
            tenants = response.json() if response.status_code == 200 else []
        except Exception as e:
            logger.error(f"Failed to get tenants: {e}")
            tenants = []

    return templates.TemplateResponse("tenants.html", {
        "request": request,
        "tenants": tenants
    })


@app.delete("/api/tenants/{tenant_id}")
async def delete_tenant(tenant_id: str):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.delete(
                f"{DATA_SERVICE}/api/v1/tenants/{tenant_id}",
                timeout=30.0
            )
            if response.status_code == 200:
                return response.json()
            else:
                return {"status": "error", "message": "Delete failed"}
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.delete("/api/electricity/{tenant_id}")
async def delete_electricity(tenant_id: str, start_date: str = None, end_date: str = None):
    async with httpx.AsyncClient() as client:
        try:
            params = {}
            if start_date:
                params["start_date"] = start_date
            if end_date:
                params["end_date"] = end_date
            
            response = await client.delete(
                f"{DATA_SERVICE}/api/v1/electricity/{tenant_id}",
                params=params,
                timeout=30.0
            )
            if response.status_code == 200:
                return response.json()
            else:
                return {"status": "error", "message": "Delete failed"}
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.get("/tenants/new", response_class=HTMLResponse)
async def new_tenant_page(request: Request):
    return templates.TemplateResponse("tenant_form.html", {
        "request": request,
        "tenant": None
    })


@app.get("/tenants/{tenant_id}", response_class=HTMLResponse)
async def tenant_detail(
    request: Request, tenant_id: str,
    electricity_offset: int = 0,
    daily_offset: int = 0,
):
    async with httpx.AsyncClient() as client:
        try:
            tenant_resp = await client.get(
                f"{DATA_SERVICE}/api/v1/tenants/{tenant_id}",
                timeout=10.0
            )
            tenant = tenant_resp.json() if tenant_resp.status_code == 200 else None
        except:
            tenant = None

        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant not found")

        page_size = 50
        try:
            electricity_resp = await client.get(
                f"{DATA_SERVICE}/api/v1/electricity/{tenant_id}",
                params={"limit": page_size, "offset": electricity_offset},
                timeout=10.0
            )
            if electricity_resp.status_code == 200:
                ej = electricity_resp.json()
                if isinstance(ej, dict):
                    electricity_data = ej.get("records", [])
                    electricity_total = ej.get("total", 0)
                else:
                    electricity_data = ej
                    electricity_total = len(ej)
            else:
                electricity_data = []
                electricity_total = 0
        except:
            electricity_data = []
            electricity_total = 0

        model = None
        daily_model = None
        try:
            models_resp = await client.get(
                f"{TRAIN_SERVICE}/api/v1/models",
                timeout=10.0
            )
            if models_resp.status_code == 200:
                mj = models_resp.json()
                all_models = mj.get("records", []) if isinstance(mj, dict) else mj
                tenant_models = [m for m in all_models if m.get("tenant_id") == tenant_id]
                hourly_candidates = [m for m in tenant_models if not m.get("model_type", "").endswith("_daily")]
                daily_candidates = [m for m in tenant_models if m.get("model_type", "").endswith("_daily")]
                if hourly_candidates:
                    hourly_candidates.sort(key=lambda m: m.get("trained_at", ""), reverse=True)
                    model = hourly_candidates[0]
                if daily_candidates:
                    daily_candidates.sort(key=lambda m: m.get("trained_at", ""), reverse=True)
                    daily_model = daily_candidates[0]
        except:
            pass

        daily_page_size = 30
        try:
            daily_data_resp = await client.get(
                f"{DATA_SERVICE}/api/v1/daily/{tenant_id}",
                params={"limit": daily_page_size, "offset": daily_offset},
                timeout=10.0
            )
            if daily_data_resp.status_code == 200:
                dj = daily_data_resp.json()
                if isinstance(dj, dict):
                    daily_data = dj.get("records", [])
                    daily_total = dj.get("total", 0)
                else:
                    daily_data = dj
                    daily_total = len(dj)
            else:
                daily_data = []
                daily_total = 0
        except:
            daily_data = []
            daily_total = 0

    return templates.TemplateResponse("tenant_detail.html", {
        "request": request,
        "tenant": tenant,
        "electricity_data": electricity_data,
        "electricity_total": electricity_total,
        "electricity_offset": electricity_offset,
        "electricity_page_size": page_size,
        "daily_data": daily_data,
        "daily_total": daily_total,
        "daily_offset": daily_offset,
        "daily_page_size": daily_page_size,
        "model": model,
        "daily_model": daily_model
    })


@app.get("/models", response_class=HTMLResponse)
async def models_page(request: Request, offset: int = 0):
    page_size = 20
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(
                f"{TRAIN_SERVICE}/api/v1/models",
                params={"limit": page_size, "offset": offset},
                timeout=10.0
            )
            if response.status_code == 200:
                mj = response.json()
                if isinstance(mj, dict):
                    models = mj.get("records", [])
                    total = mj.get("total", 0)
                else:
                    models = mj
                    total = len(mj)
            else:
                models = []
                total = 0
        except:
            models = []
            total = 0

    return templates.TemplateResponse("models.html", {
        "request": request,
        "models": models,
        "total": total,
        "offset": offset,
        "page_size": page_size
    })


@app.get("/api/models")
async def list_models_api(limit: int = 1000, offset: int = 0):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(
                f"{TRAIN_SERVICE}/api/v1/models",
                params={"limit": limit, "offset": offset},
                timeout=10.0
            )
            if response.status_code == 200:
                return response.json()
            return {"total": 0, "offset": 0, "limit": limit, "records": []}
        except:
            return {"total": 0, "offset": 0, "limit": limit, "records": []}


@app.delete("/api/models/{tenant_id}")
async def delete_model(tenant_id: str):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.delete(
                f"{TRAIN_SERVICE}/api/v1/models/{tenant_id}",
                timeout=30.0
            )
            if response.status_code == 200:
                return response.json()
            else:
                return {"status": "error", "message": "Delete failed"}
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.get("/predictions", response_class=HTMLResponse)
async def predictions_page(request: Request):
    async with httpx.AsyncClient() as client:
        try:
            tenants_resp = await client.get(f"{DATA_SERVICE}/api/v1/tenants", timeout=10.0)
            tenants = tenants_resp.json() if tenants_resp.status_code == 200 else []
        except:
            tenants = []

    return templates.TemplateResponse("predictions.html", {
        "request": request,
        "tenants": tenants
    })


@app.get("/predictions/{tenant_id}", response_class=HTMLResponse)
async def prediction_detail(
    request: Request, tenant_id: str,
    start_date_24h: Optional[str] = None,
    end_date_24h: Optional[str] = None,
    start_date_7d: Optional[str] = None,
    end_date_7d: Optional[str] = None,
    start_date_daily: Optional[str] = None,
    end_date_daily: Optional[str] = None,
):
    async with httpx.AsyncClient() as client:

        async def fetch_comparison(horizon, start, end):
            params = {"tenant_id": tenant_id, "limit": 200}
            if horizon:
                params["horizon"] = horizon
            if start:
                params["start_date"] = start
            if end:
                params["end_date"] = end
            try:
                r = await client.get(
                    f"{PREDICT_SERVICE}/api/v1/predict/comparison",
                    params=params, timeout=10.0
                )
                data = r.json() if r.status_code == 200 else {}
                return {
                    "predictions": data.get("predictions", []),
                    "unit": data.get("unit", "kW" if horizon != "7d_daily" else "kWh"),
                    "avg": data.get("avg", 0),
                }
            except:
                return {"predictions": [], "unit": "kW" if horizon != "7d_daily" else "kWh", "avg": 0}

        import asyncio
        h24, h7d, daily = await asyncio.gather(
            fetch_comparison("24h", start_date_24h, end_date_24h),
            fetch_comparison("7d", start_date_7d, end_date_7d),
            fetch_comparison("7d_daily", start_date_daily, end_date_daily),
        )

    return templates.TemplateResponse("prediction_history.html", {
        "request": request,
        "tenant_id": tenant_id,
        "start_date_24h": start_date_24h or "",
        "end_date_24h": end_date_24h or "",
        "start_date_7d": start_date_7d or "",
        "end_date_7d": end_date_7d or "",
        "start_date_daily": start_date_daily or "",
        "end_date_daily": end_date_daily or "",
        "h24_predictions": h24["predictions"],
        "h7d_predictions": h7d["predictions"],
        "daily_predictions": daily["predictions"],
        "h24_unit": h24["unit"],
        "h7d_unit": h7d["unit"],
        "daily_unit": daily["unit"],
        "h24_avg": h24["avg"],
        "h7d_avg": h7d["avg"],
        "daily_avg": daily["avg"],
    })


@app.get("/api/predictions/{tenant_id}/{horizon}")
async def prediction_history_api(tenant_id: str, horizon: str, start_date: Optional[str] = None, end_date: Optional[str] = None):
    params = {"tenant_id": tenant_id, "horizon": horizon, "limit": 200}
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date
    async with httpx.AsyncClient() as client:
        try:
            r = await client.get(f"{PREDICT_SERVICE}/api/v1/predict/history", params=params, timeout=10.0)
            predictions = r.json() if r.status_code == 200 else []
        except:
            predictions = []
    unit = predictions[0].get("unit", "kW") if predictions else ("kWh" if horizon == "7d_daily" else "kW")
    avg = round(sum(p["predicted_load"] for p in predictions) / len(predictions), 1) if predictions else 0
    return {"predictions": predictions, "unit": unit, "avg": avg}


@app.get("/api/comparison/{tenant_id}/{horizon}")
async def prediction_comparison_api(tenant_id: str, horizon: str, start_date: Optional[str] = None, end_date: Optional[str] = None):
    params = {"tenant_id": tenant_id, "horizon": horizon, "limit": 200}
    if start_date:
        params["start_date"] = start_date
    if end_date:
        params["end_date"] = end_date
    async with httpx.AsyncClient() as client:
        try:
            r = await client.get(f"{PREDICT_SERVICE}/api/v1/predict/comparison", params=params, timeout=10.0)
            results = r.json() if r.status_code == 200 else []
        except:
            results = []
    unit = results[0].get("unit", "kW") if results else ("kWh" if horizon == "7d_daily" else "kW")
    avg = round(sum(p["predicted_load"] for p in results) / len(results), 1) if results else 0
    return {"predictions": results, "unit": unit, "avg": avg}


@app.post("/api/tenants")
async def create_tenant_api(tenant: dict):
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{DATA_SERVICE}/api/v1/tenants",
            json=tenant,
            timeout=10.0
        )
        return response.json()


@app.post("/api/tenants/{model_type}/{tenant_id}/train/daily")
async def trigger_daily_training_api(model_type: str, tenant_id: str):
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{TRAIN_SERVICE}/api/v1/train/daily",
            json={"tenant_id": tenant_id, "model_type": model_type},
            timeout=60.0
        )
        return response.json()


@app.post("/api/tenants/{model_type}/{tenant_id}/train")
async def trigger_training(model_type: str, tenant_id: str, 
                       learning_rate: Optional[float] = None,
                       max_depth: Optional[int] = None,
                       num_leaves: Optional[int] = None,
                       n_estimators: Optional[int] = None):
    payload = {"tenant_id": tenant_id, "model_type": model_type}
    if learning_rate:
        payload["learning_rate"] = learning_rate
    if max_depth:
        payload["max_depth"] = max_depth
    if num_leaves:
        payload["num_leaves"] = num_leaves
    if n_estimators:
        payload["n_estimators"] = n_estimators
    
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{TRAIN_SERVICE}/api/v1/train",
            json=payload,
            timeout=60.0
        )
        return response.json()


@app.post("/api/predict")
async def create_prediction(tenant_id: str, target_date: str):
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{PREDICT_SERVICE}/api/v1/predict",
            json={"tenant_id": tenant_id, "target_date": target_date},
            timeout=30.0
        )
        return response.json()


@app.post("/api/proxy/predict")
async def proxy_predict(request: Request):
    body = await request.json()
    tenant_id = body.get("tenant_id")
    model_type = body.get("model_type", "lightgbm")
    horizon = body.get("horizon", "24h")

    endpoint_map = {
        "24h": f"{PREDICT_SERVICE}/api/v1/predict/24h",
        "7d": f"{PREDICT_SERVICE}/api/v1/predict/7d",
        "7d_daily": f"{PREDICT_SERVICE}/api/v1/predict/7d/daily",
    }
    url = endpoint_map.get(horizon)
    if not url:
        return {"status": "error", "message": f"Invalid horizon: {horizon}"}

    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            response = await client.post(
                url,
                json={"tenant_id": tenant_id, "model_type": model_type},
            )
            return response.json()
        except httpx.ConnectError:
            return {"status": "error", "message": "无法连接到预测服务"}
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.post("/api/import/csv")
async def import_csv(tenant_id: str, background_tasks: BackgroundTasks):
    """CSV 导入接口"""
    return {"status": "ok", "message": "使用 /import 页面导入 CSV"}


@app.post("/api/import/oracle")
async def import_from_oracle(request: Request):
    """从 Oracle 同步小时级数据"""
    body = await request.json()
    tenant_id = body.get("tenant_id")
    hours = body.get("hours", 168)
    
    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            response = await client.post(
                f"{ORACLE_CONNECTOR}/sync",
                params={
                    "tenant_id": tenant_id,
                    "hours": hours
                }
            )
            return response.json()
        except httpx.ConnectError:
            return {"status": "error", "message": "无法连接到 Oracle Connector 服务"}
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.post("/api/import/oracle/daily")
async def import_daily_from_oracle(request: Request):
    """从 Oracle 同步每日数据"""
    body = await request.json()
    tenant_id = body.get("tenant_id")
    days = body.get("days", 365)
    
    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            response = await client.post(
                f"{ORACLE_CONNECTOR}/sync-daily",
                params={
                    "tenant_id": tenant_id,
                    "days": days
                }
            )
            return response.json()
        except httpx.ConnectError:
            return {"status": "error", "message": "无法连接到 Oracle Connector 服务"}
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.post("/api/import/daily")
async def import_daily_csv(request: Request):
    """代理上传每日数据到 data-service"""
    try:
        data = await request.json()
    except:
        return {"status": "error", "message": "Invalid JSON"}

    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                f"{DATA_SERVICE}/api/v1/daily/import",
                json=data,
                timeout=60.0
            )
            return response.json()
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.post("/api/import/electricity")
async def import_electricity(request: Request):
    """代理上传用电数据到 data-service"""
    try:
        data = await request.json()
    except:
        return {"status": "error", "message": "Invalid JSON"}
    
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                f"{DATA_SERVICE}/api/v1/electricity",
                json=data,
                timeout=60.0
            )
            return response.json()
        except Exception as e:
            return {"status": "error", "message": str(e)}


@app.get("/import", response_class=HTMLResponse)
async def import_page(request: Request):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(f"{DATA_SERVICE}/api/v1/tenants", timeout=10.0)
            tenants = response.json() if response.status_code == 200 else []
        except:
            tenants = []
    
    return templates.TemplateResponse("import.html", {
        "request": request,
        "tenants": tenants
    })


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8005)