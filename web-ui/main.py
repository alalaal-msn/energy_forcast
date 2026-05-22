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
    
    async with httpx.AsyncClient() as client:
        try:
            tenants_resp = await client.get(f"{DATA_SERVICE}/api/v1/tenants", timeout=5.0)
            tenants = tenants_resp.json() if tenants_resp.status_code == 200 else []
        except:
            pass

        try:
            models_resp = await client.get(f"{TRAIN_SERVICE}/api/v1/models", timeout=5.0)
            models = models_resp.json() if models_resp.status_code == 200 else []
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
async def tenant_detail(request: Request, tenant_id: str):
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

        try:
            electricity_resp = await client.get(
                f"{DATA_SERVICE}/api/v1/electricity/{tenant_id}",
                params={"limit": 1000},
                timeout=10.0
            )
            electricity_data = electricity_resp.json() if electricity_resp.status_code == 200 else []
        except:
            electricity_data = []

        model = None
        daily_model = None
        try:
            models_resp = await client.get(
                f"{TRAIN_SERVICE}/api/v1/models",
                timeout=10.0
            )
            if models_resp.status_code == 200:
                all_models = models_resp.json()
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

        try:
            daily_data_resp = await client.get(
                f"{DATA_SERVICE}/api/v1/daily/{tenant_id}",
                params={"limit": 100},
                timeout=10.0
            )
            daily_data = daily_data_resp.json() if daily_data_resp.status_code == 200 else []
        except:
            daily_data = []

    return templates.TemplateResponse("tenant_detail.html", {
        "request": request,
        "tenant": tenant,
        "electricity_data": electricity_data,
        "daily_data": daily_data,
        "model": model,
        "daily_model": daily_model
    })


@app.get("/models", response_class=HTMLResponse)
async def models_page(request: Request):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(f"{TRAIN_SERVICE}/api/v1/models", timeout=10.0)
            models = response.json() if response.status_code == 200 else []
        except:
            models = []

    return templates.TemplateResponse("models.html", {
        "request": request,
        "models": models
    })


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

        async def fetch(horizon, start, end):
            params = {"tenant_id": tenant_id, "limit": 200}
            if horizon:
                params["horizon"] = horizon
            if start:
                params["start_date"] = start
            if end:
                params["end_date"] = end
            try:
                r = await client.get(
                    f"{PREDICT_SERVICE}/api/v1/predict/history",
                    params=params, timeout=10.0
                )
                return r.json() if r.status_code == 200 else []
            except:
                return []

        h24_task = fetch("24h", start_date_24h, end_date_24h)
        h7d_task = fetch("7d", start_date_7d, end_date_7d)
        daily_task = fetch("7d_daily", start_date_daily, end_date_daily)

        import asyncio
        h24, h7d, daily = await asyncio.gather(h24_task, h7d_task, daily_task)

    h24_unit = h24[0].get("unit", "kW") if h24 else "kW"
    h7d_unit = h7d[0].get("unit", "kW") if h7d else "kW"
    daily_unit = daily[0].get("unit", "kWh") if daily else "kWh"

    return templates.TemplateResponse("prediction_history.html", {
        "request": request,
        "tenant_id": tenant_id,
        "start_date_24h": start_date_24h or "",
        "end_date_24h": end_date_24h or "",
        "start_date_7d": start_date_7d or "",
        "end_date_7d": end_date_7d or "",
        "start_date_daily": start_date_daily or "",
        "end_date_daily": end_date_daily or "",
        "h24_predictions": h24,
        "h7d_predictions": h7d,
        "daily_predictions": daily,
        "h24_unit": h24_unit,
        "h7d_unit": h7d_unit,
        "daily_unit": daily_unit,
        "h24_avg": round(sum(p["predicted_load"] for p in h24) / len(h24), 1) if h24 else 0,
        "h7d_avg": round(sum(p["predicted_load"] for p in h7d) / len(h7d), 1) if h7d else 0,
        "daily_avg": round(sum(p["predicted_load"] for p in daily) / len(daily), 1) if daily else 0,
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