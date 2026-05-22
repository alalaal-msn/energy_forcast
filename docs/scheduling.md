# 定时任务说明书

## 概述

系统提供两种调度机制，分别处理 **小时级** 和 **天级** 两条管道：

| 管道 | 模型 | 预测 | 调度器函数 |
|------|------|------|-----------|
| 小时级 | `lightgbm/xgboost` | 单点预测明天 | `daily_training_job` |
| 天级 | `lightgbm_daily/xgboost_daily` | 7天日总量预测 | `daily_daily_job` |

| 调度方式 | 技术栈 | 运行条件 |
|----------|--------|----------|
| 内置调度器 | `schedule` Python 库（守护线程） | scheduler 服务启动即自动运行 |
| Airflow DAG | Airflow `daily_model_training` | 需要额外部署 Airflow 基础设施 |

---

## 一、内置调度器（默认启用）

**服务：** `scheduler:8004`
**代码：** `scheduler/main.py`

### 触发时间

| 时间 (UTC) | 北京时间 | 执行的管道 |
|------------|----------|------------|
| `10:00` | `10:00` | 小时级 (`daily_training_job`) |
| `10:05` | `10:05` | 天级 (`daily_daily_job`) |
| `10:30` | `10:30` | 小时级 (`daily_training_job`) |
| `10:35` | `10:35` | 天级 (`daily_daily_job`) |

> 每天各执行两次（10:00 和 10:30 附近的冗余触发），避免单次失败。

### 小时级执行流程

```
获取所有租户 (GET /api/v1/tenants → data-service:8001)
  │
  ├── 同步数据 (POST /sync → oracle-connector:8010)
  │    参数: {"tenant_id": "...", "hours": 48}
  │
  ├── 触发训练 (POST /api/v1/train → train-service:8002)
  │    参数: {"tenant_id": "...", "model_type": "lightgbm", "force_retrain": true}
  │
  └── 生成预测 (POST /api/v1/predict → predict-service:8003)
       参数: {"tenant_id": "...", "target_date": "明天日期", "model_type": "lightgbm"}
```

### 天级执行流程

```
获取所有租户 (GET /api/v1/tenants → data-service:8001)
  │
  ├── 同步数据 (POST /sync → oracle-connector:8010)
  │    参数: {"tenant_id": "...", "hours": 48}
  │
  ├── 触发天级训练 (POST /api/v1/train/daily → train-service:8002)
  │    参数: {"tenant_id": "...", "model_type": "lightgbm", "force_retrain": true}
  │
  └── 生成7天日预测 (POST /api/v1/predict/7d/daily → predict-service:8003)
       参数: {"tenant_id": "...", "model_type": "lightgbm"}
```

### 手动触发

```bash
curl -X POST http://localhost:8004/api/v1/scheduler/trigger
```

触发后同时执行小时级 + 天级管道。

---

## 二、Airflow DAG（备选方案）

**文件：** `scheduler/dags/daily_training.py`
**DAG ID：** `daily_model_training`

### 调度配置

| 参数 | 值 |
|------|-----|
| `schedule_interval` | `0 2 * * *`（每天 UTC 02:00） |
| `start_date` | `2024-01-01` |
| `catchup` | `false` |
| 重试策略 | 失败重试 2 次，间隔 5 分钟 |

### DAG 任务流（小时级）

```
get_all_tenants → sync_all_tenants_data → trigger_all_training → generate_predictions
```

| 任务 | 调用目标 | 说明 |
|------|----------|------|
| `get_all_tenants` | `GET /api/v1/tenants` → **api-gateway:8000** | 获取租户列表，结果存入 XCom |
| `sync_all_tenants_data` | `POST /sync` → oracle-connector:8010 | 遍历所有租户，同步最近 48 小时 Oracle 数据 |
| `trigger_all_training` | `POST /api/v1/train` → train-service:8002 | 遍历所有租户触发训练（不等待完成） |
| `generate_predictions` | `POST /api/v1/predict` → predict-service:8003 | 遍历所有租户生成明天预测 |

