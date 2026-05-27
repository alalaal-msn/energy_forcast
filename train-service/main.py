from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime
from sqlalchemy import create_engine, Column, String, DateTime, Float, Integer, Text
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import pandas as pd
import numpy as np
import lightgbm as lgb
import xgboost as xgb
import joblib
import os
from pathlib import Path
import sys
import structlog

# 添加 shared 模块到路径
sys.path.append('/app/shared')
sys.path.append('/home/alan/code/energy_forecast_system/shared')
from feature_engineering import create_features, get_feature_cols, build_daily_nextday_features, get_daily_feature_cols

logger = structlog.get_logger()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://energy_user:energy_pass@localhost:5432/energy_forecast")
MODEL_DIR = os.getenv("MODEL_DIR", "/app/saved_models")

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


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

app = FastAPI(title="Train Service", version="1.0.0")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def train_lightgbm(X_train, y_train, X_val, y_val, params=None,
                   num_boost_round=500, early_stopping_rounds=50, verbose=100):
    if params is None:
        params = {
            'objective': 'regression',
            'metric': 'rmse',
            'boosting_type': 'gbdt',
            'num_leaves': 31,
            'learning_rate': 0.05,
            'feature_fraction': 0.9,
            'bagging_fraction': 0.8,
            'bagging_freq': 5,
            'verbose': -1
        }
    else:
        params = {**{
            'objective': 'regression',
            'metric': 'rmse',
            'boosting_type': 'gbdt',
            'verbose': -1
        }, **params}

    train_data = lgb.Dataset(X_train, label=y_train)
    val_data = lgb.Dataset(X_val, label=y_val, reference=train_data)

    model = lgb.train(
        params,
        train_data,
        num_boost_round=num_boost_round,
        valid_sets=[val_data],
        callbacks=[lgb.early_stopping(early_stopping_rounds), lgb.log_evaluation(verbose)]
    )

    return model


def train_xgboost(X_train, y_train, X_val, y_val, params=None):
    if params is None:
        params = {
            'objective': 'reg:squarederror',
            'max_depth': 6,
            'learning_rate': 0.05,
            'n_estimators': 500,
            'subsample': 0.8,
            'colsample_bytree': 0.9,
        }
    else:
        params = {**{
            'objective': 'reg:squarederror',
        }, **params}

    early_stop = params.pop('early_stopping_rounds', 50)
    n_est = params.pop('n_estimators', 500)

    model = xgb.XGBRegressor(n_estimators=n_est, early_stopping_rounds=early_stop, **params)
    model.fit(
        X_train, y_train,
        eval_set=[(X_val, y_val)],
        verbose=50
    )

    return model


class TrainRequest(BaseModel):
    tenant_id: str
    model_type: str = "lightgbm"
    force_retrain: bool = False
    learning_rate: Optional[float] = None
    max_depth: Optional[int] = None
    num_leaves: Optional[int] = None
    n_estimators: Optional[int] = None


class TrainStatus(BaseModel):
    tenant_id: str
    model_type: str
    status: str
    rmse: Optional[float] = None
    mae: Optional[float] = None
    mape: Optional[float] = None
    r2: Optional[float] = None
    trained_at: Optional[datetime] = None


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "train-service"}


