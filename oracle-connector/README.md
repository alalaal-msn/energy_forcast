# Oracle 数据同步使用说明

## 快速同步命令

### 方式一：使用 API 触发同步

```bash
# 测试 Oracle 连接
curl http://localhost:8010/test-oracle

# 触发数据同步（通过 API）
curl -X POST "http://localhost:8010/sync?table_name=your_table&tenant_id=your_tenant&hours=168"
```

### 方式二：本地 Python 脚本

```bash
# 1. 安装依赖
pip install oracledb httpx pandas

# 2. 设置环境变量
export ORACLE_HOST=192.168.1.102
export ORACLE_PORT=1521
export ORACLE_SID=orcl
export ORACLE_USER=qx
export ORACLE_PASSWORD=111111

# 3. 创建目标租户
curl -X POST http://localhost:8001/api/v1/tenants \
  -H "Content-Type: application/json" \
  -d '{"id":"your_tenant","name":"你的公司","industry":"制造业"}'

# 4. 执行同步
python oracle-connector/sync.py "SELECT * FROM your_table WHERE data_time >= SYSDATE - 7" your_tenant
```

## Oracle 数据表格式要求

你的 Oracle 表需要包含以下字段（字段名不区分大小写）：

| 字段名 | 类型 | 说明 |
|--------|------|------|
| tenant_id | VARCHAR2 | 租户标识 |
| timestamp | DATE | 数据时间 |
| load_kw | NUMBER | 用电量 (kW) |
| temperature | NUMBER | 温度 (可选) |
| humidity | NUMBER | 湿度 (可选) |
| is_holiday | NUMBER | 是否假日 0/1 (可选) |

## 示例查询

```sql
-- 获取最近7天的数据
SELECT 
    tenant_id,
    data_time AS timestamp,
    load_kw,
    temperature,
    humidity,
    is_holiday
FROM electricity_data
WHERE data_time >= SYSDATE - 7
ORDER BY data_time DESC

-- 获取特定租户的数据
SELECT 
    tenant_id,
    data_time AS timestamp,
    load_kw,
    temperature,
    humidity
FROM your_table
WHERE tenant_id = 'QX001'
  AND data_time >= SYSDATE - 30
```

## 配置说明

连接信息（已配置）：
- 地址: 192.168.1.102:1521
- SID: orcl
- 用户: qx
- 密码: 111111

如需修改，请编辑 `docker-compose.yml` 中的环境变量。
