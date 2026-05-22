from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime, timedelta
from sqlalchemy import create_engine, Column, String, DateTime, Float, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import pandas as pd
import numpy as np
import joblib
import os
import sys
import math
from pathlib import Path
from influxdb_client.client.write_api import SYNCHRONOUS
from influxdb_client import InfluxDBClient, Point
import structlog

# 添加 shared 模块到路径
sys.path.append('/app/shared')
sys.path.append('/home/alan/code/energy_forecast_system/shared')
from feature_engineering import create_features, get_feature_cols, get_future_weather, get_future_holiday_via_api, \
    create_daily_prediction_rows, get_daily_feature_cols, get_future_daily_features_api

logger = structlog.get_logger()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://energy_user:energy_pass@localhost:5432/energy_forecast")
MODEL_DIR = os.getenv("MODEL_DIR", "/app/saved_models")
INFLUXDB_URL = os.getenv("INFLUXDB_URL", "http://localhost:8086")
INFLUXDB_TOKEN = os.getenv("INFLUXDB_TOKEN", "my-super-secret-token")
INFLUXDB_ORG = "energy"

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

influx_client = InfluxDBClient(url=INFLUXDB_URL, token=INFLUXDB_TOKEN, org=INFLUXDB_ORG)
influx_write_api = influx_client.write_api(write_options=SYNCHRONOUS)


class PredictionResult(Base):
    __tablename__ = "prediction_results"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, nullable=False)
    target_date = Column(DateTime, nullable=False)
    predicted_load = Column(Float, nullable=False)
    confidence_lower = Column(Float)
    confidence_upper = Column(Float)
    model_type = Column(String)
    horizon = Column(String)
    unit = Column(String)
    created_at = Column(DateTime, default=datetime.now)


class DailyPredictionResult(Base):
    __tablename__ = "daily_prediction_results"
    __table_args__ = (
        UniqueConstraint('tenant_id', 'target_date', name='uq_daily_tenant_target_date'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, nullable=False)
    target_date = Column(DateTime, nullable=False)
    predicted_load = Column(Float, nullable=False)
    confidence_lower = Column(Float)
    confidence_upper = Column(Float)
    model_type = Column(String)
    horizon = Column(String)
    unit = Column(String)
    created_at = Column(DateTime, default=datetime.now)


class TenantModel(Base):
    __tablename__ = "tenant_models"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, nullable=False)
    model_type = Column(String, nullable=False)
    model_path = Column(Text, nullable=False)
    rmse = Column(Float)
    mae = Column(Float)
    mape = Column(Float)
    r2 = Column(Float)
    trained_at = Column(DateTime, default=datetime.now)
    status = Column(String, default="training")


Base.metadata.create_all(bind=engine)

app = FastAPI(title="Predict Service", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class PredictionRequest(BaseModel):
    tenant_id: str
    target_date: str
    model_type: str = "lightgbm"


class PredictionResponse(BaseModel):
    prediction_id: int
    tenant_id: str
    target_date: str
    predicted_load: float
    confidence_lower: float
    confidence_upper: float
    model_type: str
    unit: str = "kW"
    created_at: datetime


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "predict-service"}


def prepare_features(target_date: datetime, history_df: pd.DataFrame) -> pd.DataFrame:
    temp, hum = get_future_weather(target_date, history_df)
    is_holi = get_future_holiday_via_api(target_date)
    new_row = pd.DataFrame([{
        'timestamp': target_date,
        'load_kw': 0,
        'temperature': temp,
        'humidity': hum,
        'is_holiday': is_holi
    }])
    temp_df = pd.concat([history_df, new_row], ignore_index=True)
    temp_df = create_features(temp_df)
    return temp_df.iloc[[-1]][get_feature_cols()]


def predict_with_model(model, X, model_record, model_path):
    try:
        predict_kwargs = {}
        if model_record.model_type == "lightgbm":
            predict_kwargs["predict_disable_shape_check"] = True
        return float(model.predict(X, **predict_kwargs)[0])
    except Exception as e:
        err_msg = str(e)
        if "n_features_in_" in err_msg or "features in data" in err_msg:
            if model_record.model_type != "lightgbm":
                model.set_params(predict_disable_shape_check=True)
            return float(model.predict(X)[0])
        raise


