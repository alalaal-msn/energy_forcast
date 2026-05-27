# 能源预测系统

基于机器学习的电力负荷预测系统，支持小时级和天级用电预测，提供数据导入、模型训练、预测结果展示等完整功能。

## 架构

```
┌──────────┐   ┌─────────────────────────────────┐
│ Oracle DB │   │            Web UI :8005          │
│ 192.168.  │   │  (FastAPI + Jinja2 管理平台)     │
│ 1.102     │   └──────────┬──────────────────────┘
└─────┬─────┘              │
      │                    │
┌─────▼──────────┐  ┌─────▼──────────────────────┐
│oracle-connector │  │      api-gateway :8000      │
│ :8010 (host)    │  │  (请求代理 + 租户认证)       │
└─────┬──────────┘  └──────┬──────────────────────┘
      │                    │
      ▼                    ▼
┌─────────────────────────────────────────────────┐
│              data-service :8001                  │
│     租户管理 / 数据接入 → PostgreSQL + InfluxDB    │
└──────┬────────────────────────────────┬─────────┘
       │                                │
       ▼                                ▼
┌──────────────┐              ┌──────────────────┐
│train-service │              │ predict-service   │
│   :8002      │              │    :8003          │
│ LightGBM /   │              │ 加载模型预测 →    │
│ XGBoost 训练  │              │ InfluxDB 存储结果  │
└──────┬───────┘              └───────┬──────────┘
       │                              │
       └──────────┬───────────────────┘
                  │
         ┌────────▼────────┐
         │   scheduler:8004 │
         │ 内置调度任务      │
         │ 02:00 / 02:30    │
         └─────────────────┘
```

## 技术栈

- **后端**: Python FastAPI, SQLAlchemy, PostgreSQL, InfluxDB, Redis
- **机器学习**: LightGBM, XGBoost
- **前端**: Jinja2 模板, Chart.js
- **部署**: Docker Compose
- **数据源**: Oracle 11g (192.168.1.102:1521)

## 快速开始

### 前置条件

- Docker & Docker Compose
- 至少 4GB 可用内存

### 启动所有服务

```bash
docker-compose up -d
```

首次启动会自动创建数据库表，等待所有服务健康检查通过（约 30 秒）。

### 访问

| 服务 | 地址 |
|------|------|
| 管理平台 | http://localhost:8005 |
| API Gateway | http://localhost:8000 |
| Data Service | http://localhost:8001 |
| Train Service | http://localhost:8002 |
| Predict Service | http://localhost:8003 |
| Scheduler | http://localhost:8004 |
| Oracle Connector | http://localhost:8010 |

### 手动触发调度

```bash
curl -X POST http://localhost:8004/api/v1/scheduler/trigger
```

## 功能说明

### 数据导入（`/import`）

两种数据源、四种导入方式：

- **小时级数据**: CSV 上传 / Oracle 同步（最近 48 小时）
- **天级数据**: CSV 上传 / Oracle 同步（最近 365 天）

CSV 支持字段：
- 小时级: `TIMESTAMP, LOAD_KW, TEMPERATURE, HUMIDITY, IS_HOLIDAY`
- 天级: `DATE, LOAD_KWH, QIWEN_H, QIWEN_L, XIANGDUSHIDU, IS_HOLIDAY, IS_OVERDAY, FENGXIANG, WEATHER`

### 模型训练（`/tenants/{id}`）

- 支持 **LightGBM** 和 **XGBoost** 两种算法
- 小时级模型（预测未来 24 小时负荷）
- 天级模型（预测未来 7 天用电量）
- 训练参数：学习率、树深度、叶子数可配置
- 训练状态实时显示（按钮计时 + 状态徽章轮询）

### 特征工程

特征由 `shared/feature_engineering.py` 统一计算，训练和预测服务共享：

