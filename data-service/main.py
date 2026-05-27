from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime
from sqlalchemy import create_engine, Column, String, DateTime, Date, Float, Integer, ForeignKey, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import os

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://energy_user:energy_pass@localhost:5432/energy_forecast")
INFLUXDB_URL = os.getenv("INFLUXDB_URL", "http://localhost:8086")
INFLUXDB_TOKEN = os.getenv("INFLUXDB_TOKEN", "my-super-secret-token")
INFLUXDB_ORG = "energy"

engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Tenant(Base):
    __tablename__ = "tenants"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    industry = Column(String)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class ElectricityData(Base):
    __tablename__ = "electricity_data"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    timestamp = Column(DateTime, nullable=False)
    load_kw = Column(Float, nullable=False)
    temperature = Column(Float)
    humidity = Column(Float)
    is_holiday = Column(Integer, default=0)
    hour_of_day = Column(Integer)
    day_of_week = Column(Integer)
    created_at = Column(DateTime, default=datetime.now)


class PredictionResult(Base):
    __tablename__ = "prediction_results"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, nullable=False)
    target_date = Column(DateTime, nullable=False)
    predicted_load = Column(Float, nullable=False)
    confidence_lower = Column(Float)
    confidence_upper = Column(Float)
    model_type = Column(String)
    created_at = Column(DateTime, default=datetime.now)


class DailyPredictionResult(Base):
    __tablename__ = "daily_prediction_results"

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


class DailyData(Base):
    __tablename__ = "daily_data"
    __table_args__ = (
        UniqueConstraint('tenant_id', 'date', name='uq_daily_tenant_date'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False)
    date = Column(Date, nullable=False)
    load_kwh = Column(Float, nullable=False)
    avg_temperature = Column(Float)
    avg_humidity = Column(Float)
    is_holiday = Column(Integer, default=0)
    is_overday = Column(Integer, default=0)
    qiwen_h = Column(Float)
    qiwen_l = Column(Float)
    xiangdushidu = Column(Float)
    fengxiang = Column(String(50))
    weather = Column(String(50))
    created_at = Column(DateTime, default=datetime.now)


class TaskLog(Base):
    __tablename__ = "task_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, nullable=False)
    task_type = Column(String(50), nullable=False)
    status = Column(String(20), nullable=False)
    message = Column(Text)
    started_at = Column(DateTime)
    completed_at = Column(DateTime)
    job_type = Column(String(20))
    created_at = Column(DateTime, default=datetime.now)


Base.metadata.create_all(bind=engine)

app = FastAPI(title="Data Service", version="1.0.0")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class TenantCreate(BaseModel):
    id: str
    name: str
    industry: str


class ElectricityDataCreate(BaseModel):
    tenant_id: str
    timestamp: str
    load_kw: float
    temperature: Optional[float] = None
    humidity: Optional[float] = None
    is_holiday: bool = False


class DailyDataCreate(BaseModel):
    tenant_id: str
    date: str
    load_kwh: float
    avg_temperature: Optional[float] = None
    avg_humidity: Optional[float] = None
    is_holiday: bool = False
    is_overday: bool = False
    qiwen_h: Optional[float] = None
    qiwen_l: Optional[float] = None
    xiangdushidu: Optional[float] = None
    fengxiang: Optional[str] = None
    weather: Optional[str] = None


class TaskLogCreate(BaseModel):
    tenant_id: str
    task_type: str
    status: str
    message: Optional[str] = None
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    job_type: Optional[str] = None


class TaskLogItem(BaseModel):
    id: int
    tenant_id: str
    task_type: str
    status: str
    message: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    job_type: Optional[str] = None
    created_at: Optional[str] = None


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "data-service"}


@app.post("/api/v1/task-logs")
async def create_task_log(log: TaskLogCreate, db=Depends(get_db)):
    db_log = TaskLog(**log.dict())
    db.add(db_log)
    db.commit()
    db.refresh(db_log)
    return {"status": "ok", "id": db_log.id}