@app.post("/api/v1/train")
async def start_training(request: TrainRequest, background_tasks: BackgroundTasks):
    def train_model(tenant_id: str, model_type: str, params: dict = None):
        db = SessionLocal()
        try:
            model_record = TenantModel(
                tenant_id=tenant_id,
                model_type=model_type,
                model_path="",
                status="training"
            )
            db.add(model_record)
            db.commit()

            query = "SELECT * FROM electricity_data WHERE tenant_id = %s ORDER BY timestamp DESC LIMIT 26304"
            df = pd.read_sql(query, engine, params=(tenant_id,))

            if len(df) < 336:  # 至少2周（确保 lag_336 有足够数据）
                logger.warning(f"Insufficient data for tenant {tenant_id}")
                model_record.status = "failed"
                db.commit()
                return

            df = create_features(df)

            train_size = int(len(df) * 0.8)
            train_df = df[:train_size]
            val_df = df[train_size:]

            X_train = train_df[get_feature_cols()]
            y_train = train_df['load_kw']
            X_val = val_df[get_feature_cols()]
            y_val = val_df['load_kw']

            custom_params = {}
            if request.learning_rate:
                custom_params['learning_rate'] = request.learning_rate
            if request.max_depth:
                custom_params['max_depth'] = request.max_depth
            if request.num_leaves:
                custom_params['num_leaves'] = request.num_leaves
            if request.n_estimators:
                custom_params['n_estimators'] = request.n_estimators

            if model_type == "lightgbm":
                model = train_lightgbm(X_train, y_train, X_val, y_val, custom_params)
                model_path = f"{MODEL_DIR}/{tenant_id}_lightgbm.pkl"
                joblib.dump(model, model_path)
            elif model_type == "xgboost":
                model = train_xgboost(X_train, y_train, X_val, y_val, custom_params)
                model_path = f"{MODEL_DIR}/{tenant_id}_xgboost.pkl"
                joblib.dump(model, model_path)
            else:
                model_record.status = "failed"
                db.commit()
                return

            y_pred = model.predict(X_val)
            
            rmse = float(np.sqrt(((y_pred - y_val) ** 2).mean()))
            mae = float(np.abs(y_pred - y_val).mean())
            mask = y_val != 0
            mape = float(np.abs((y_val[mask] - y_pred[mask]) / y_val[mask]).mean() * 100) if mask.any() else 0
            ss_res = np.sum((y_val - y_pred) ** 2)
            ss_tot = np.sum((y_val - y_val.mean()) ** 2)
            r2 = float(1 - (ss_res / ss_tot)) if ss_tot != 0 else 0

            model_record.model_path = model_path
            model_record.rmse = rmse
            model_record.mae = mae
            model_record.mape = mape
            model_record.r2 = r2
            model_record.status = "ready"
            model_record.trained_at = datetime.now()
            db.commit()

            logger.info(f"Model trained for tenant {tenant_id}: RMSE={rmse:.2f}, MAE={mae:.2f}, MAPE={mape:.2f}%, R²={r2:.4f}")

        except Exception as e:
            logger.error(f"Training failed: {e}")
            model_record.status = "failed"
            db.commit()
        finally:
            db.close()

    background_tasks.add_task(train_model, request.tenant_id, request.model_type)
    return {"status": "started", "tenant_id": request.tenant_id, "model_type": request.model_type}


class DailyTrainRequest(BaseModel):
    tenant_id: str
    model_type: str = "lightgbm"
    force_retrain: bool = False


@app.post("/api/v1/train/daily")
async def start_daily_training(request: DailyTrainRequest, background_tasks: BackgroundTasks):
    background_tasks.add_task(train_daily_model, request.tenant_id, request.model_type)
    return {"status": "started", "tenant_id": request.tenant_id, "model_type": f"{request.model_type}_daily"}


