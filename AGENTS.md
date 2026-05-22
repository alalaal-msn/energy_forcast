# 能源预测系统

## 架构
```
api-gateway:8000 → data-service:8001 → PostgreSQL
      ↓               ↓
train-service:8002 → predict-service:8003 → InfluxDB
      ↑                   ↓
scheduler:8004（通过 api-gateway 代理触发）
oracle-connector:8010（host 网络模式）→ data-service
Redis:6379（api-gateway 使用）
```

## 服务列表

| 服务 | 端口 | 用途 |
|------|------|------|
| api-gateway | 8000 | 通过 httpx 代理所有服务请求 |
| data-service | 8001 | 租户管理、数据接入 → PostgreSQL + InfluxDB |
| train-service | 8002 | 模型训练（LightGBM、XGBoost），读 PostgreSQL，写 `{MODEL_DIR}/` |
| predict-service | 8003 | 加载预测结果 → InfluxDB，从 `{MODEL_DIR}/` 读取模型 |
| scheduler | 8004 | 内置调度器（每天北京时间 02:00/02:05 小时级和天级训练，02:30/02:35 预测），另有 Airflow DAG `daily_model_training` |
| web-ui | 8005 | FastAPI + Jinja2 模板 |
| oracle-connector | 8010 | 从 192.168.1.102:1521 Oracle 同步数据，使用 `network_mode: host` 运行 |

## 数据库
- PostgreSQL：`postgresql://energy_user:energy_pass@localhost:5432/energy_forecast`
- InfluxDB：`http://localhost:8086`，token：`my-super-secret-token`，org：`energy`，bucket：`predictions`
- Redis：`redis://localhost:6379`（api-gateway 使用）

## 关键命令

```bash
# 启动所有服务
docker-compose up -d

# 运行单个服务（需要先启动 PostgreSQL + InfluxDB + Redis）
python -m uvicorn <service>.main:app --host 0.0.0.0 --port <port>

# 运行测试（conftest 自动启动 docker-compose，等待健康检查最多 60 秒）
pytest

# 手动触发调度器
curl -X POST http://localhost:8004/api/v1/scheduler/trigger
```

## 模型训练
- 触发接口：`POST http://localhost:8002/api/v1/train`（或通过 api-gateway `/api/v1/predict`）
- 特征：`hour_of_day`、`day_of_week`、`day_of_month`、`month`、`is_holiday`、`temperature`、`humidity`、`lag_1/7/24/168/336/720`、`rolling_mean/std_24/168/720`
- 最少数据量：336 条记录（2 周，确保 lag_336 有足够数据）
- 训练数据量：支持最多 26304 小时（3 年）
- 模型文件：`{MODEL_DIR}/{tenant_id}_{model_type}.pkl`（默认：`/app/saved_models`，从 `./saved_models` 挂载）

## 预测逻辑
- **递归多步预测**：预测值加入历史序列，动态计算 lag/rolling 特征（不再是历史平均值）
- **24小时预测**：`POST /api/v1/predict/24h`，递归预测未来24小时
- **7天预测**：`POST /api/v1/predict/7d`，递归预测168小时后按天汇总
- **气温/湿度**：使用历史同期平均值（相同 hour_of_day + month）
- **节假日**：优先查询 Oracle `JN_HOLIDAY` 表（via `oracle-connector /holiday?date=YYYY-MM-DD`），fallback 到 `holidays.China()` 库
- 特征工程代码在 `shared/feature_engineering.py`，训练和预测服务共享

## API 说明
- 租户相关请求必须携带 `X-Tenant-ID` 请求头（由 api-gateway 强制检查）
- api-gateway 代理规则：租户相关 → data-service，预测相关 → predict-service，模型相关 → train-service
- 每个服务有独立的 `requirements.txt`
- 共享代码位于 `shared/`（模型、配置）

## 测试
- 配置：`pytest.ini`（testpaths: tests，addopts: `-v --tb=short`）
- 测试固件 `tests/conftest.py` 自动启动 docker-compose 服务
- 健康检查：所有服务均有 `/health` 端点
- 示例数据固件：168 小时（1 周），包含 `load_kw`、`temperature`、`humidity`、`is_holiday`

## 配置
- 统一配置在 `shared/config/settings.py`，所有服务使用相同的环境变量默认值
- `DEFAULT_MODEL_TYPE = "lightgbm"`，`TRAIN_TIMEOUT_SECONDS = 1800`