> 天级 DAG 需要单独创建，流程类似但调用 `/api/v1/train/daily` 和 `/api/v1/predict/7d/daily`。

---

## 三、被调用的服务接口

### Train-Service (`train-service:8002`)

| 接口 | 用途 | 被调度器调用 |
|------|------|:------------:|
| `POST /api/v1/train` | 触发小时级模型训练（后台任务） | 是（小时级管道） |
| `POST /api/v1/train/daily` | 触天级模型训练（days_ahead 多输出） | 是（天级管道） |
| `GET /api/v1/models/{tenant_id}/status` | 查询训练状态 | 否 |

### Predict-Service (`predict-service:8003`)

| 接口 | 用途 | 被调度器调用 |
|------|------|:------------:|
| `POST /api/v1/predict` | 单点预测（明天，小时级） | 是（小时级管道） |
| `POST /api/v1/predict/24h` | 递归预测未来 24 小时 | 否 |
| `POST /api/v1/predict/7d` | 递归预测未来 7 天（小时级聚合） | 否 |
| `POST /api/v1/predict/7d/daily` | 天级模型预测未来 7 天日总量 | 是（天级管道） |

### Data-Service (`data-service:8001`)

| 接口 | 用途 | 被调度器调用 |
|------|------|:------------:|
| `GET /api/v1/tenants` | 获取租户列表 | 是 |
| `POST /api/v1/daily/import` | 导入天级数据（包含 upsert） | 否（由内部聚合或 Oracle 同步触发） |
| `GET /api/v1/daily/{tenant_id}` | 查询天级历史数据 | 否 |

### API Gateway (`api-gateway:8000`)

| 接口 | 用途 |
|------|------|
| `POST /api/v1/daily/import` | 代理到 data-service |
| `GET /api/v1/daily/{tenant_id}` | 代理到 data-service |
| `POST /api/v1/train/daily` | 代理到 train-service |
| `POST /api/v1/predict/7d/daily` | 代理到 predict-service |

---

## 四、数据流

```
scheduler
  │
  ├──→ data-service:8001 ────→ PostgreSQL (读取租户列表)
  │
  ├──→ oracle-connector:8010 ──→ Oracle (拉取最新数据)
  │                        └──→ data-service:8001 ──→ PostgreSQL (写入同步数据)
  │
  ├──→ train-service:8002 ────→ PostgreSQL (读取历史/天级数据)
  │                       └──→ {MODEL_DIR}/*.pkl (写入小时/天级模型)
  │
  └──→ predict-service:8003 ──→ PostgreSQL (写入小时/天级预测)
                           └──→ InfluxDB (写入小时级预测)
```

---

## 五、配置参考

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| 小时级调度时间 | `10:00`、`10:30` Beijing | `scheduler/main.py:94-95` |
| 天级调度时间 | `10:05`、`10:35` Beijing | `scheduler/main.py:96-97` |
| Airflow 调度时间 | `0 2 * * *` | `scheduler/dags/daily_training.py:100` |
| 训练超时 | 1800 秒（30 分钟） | `shared/config/settings.py` |
| 默认模型类型 | `lightgbm` | 两个管道均固定使用 |
| 天级最少数据量 | 14 条 | 不足时训练标记为 failed |
| 天级 days_ahead 最大值 | 7 | 7 天直接预测 |
| 调度轮询间隔 | 60 秒 | `scheduler/main.py:99` |

---

## 六、监控与排查

- **调度器日志：** `docker logs energy_forecast_system-scheduler-1`
- **训练失败原因：** 查看 train-service 日志，训练状态仅记录 `ready/failed` 不存原因
- **手动测试调度：** `curl -X POST http://localhost:8004/api/v1/scheduler/trigger`
- **健康检查：** `curl http://localhost:8004/health`