@app.get("/api/v1/task-logs")
async def list_task_logs(limit: int = 50, offset: int = 0, task_type: str = None, job_type: str = None, db=Depends(get_db)):
    query = db.query(TaskLog)
    if task_type:
        query = query.filter(TaskLog.task_type == task_type)
    if job_type:
        query = query.filter(TaskLog.job_type == job_type)
    total = query.count()
    logs = query.order_by(TaskLog.created_at.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "records": [
            {
                "id": l.id,
                "tenant_id": l.tenant_id,
                "task_type": l.task_type,
                "status": l.status,
                "message": l.message,
                "started_at": l.started_at.isoformat() if l.started_at else None,
                "completed_at": l.completed_at.isoformat() if l.completed_at else None,
                "job_type": l.job_type,
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in logs
        ]
    }


@app.post("/api/v1/tenants", response_model=TenantCreate)
async def create_tenant(tenant: TenantCreate, db=Depends(get_db)):
    db_tenant = Tenant(**tenant.dict())
    db.add(db_tenant)
    db.commit()
    db.refresh(db_tenant)
    return db_tenant


@app.get("/api/v1/tenants/{tenant_id}", response_model=TenantCreate)
async def get_tenant(tenant_id: str, db=Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return tenant


@app.get("/api/v1/tenants", response_model=List[TenantCreate])
async def list_tenants(db=Depends(get_db)):
    tenants = db.query(Tenant).all()
    return tenants


@app.delete("/api/v1/tenants/{tenant_id}")
async def delete_tenant(tenant_id: str, db=Depends(get_db)):
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    
    db.query(ElectricityData).filter(ElectricityData.tenant_id == tenant_id).delete()
    db.query(PredictionResult).filter(PredictionResult.tenant_id == tenant_id).delete()
    db.query(DailyPredictionResult).filter(DailyPredictionResult.tenant_id == tenant_id).delete()
    db.delete(tenant)
    db.commit()
    
    return {"status": "deleted", "tenant_id": tenant_id}


@app.delete("/api/v1/electricity/{tenant_id}")
async def delete_electricity_data(tenant_id: str, start_date: str = None, end_date: str = None, db=Depends(get_db)):
    query = db.query(ElectricityData).filter(ElectricityData.tenant_id == tenant_id)
    
    if start_date:
        query = query.filter(ElectricityData.timestamp >= datetime.fromisoformat(start_date))
    if end_date:
        query = query.filter(ElectricityData.timestamp <= datetime.fromisoformat(end_date))
    
    count = query.delete()
    db.commit()
    
    return {"status": "deleted", "count": count}


@app.post("/api/v1/electricity")
async def ingest_electricity_data(
    data: List[ElectricityDataCreate],
    background_tasks: BackgroundTasks
):
    def process_data(data_list: List[ElectricityDataCreate]):
        db = SessionLocal()
        try:
            for item in data_list:
                ts_str = item.timestamp
                
                if 'T' in ts_str:
                    ts = datetime.fromisoformat(ts_str.replace('Z', '+00:00').split('+')[0])
                else:
                    ts_str = ts_str.replace('/', '-')
                    parts = ts_str.split(' ')[0].split('-')
                    if len(parts) == 3:
                        year, month, day = parts
                        month = month.zfill(2)
                        day = day.zfill(2)
                        date_str = f"{year}-{month}-{day}"
                    else:
                        date_str = parts[0]
                    
                    time_part = ts_str.split(' ')[1] if len(ts_str.split(' ')) > 1 else '00:00:00'
                    if len(time_part.split(':')) == 2:
                        time_part = time_part + ':00'
                    
                    full_str = f"{date_str} {time_part}"
                    ts = datetime.strptime(full_str, '%Y-%m-%d %H:%M:%S')
                
                stmt = pg_insert(ElectricityData).values(
                    tenant_id=item.tenant_id,
                    timestamp=ts,
                    load_kw=float(item.load_kw),
                    temperature=float(item.temperature) if item.temperature else None,
                    humidity=float(item.humidity) if item.humidity else None,
                    is_holiday=1 if item.is_holiday else 0,
                    hour_of_day=ts.hour,
                    day_of_week=ts.weekday()
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=['tenant_id', 'timestamp'],
                    set_={
                        'load_kw': stmt.excluded.load_kw,
                        'temperature': stmt.excluded.temperature,
                        'humidity': stmt.excluded.humidity,
                        'is_holiday': stmt.excluded.is_holiday,
                        'hour_of_day': stmt.excluded.hour_of_day,
                        'day_of_week': stmt.excluded.day_of_week,
                    }
                )
                db.execute(stmt)

            db.commit()
        except Exception as e:
            print(f"Error: {e}")
            db.rollback()
        finally:
            db.close()

    background_tasks.add_task(process_data, data)
    return {"status": "accepted", "records": len(data)}


@app.get("/api/v1/electricity/{tenant_id}")
async def get_electricity_data(
    tenant_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 1000,
    offset: int = 0,
    db=Depends(get_db)
):
    query = db.query(ElectricityData).filter(ElectricityData.tenant_id == tenant_id)

    if start_date:
        query = query.filter(ElectricityData.timestamp >= datetime.fromisoformat(start_date))
    if end_date:
        query = query.filter(ElectricityData.timestamp <= datetime.fromisoformat(end_date))

    total = query.count()
    data = query.order_by(ElectricityData.timestamp.desc()).offset(offset).limit(limit).all()

    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "records": [
            {
                "timestamp": d.timestamp.isoformat(),
                "load_kw": d.load_kw,
                "temperature": d.temperature,
                "humidity": d.humidity,
                "is_holiday": bool(d.is_holiday)
            }
            for d in data
        ]
    }


@app.post("/api/v1/daily/import")
async def import_daily_data(data: List[DailyDataCreate], background_tasks: BackgroundTasks):
    def process_data(data_list: List[DailyDataCreate]):
        db = SessionLocal()
        try:
            for item in data_list:
                from datetime import date
                d = date.fromisoformat(item.date)
                insert_stmt = pg_insert(DailyData).values(
                    tenant_id=item.tenant_id,
                    date=d,
                    load_kwh=float(item.load_kwh),
                    avg_temperature=float(item.avg_temperature) if item.avg_temperature is not None else None,
                    avg_humidity=float(item.avg_humidity) if item.avg_humidity is not None else None,
                    is_holiday=1 if item.is_holiday else 0,
                    is_overday=1 if item.is_overday else 0,
                    qiwen_h=float(item.qiwen_h) if item.qiwen_h is not None else None,
                    qiwen_l=float(item.qiwen_l) if item.qiwen_l is not None else None,
                    xiangdushidu=float(item.xiangdushidu) if item.xiangdushidu is not None else None,
                    fengxiang=item.fengxiang,
                    weather=item.weather,
                )
                upsert_stmt = insert_stmt.on_conflict_do_update(
                    index_elements=['tenant_id', 'date'],
                    set_={
                        'load_kwh': insert_stmt.excluded.load_kwh,
                        'avg_temperature': insert_stmt.excluded.avg_temperature,
                        'avg_humidity': insert_stmt.excluded.avg_humidity,
                        'is_holiday': insert_stmt.excluded.is_holiday,
                        'is_overday': insert_stmt.excluded.is_overday,
                        'qiwen_h': insert_stmt.excluded.qiwen_h,
                        'qiwen_l': insert_stmt.excluded.qiwen_l,
                        'xiangdushidu': insert_stmt.excluded.xiangdushidu,
                        'fengxiang': insert_stmt.excluded.fengxiang,
                        'weather': insert_stmt.excluded.weather,
                    }
                )
                db.execute(upsert_stmt)
            db.commit()
        except Exception as e:
            print(f"Error importing daily data: {e}")
            db.rollback()
        finally:
            db.close()

    background_tasks.add_task(process_data, data)
    return {"status": "accepted", "records": len(data)}


@app.get("/api/v1/daily/{tenant_id}")
async def get_daily_data(
    tenant_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 1000,
    offset: int = 0,
    db=Depends(get_db)
):
    query = db.query(DailyData).filter(DailyData.tenant_id == tenant_id)

    if start_date:
        query = query.filter(DailyData.date >= datetime.fromisoformat(start_date).date())
    if end_date:
        query = query.filter(DailyData.date <= datetime.fromisoformat(end_date).date())

    total = query.count()
    data = query.order_by(DailyData.date.desc()).offset(offset).limit(limit).all()

    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "records": [
            {
                "date": d.date.isoformat(),
                "load_kwh": d.load_kwh,
                "avg_temperature": d.avg_temperature,
                "avg_humidity": d.avg_humidity,
                "is_holiday": bool(d.is_holiday),
                "is_overday": bool(d.is_overday),
                "qiwen_h": d.qiwen_h,
                "qiwen_l": d.qiwen_l,
                "xiangdushidu": d.xiangdushidu,
                "fengxiang": d.fengxiang,
                "weather": d.weather,
            }
            for d in data
        ]
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001)