@app.post("/api/v1/predict", response_model=PredictionResponse)
async def create_prediction(request: PredictionRequest, db=Depends(get_db)):
    model_record = db.query(TenantModel).filter(
        TenantModel.tenant_id == request.tenant_id,
        TenantModel.model_type == request.model_type,
        TenantModel.status == "ready"
    ).order_by(TenantModel.trained_at.desc()).first()

    if not model_record:
        raise HTTPException(status_code=404, detail="No trained model found")

    try:
        model = joblib.load(model_record.model_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load model: {str(e)}")

    query = f"SELECT * FROM electricity_data WHERE tenant_id = '{request.tenant_id}' ORDER BY timestamp DESC LIMIT 1000"
    history_df = pd.read_sql(query, engine)
    history_df['timestamp'] = pd.to_datetime(history_df['timestamp'])

    target_date = datetime.fromisoformat(request.target_date)
    X = prepare_features(target_date, history_df)

    predicted_load = predict_with_model(model, X, model_record, model_record.model_path)

    rmse = model_record.rmse or 10.0
    confidence_lower = max(0, predicted_load - 1.96 * rmse)
    confidence_upper = predicted_load + 1.96 * rmse

    stmt = pg_insert(PredictionResult).values(
        tenant_id=request.tenant_id,
        target_date=target_date,
        predicted_load=predicted_load,
        confidence_lower=confidence_lower,
        confidence_upper=confidence_upper,
        model_type=request.model_type,
        horizon='',
        unit='kW'
    ).on_conflict_do_update(
        index_elements=['tenant_id', 'target_date'],
        set_={
            'predicted_load': predicted_load,
            'confidence_lower': confidence_lower,
            'confidence_upper': confidence_upper,
            'model_type': request.model_type,
            'horizon': '',
            'unit': 'kW',
        }
    )
    db.execute(stmt)
    db.commit()

    prediction = db.query(PredictionResult).filter(
        PredictionResult.tenant_id == request.tenant_id,
        PredictionResult.target_date == target_date
    ).first()

    try:
        point = Point("prediction") \
            .tag("tenant_id", request.tenant_id) \
            .tag("model_type", request.model_type) \
            .field("predicted_load", float(predicted_load)) \
            .field("confidence_lower", float(confidence_lower)) \
            .field("confidence_upper", float(confidence_upper))
        influx_write_api.write(bucket="predictions", org=INFLUXDB_ORG, record=point)
    except Exception as e:
        logger.warning(f"Failed to write to InfluxDB: {e}")

    return PredictionResponse(
        prediction_id=prediction.id,
        tenant_id=prediction.tenant_id,
        target_date=prediction.target_date.isoformat(),
        predicted_load=prediction.predicted_load,
        confidence_lower=prediction.confidence_lower,
        confidence_upper=prediction.confidence_upper,
        model_type=prediction.model_type,
        unit=prediction.unit or 'kW',
        created_at=prediction.created_at
    )


@app.get("/api/v1/predict/history")
async def get_prediction_history(
    tenant_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    horizon: Optional[str] = None,
    limit: int = 100,
    db=Depends(get_db)
):
    is_daily = horizon in ('7d', '7d_daily')
    model_cls = DailyPredictionResult if is_daily else PredictionResult

    query = db.query(model_cls).filter(model_cls.tenant_id == tenant_id)

    if horizon:
        query = query.filter(model_cls.horizon == horizon)
    if start_date:
        query = query.filter(model_cls.target_date >= datetime.fromisoformat(start_date))
    if end_date:
        query = query.filter(model_cls.target_date <= datetime.fromisoformat(end_date))

    predictions = query.order_by(model_cls.target_date.desc()).limit(limit).all()

    return [
        {
            "prediction_id": p.id,
            "tenant_id": p.tenant_id,
            "target_date": p.target_date.isoformat(),
            "predicted_load": p.predicted_load,
            "confidence_lower": p.confidence_lower,
            "confidence_upper": p.confidence_upper,
            "model_type": p.model_type,
            "horizon": p.horizon or '',
            "unit": p.unit or 'kW',
            "created_at": p.created_at.isoformat()
        }
        for p in predictions
    ]


@app.get("/api/v1/predict/comparison")
async def get_prediction_comparison(
    tenant_id: str,
    horizon: str = "24h",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 200
):
    date_filter = ""
    if start_date:
        date_filter += f" AND p.target_date >= '{start_date}'"
    if end_date:
        end_date_upper = end_date + " 23:59:59"
        date_filter += f" AND p.target_date <= '{end_date_upper}'"

    if horizon == "24h":
        sql = f"""
            SELECT p.target_date, p.predicted_load,
                   p.confidence_lower, p.confidence_upper,
                   p.model_type, p.horizon, p.unit, p.created_at,
                   e.load_kw AS actual_load
            FROM prediction_results p
            LEFT JOIN electricity_data e
              ON e.tenant_id = p.tenant_id
             AND date_trunc('hour', e.timestamp) = p.target_date
            WHERE p.tenant_id = '{tenant_id}'
              AND p.horizon = '24h'
              {date_filter}
            ORDER BY p.target_date DESC
            LIMIT {limit}
        """
    else:
        sql = f"""
            SELECT p.target_date, p.predicted_load,
                   p.confidence_lower, p.confidence_upper,
                   p.model_type, p.horizon, p.unit, p.created_at,
                   d.load_kwh AS actual_load
            FROM daily_prediction_results p
            LEFT JOIN daily_data d
              ON d.tenant_id = p.tenant_id
             AND d.date = p.target_date::date
            WHERE p.tenant_id = '{tenant_id}'
              AND p.horizon = '{horizon}'
              {date_filter}
            ORDER BY p.target_date DESC
            LIMIT {limit}
        """

    df = pd.read_sql(sql, engine)
    if df.empty:
        return []

    results = []
    for _, row in df.iterrows():
        actual = row.get("actual_load")
        pred = row["predicted_load"]
        error_pct = None
        if actual is not None and actual > 0:
            error_pct = round((pred - actual) / actual * 100, 2)

        def safe(v):
            if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
                return None
            return round(v, 2)

        results.append({
            "target_date": row["target_date"].isoformat(),
            "predicted_load": safe(pred),
            "confidence_lower": safe(row["confidence_lower"]),
            "confidence_upper": safe(row["confidence_upper"]),
            "model_type": row["model_type"],
            "horizon": row["horizon"] or "",
            "unit": row["unit"] or ("kW" if horizon == "24h" else "kWh"),
            "created_at": row["created_at"].isoformat(),
            "actual_load": safe(actual),
            "error_pct": error_pct
        })

    return results


class Predict24hRequest(BaseModel):
    tenant_id: str
    model_type: str = "lightgbm"


@app.post("/api/v1/predict/24h")
async def predict_24h(request: Predict24hRequest, db=Depends(get_db)):
    model_record = db.query(TenantModel).filter(
        TenantModel.tenant_id == request.tenant_id,
        TenantModel.model_type == request.model_type,
        TenantModel.status == "ready"
    ).order_by(TenantModel.trained_at.desc()).first()

    if not model_record:
        raise HTTPException(status_code=404, detail="No trained model found")

    try:
        model = joblib.load(model_record.model_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load model: {str(e)}")

    # 获取历史数据
    query = f"SELECT * FROM electricity_data WHERE tenant_id = '{request.tenant_id}' ORDER BY timestamp DESC LIMIT 1000"
    history_df = pd.read_sql(query, engine)
    history_df['timestamp'] = pd.to_datetime(history_df['timestamp'])
    history_df = history_df.sort_values('timestamp')

    # 递归预测
    dynamic_history = history_df.copy()
    predictions = []
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    for i in range(24):
        target_date = start + timedelta(hours=i)

        # 获取天气和节假日
        temp, hum = get_future_weather(target_date, dynamic_history)
        is_holi = get_future_holiday_via_api(target_date)

        # 创建包含目标时间点的 DataFrame
        new_row = pd.DataFrame([{
            'timestamp': target_date,
            'load_kw': 0,  # 占位
            'temperature': temp,
            'humidity': hum,
            'is_holiday': is_holi
        }])

        temp_df = pd.concat([dynamic_history, new_row], ignore_index=True)
        temp_df = create_features(temp_df)

        # 获取最后一行（目标时间点）的特征
        X = temp_df.iloc[[-1]][get_feature_cols()]
        pred_value = float(model.predict(X)[0])
        predictions.append(pred_value)

        # 将预测结果加入历史序列，用于下一步预测
        new_row_actual = pd.DataFrame([{
            'timestamp': target_date,
            'load_kw': pred_value,
            'temperature': temp,
            'humidity': hum,
            'is_holiday': is_holi
        }])
        dynamic_history = pd.concat([dynamic_history, new_row_actual], ignore_index=True)

    # 保存预测结果到数据库
    rmse = model_record.rmse or 10.0
    prediction_results = []

    for i, pred_value in enumerate(predictions):
        target_date = start + timedelta(hours=i)
        confidence_lower = max(0, pred_value - 1.96 * rmse)
        confidence_upper = pred_value + 1.96 * rmse

        stmt = pg_insert(PredictionResult).values(
            tenant_id=request.tenant_id,
            target_date=target_date,
            predicted_load=pred_value,
            confidence_lower=confidence_lower,
            confidence_upper=confidence_upper,
            model_type=request.model_type,
            horizon='24h',
            unit='kW'
        ).on_conflict_do_update(
            index_elements=['tenant_id', 'target_date'],
            set_={
                'predicted_load': pred_value,
                'confidence_lower': confidence_lower,
                'confidence_upper': confidence_upper,
                'model_type': request.model_type,
                'horizon': '24h',
                'unit': 'kW',
            }
        )
        db.execute(stmt)
        prediction_results.append({
            "target_date": target_date.isoformat(),
            "predicted_load": round(pred_value, 2),
            "confidence_lower": round(confidence_lower, 2),
            "confidence_upper": round(confidence_upper, 2),
            "unit": "kW"
        })

    db.commit()

    return {
        "tenant_id": request.tenant_id,
        "horizon": "24h",
        "predictions": prediction_results,
        "unit": "kW"
    }


class Predict7dRequest(BaseModel):
    tenant_id: str
    model_type: str = "lightgbm"


@app.post("/api/v1/predict/7d")
async def predict_7d(request: Predict7dRequest, db=Depends(get_db)):
    model_record = db.query(TenantModel).filter(
        TenantModel.tenant_id == request.tenant_id,
        TenantModel.model_type == request.model_type,
        TenantModel.status == "ready"
    ).order_by(TenantModel.trained_at.desc()).first()

    if not model_record:
        raise HTTPException(status_code=404, detail="No trained model found")

    try:
        model = joblib.load(model_record.model_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load model: {str(e)}")

    # 获取历史数据
    query = f"SELECT * FROM electricity_data WHERE tenant_id = '{request.tenant_id}' ORDER BY timestamp DESC LIMIT 3000"
    history_df = pd.read_sql(query, engine)
    history_df['timestamp'] = pd.to_datetime(history_df['timestamp'])
    history_df = history_df.sort_values('timestamp')

    # 递归预测 168 小时（7天）
    dynamic_history = history_df.copy()
    hourly_predictions = []
    now = datetime.now().replace(minute=0, second=0, microsecond=0)

    for hour_offset in range(168):
        target_date = now + timedelta(hours=hour_offset + 1)

        # 获取天气和节假日
        temp, hum = get_future_weather(target_date, dynamic_history)
        is_holi = get_future_holiday_via_api(target_date)

        # 创建包含目标时间点的 DataFrame
        new_row = pd.DataFrame([{
            'timestamp': target_date,
            'load_kw': 0,  # 占位
            'temperature': temp,
            'humidity': hum,
            'is_holiday': is_holi
        }])

        temp_df = pd.concat([dynamic_history, new_row], ignore_index=True)
        temp_df = create_features(temp_df)

        # 获取最后一行（目标时间点）的特征
        X = temp_df.iloc[[-1]][get_feature_cols()]
        pred_value = float(model.predict(X)[0])
        hourly_predictions.append(pred_value)

        # 将预测结果加入历史序列
        new_row_actual = pd.DataFrame([{
            'timestamp': target_date,
            'load_kw': pred_value,
            'temperature': temp,
            'humidity': hum,
            'is_holiday': is_holi
        }])
        dynamic_history = pd.concat([dynamic_history, new_row_actual], ignore_index=True)

    # 按天汇总
    daily_totals = []
    for day in range(7):
        daily_sum = sum(hourly_predictions[day*24:(day+1)*24])
        daily_totals.append(daily_sum)

    rmse = model_record.rmse or 10.0

    predictions = []
    for day in range(7):
        target_date = (now + timedelta(days=day)).replace(hour=0, minute=0, second=0, microsecond=0)
        daily_load = daily_totals[day]
        lower_bound = max(daily_load * 0.5, daily_load - 1.96 * rmse * 24)

        stmt = pg_insert(DailyPredictionResult).values(
            tenant_id=request.tenant_id,
            target_date=target_date,
            predicted_load=daily_load,
            confidence_lower=lower_bound,
            confidence_upper=daily_load + 1.96 * rmse * 24,
            model_type=request.model_type,
            horizon='7d',
            unit='kWh'
        ).on_conflict_do_update(
            index_elements=['tenant_id', 'target_date'],
            set_={
                'predicted_load': daily_load,
                'confidence_lower': lower_bound,
                'confidence_upper': daily_load + 1.96 * rmse * 24,
                'model_type': request.model_type,
                'horizon': '7d',
                'unit': 'kWh',
            }
        )
        db.execute(stmt)

        predictions.append({
            "target_date": target_date.isoformat(),
            "predicted_load": round(daily_load, 2),
            "confidence_lower": round(lower_bound, 2),
            "confidence_upper": round(daily_load + 1.96 * rmse * 24, 2),
            "unit": "kWh"
        })

    db.commit()

    return {
        "tenant_id": request.tenant_id,
        "horizon": "7d",
        "type": "daily_total",
        "unit": "kWh (每日总量)",
        "predictions": predictions
    }


@app.post("/api/v1/predict/7d/daily")
async def predict_7d_daily(request: Predict7dRequest, db=Depends(get_db)):
    model_type = f"{request.model_type}_daily"
    model_record = db.query(TenantModel).filter(
        TenantModel.tenant_id == request.tenant_id,
        TenantModel.model_type == model_type,
        TenantModel.status == "ready"
    ).order_by(TenantModel.trained_at.desc()).first()

    if not model_record:
        raise HTTPException(status_code=404, detail="No trained daily model found")

    try:
        model = joblib.load(model_record.model_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load model: {str(e)}")

    query = f"SELECT * FROM daily_data WHERE tenant_id = '{request.tenant_id}' ORDER BY date DESC LIMIT 400"
    df = pd.read_sql(query, engine)
    if 'date' in df.columns:
        df['date'] = pd.to_datetime(df['date'])
    df = df.sort_values('date').reset_index(drop=True)

    if len(df) < 14:
        raise HTTPException(status_code=400, detail="Insufficient daily data")

    # Fetch future features from Oracle DAY_PREDICTED_FEATURE_DATA
    future_features = get_future_daily_features_api()

    rmse = model_record.rmse or 10.0
    feature_cols = get_daily_feature_cols()
    now = datetime.now()
    results = []

    dynamic_df = df.copy()
    for ahead in range(0, 7):
        X = create_daily_prediction_rows(dynamic_df, ahead_days=1, future_features=future_features)
        pred_value = float(model.predict(X[feature_cols])[0])

        target_date = (now + timedelta(days=ahead)).replace(hour=0, minute=0, second=0, microsecond=0)
        confidence_lower = max(0, pred_value - 1.96 * rmse)
        confidence_upper = pred_value + 1.96 * rmse

        stmt = pg_insert(DailyPredictionResult).values(
            tenant_id=request.tenant_id,
            target_date=target_date,
            predicted_load=pred_value,
            confidence_lower=confidence_lower,
            confidence_upper=confidence_upper,
            model_type=model_type,
            horizon='7d_daily',
            unit='kWh'
        ).on_conflict_do_update(
            index_elements=['tenant_id', 'target_date'],
            set_={
                'predicted_load': pred_value,
                'confidence_lower': confidence_lower,
                'confidence_upper': confidence_upper,
                'model_type': model_type,
                'horizon': '7d_daily',
                'unit': 'kWh',
            }
        )
        db.execute(stmt)

        results.append({
            "target_date": target_date.isoformat()[:10],
            "predicted_load": round(pred_value, 2),
            "confidence_lower": round(confidence_lower, 2),
            "confidence_upper": round(confidence_upper, 2),
            "unit": "kWh"
        })

        new_row = pd.DataFrame([{
            'date': target_date,
            'load_kwh': pred_value,
            'avg_temperature': X.iloc[0]['avg_temperature'],
            'avg_humidity': X.iloc[0]['avg_humidity'],
            'qiwen_h': X.iloc[0]['qiwen_h'],
            'qiwen_l': X.iloc[0]['qiwen_l'],
            'xiangdushidu': X.iloc[0]['xiangdushidu'],
            'is_holiday': X.iloc[0]['is_holiday'],
            'is_overday': X.iloc[0]['is_overday'],
        }])
        dynamic_df = pd.concat([dynamic_df, new_row], ignore_index=True)

    db.commit()

    return {
        "tenant_id": request.tenant_id,
        "horizon": "7d",
        "type": "daily",
        "unit": "kWh (每日总量)",
        "predictions": results
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8003)
