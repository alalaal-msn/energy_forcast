from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime
import httpx
import os

app = FastAPI(title="Energy Forecast API Gateway", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class PredictionRequest(BaseModel):
    tenant_id: str
    target_date: str
    model_type: Optional[str] = "lightgbm"


class PredictionResponse(BaseModel):
    prediction_id: str
    tenant_id: str
    target_date: str
    predicted_load: float
    confidence_lower: float
    confidence_upper: float
    model_type: str
    created_at: datetime


class Tenant(BaseModel):
    id: str
    name: str
    industry: str
    created_at: datetime


@app.get("/health")
async def health_check():
    return {"status": "healthy", "timestamp": datetime.now()}


@app.get("/api/v1/tenants/{tenant_id}", response_model=Tenant)
async def get_tenant(tenant_id: str):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(
                f"http://data-service:8001/api/v1/tenants/{tenant_id}",
                timeout=5.0
            )
            if response.status_code == 404:
                raise HTTPException(status_code=404, detail="Tenant not found")
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Data service unavailable")


@app.get("/api/v1/tenants", response_model=List[Tenant])
async def list_tenants():
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(
                "http://data-service:8001/api/v1/tenants",
                timeout=5.0
            )
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Data service unavailable")


@app.post("/api/v1/daily/import")
async def import_daily_data(data: List[dict]):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                "http://data-service:8001/api/v1/daily/import",
                json=data,
                timeout=10.0
            )
            if response.status_code != 200:
                raise HTTPException(status_code=response.status_code, detail=response.text)
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Data service unavailable")


@app.get("/api/v1/daily/{tenant_id}")
async def get_daily_data(
    tenant_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 1000
):
    async with httpx.AsyncClient() as client:
        try:
            params = {"limit": limit}
            if start_date:
                params["start_date"] = start_date
            if end_date:
                params["end_date"] = end_date
            response = await client.get(
                f"http://data-service:8001/api/v1/daily/{tenant_id}",
                params=params,
                timeout=10.0
            )
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Data service unavailable")


@app.post("/api/v1/predict", response_model=PredictionResponse)
async def create_prediction(request: PredictionRequest):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                "http://predict-service:8003/api/v1/predict",
                json=request.dict(),
                timeout=30.0
            )
            if response.status_code != 200:
                raise HTTPException(status_code=response.status_code, detail=response.text)
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Predict service unavailable")


@app.get("/api/v1/predict/{tenant_id}/history")
async def get_prediction_history(tenant_id: str, start_date: Optional[str] = None, end_date: Optional[str] = None):
    async with httpx.AsyncClient() as client:
        try:
            params = {"tenant_id": tenant_id}
            if start_date:
                params["start_date"] = start_date
            if end_date:
                params["end_date"] = end_date
            response = await client.get(
                "http://predict-service:8003/api/v1/predict/history",
                params=params,
                timeout=10.0
            )
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Predict service unavailable")


@app.get("/api/v1/models/{tenant_id}/status")
async def get_model_status(tenant_id: str):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.get(
                f"http://train-service:8002/api/v1/models/{tenant_id}/status",
                timeout=5.0
            )
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Train service unavailable")


@app.post("/api/v1/train/daily")
async def trigger_daily_training(data: dict):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                "http://train-service:8002/api/v1/train/daily",
                json=data,
                timeout=5.0
            )
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Train service unavailable")


@app.post("/api/v1/predict/7d/daily")
async def predict_7d_daily(data: dict):
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                "http://predict-service:8003/api/v1/predict/7d/daily",
                json=data,
                timeout=30.0
            )
            if response.status_code != 200:
                raise HTTPException(status_code=response.status_code, detail=response.text)
            return response.json()
        except httpx.ConnectError:
            raise HTTPException(status_code=503, detail="Predict service unavailable")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