def train_daily_model(tenant_id: str, model_type: str):
    db = SessionLocal()
    try:
        model_record = TenantModel(
            tenant_id=tenant_id,
            model_type=f"{model_type}_daily",
            model_path="",
            status="training"
        )
        db.add(model_record)
        db.commit()

        query = "SELECT * FROM daily_data WHERE tenant_id = %s ORDER BY date DESC LIMIT 1095"
        df = pd.read_sql(query, engine, params=(tenant_id,))
        if 'date' in df.columns:
            df['date'] = pd.to_datetime(df['date'])
        df = df.sort_values('date').reset_index(drop=True)

        if len(df) < 14:
            logger.warning(f"Insufficient daily data for tenant {tenant_id}")
            model_record.status = "failed"
            db.commit()
            return

        exp_df = build_daily_nextday_features(df)
        if len(exp_df) < 14:
            model_record.status = "failed"
            db.commit()
            return

        feature_cols = get_daily_feature_cols()
        X = exp_df[feature_cols]
        y = exp_df['target_kwh']

        train_size = int(len(exp_df) * 0.8)
        X_train, X_val = X[:train_size], X[train_size:]
        y_train, y_val = y[:train_size], y[train_size:]

        params = {
            'learning_rate': 0.05,
            'num_leaves': 31,
        }

        if model_type == "lightgbm":
            model = train_lightgbm(X_train, y_train, X_val, y_val, params)
            model_path = f"{MODEL_DIR}/{tenant_id}_lightgbm_daily.pkl"
            joblib.dump(model, model_path)
        elif model_type == "xgboost":
            model = train_xgboost(X_train, y_train, X_val, y_val, params)
            model_path = f"{MODEL_DIR}/{tenant_id}_xgboost_daily.pkl"
            joblib.dump(model, model_path)
        else:
            model_record.status = "failed"
            db.commit()
            return

        y_pred = model.predict(X_val)
        rmse = float(np.sqrt(((y_pred - y_val) ** 2).mean()))
        mae = float(np.abs(y_pred - y_val).mean())
        mask = y_val != 0
        mape = float(np.abs((y_val[mask] - y_pred[mask]) / y_val[mask]).mean() * 100) if mask.any() else 0
        ss_res = np.sum((y_val - y_pred) ** 2)
        ss_tot = np.sum((y_val - y_val.mean()) ** 2)
        r2 = float(1 - (ss_res / ss_tot)) if ss_tot != 0 else 0

        model_record.model_path = model_path
        model_record.rmse = rmse
        model_record.mae = mae
        model_record.mape = mape
        model_record.r2 = r2
        model_record.status = "ready"
        model_record.trained_at = datetime.now()
        db.commit()

        logger.info(f"Daily model trained for {tenant_id}: RMSE={rmse:.2f}, MAE={mae:.2f}, MAPE={mape:.2f}%, R²={r2:.4f}")

    except Exception as e:
        logger.error(f"Daily training failed: {e}")
        if model_record:
            model_record.status = "failed"
            db.commit()
    finally:
        db.close()


@app.get("/api/v1/models/{tenant_id}/status", response_model=TrainStatus)
async def get_model_status(tenant_id: str, db=Depends(get_db)):
    model = db.query(TenantModel).filter(
        TenantModel.tenant_id == tenant_id,
        TenantModel.status == "ready"
    ).order_by(TenantModel.trained_at.desc()).first()

    if not model:
        raise HTTPException(status_code=404, detail="No trained model found")

    return model


@app.get("/api/v1/models")
async def list_models(limit: int = 50, offset: int = 0, db=Depends(get_db)):
    query = db.query(TenantModel)
    total = query.count()
    models = query.order_by(TenantModel.trained_at.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "records": [
            {
                "tenant_id": m.tenant_id,
                "model_type": m.model_type,
                "status": m.status,
                "rmse": m.rmse,
                "mae": m.mae,
                "mape": m.mape,
                "r2": m.r2,
                "trained_at": m.trained_at.isoformat()
            }
            for m in models
        ]
    }


@app.delete("/api/v1/models/{tenant_id}")
async def delete_model(tenant_id: str, db=Depends(get_db)):
    models = db.query(TenantModel).filter(TenantModel.tenant_id == tenant_id).all()
    for model in models:
        if model.model_path and os.path.exists(model.model_path):
            os.remove(model.model_path)
        db.delete(model)
    db.commit()
    return {"status": "deleted", "tenant_id": tenant_id}


if __name__ == "__main__":
    import uvicorn
    Path(MODEL_DIR).mkdir(parents=True, exist_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=8002)