- 时间特征：`hour_of_day`, `day_of_week`, `day_of_month`, `month`
- 天气特征：`temperature`, `humidity`
- 节假日：`is_holiday`（优先 Oracle `JN_HOLIDAY` 表，fallback `holidays.China()`）
- 滞后特征：`lag_1`, `lag_7`, `lag_24`, `lag_168`, `lag_336`, `lag_720`
- 滚动统计：`rolling_mean_24/168/720`, `rolling_std_24/168/720`

### 预测（`/predictions`）

- **24 小时预测**: 递归多步预测，动态计算 lag/rolling 特征
- **7 天小时级预测**: 递归 168 步
- **7 天日级预测**: 按天汇总
- 气温/湿度使用历史同期平均值（相同时段 + 月份）

### 定时调度

内置调度器每天北京时间定时执行：

| 时间 | 任务 |
|------|------|
| 02:00 | 小时级训练 + 24h 预测 |
| 02:05 | 天级训练 + 7d 预测 |
| 02:30 | 小时级训练 + 24h 预测（第二轮） |
| 02:35 | 天级训练 + 7d 预测（第二轮） |

任务执行记录持久化到 `task_logs` 表，可在仪表盘查看。

## API 概览

### 数据服务 (`data-service :8001`)

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/v1/tenants` | 租户列表 |
| POST | `/api/v1/tenants` | 创建租户 |
| DELETE | `/api/v1/tenants/{id}` | 删除租户 |
| GET/POST | `/api/v1/electricity/{id}` | 小时级用电数据 |
| GET/POST | `/api/v1/daily/{id}` | 天级用电数据 |
| POST | `/api/v1/task-logs` | 创建任务日志 |
| GET | `/api/v1/task-logs` | 查询任务日志 |

### 训练服务 (`train-service :8002`)

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/train` | 启动小时级训练 |
| POST | `/api/v1/train/daily` | 启动天级训练 |
| GET | `/api/v1/models` | 模型列表（分页） |
| GET | `/api/v1/models/{id}/status` | 模型状态 |
| DELETE | `/api/v1/models/{id}` | 删除模型 |

### 预测服务 (`predict-service :8003`)

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/v1/predict/24h` | 24 小时预测 |
| POST | `/api/v1/predict/7d` | 7 天小时级预测 |
| POST | `/api/v1/predict/7d/daily` | 7 天日级预测 |
| GET | `/api/v1/predict/comparison` | 预测 vs 实际对比 |

## 配置

关键环境变量（`shared/config/settings.py`）：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `DATABASE_URL` | `postgresql://energy_user:energy_pass@postgres:5432/energy_forecast` | PostgreSQL 连接 |
| `INFLUXDB_URL` | `http://localhost:8086` | InfluxDB 地址 |
| `INFLUXDB_TOKEN` | `my-super-secret-token` | InfluxDB 令牌 |
| `MODEL_DIR` | `/app/saved_models` | 模型文件存储目录 |
| `DEFAULT_MODEL_TYPE` | `lightgbm` | 默认模型类型 |
| `TRAIN_TIMEOUT_SECONDS` | `1800` | 训练超时（秒） |

## 运行测试

```bash
# 需要先启动 PostgreSQL + InfluxDB + Redis
pytest
```

测试配置：
- `pytest.ini` 配置测试路径和选项
- `tests/conftest.py` 自动启动 docker-compose 服务
- 健康检查超时 60 秒
- 示例数据：168 小时负荷数据

## 项目结构

```
├── api-gateway/          # API 网关（请求代理）
├── data-service/         # 数据服务（租户、数据接入）
├── train-service/        # 模型训练
├── predict-service/      # 预测服务
├── scheduler/            # 定时调度器
├── oracle-connector/     # Oracle 数据同步
├── web-ui/               # Web 管理界面
│   └── templates/        # Jinja2 页面模板
├── shared/               # 共享代码
│   ├── config/           # 配置
│   └── libs/             # 特征工程、模型定义
├── tests/                # 测试用例
├── saved_models/         # 模型文件持久化目录
└── docker-compose.yml    # 服务编排
```

## 许可

内部项目
