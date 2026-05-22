#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Oracle 数据库同步工具

功能：
  - 从 Oracle 数据库查询电力数据
  - 将数据同步到 data-service (POST /api/v1/electricity)
  - 数据同时写入 InfluxDB

使用前提：
  1. 安装 Oracle Instant Client ( Thick mode )
  2. 确保 data-service 和 InfluxDB 正在运行
  3. 目标 tenant 需要先在 data-service 中创建

使用示例：
  # 基本用法 (查询表所有数据，同步到 oracle_tenant)
  python sync.py tenant_id "SELECT * FROM ELECTRICITY_DATA"

  # 指定租户和查询条件
  python sync.py my_tenant "SELECT * FROM ELECTRICITY_DATA WHERE ROWNUM <= 100"

  # Docker 方式运行
  docker run --rm --network host oracle-connector:latest \\
    python3 /app/sync.py my_tenant "SELECT * FROM ELECTRICITY_DATA WHERE ROWNUM <= 100" 
"""

import os
import sys
import structlog
from datetime import datetime
from typing import Optional, List, Dict, Any
import oracledb
import pandas as pd
import httpx


# ============================================================================
# 初始化配置
# ============================================================================

# 启用 Thick mode - 连接老版本 Oracle 数据库必需
# 需要 Oracle Instant Client 库 (/opt/oracle 目录)
ORACLE_CLIENT_DIR = os.getenv("ORACLE_CLIENT_DIR", "/opt/oracle")
if os.path.exists(ORACLE_CLIENT_DIR):
    # 初始化 Oracle 客户端库
    # 解决 DPY-3010 错误 (thin mode 不支持老版本 Oracle)
    oracledb.init_oracle_client(lib_dir=ORACLE_CLIENT_DIR)

# 配置日志输出格式
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),      # ISO 格式时间戳
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.dev.ConsoleRenderer()                     # 彩色控制台输出
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
)

logger = structlog.get_logger()


# ============================================================================
# Oracle 数据库配置
# ============================================================================

# Oracle 连接参数 (从环境变量读取，默认值适用于开发环境)
ORACLE_HOST = os.getenv("ORACLE_HOST", "192.168.1.102")      # Oracle 服务器地址
ORACLE_PORT = os.getenv("ORACLE_PORT", "1521")              # Oracle 端口
ORACLE_SID = os.getenv("ORACLE_SID", "orcl")               # Oracle SID/服务名
ORACLE_USER = os.getenv("ORACLE_USER", "qx")               # Oracle 用户名
ORACLE_PASSWORD = os.getenv("ORACLE_PASSWORD", "111111")   # Oracle 密码

# data-service 地址 (用于上传数据)
DATA_SERVICE_URL = os.getenv("DATA_SERVICE_URL", "http://localhost:8001")


# ============================================================================
# Oracle 连接
# ============================================================================

def get_oracle_connection():
    """
    创建 Oracle 数据库连接

    返回:
        oracledb.Connection: Oracle 数据库连接对象
    """
    # 构建 TNS 连接字符串: host:port/sid
    dsn = oracledb.makedsn(ORACLE_HOST, ORACLE_PORT, ORACLE_SID)
    # 使用 Easy Connect 简化连接方式
    return oracledb.connect(user=ORACLE_USER, password=ORACLE_PASSWORD, dsn=dsn)


# ============================================================================
# 数据查询
# ============================================================================

def fetch_electricity_data(query: str, hours: int = 168) -> List[Dict[str, Any]]:
    """
    从 Oracle 数据库查询电力数据

    参数:
        query: 要执行的 SQL 查询语句
        hours: 要查询的小时数 (当前未使用，保留参数)

    返回:
        List[Dict]: 查询结果的字典列表，每条记录包含字段名和值
    """
    try:
        # 获取连接并创建游标
        conn = get_oracle_connection()
        cursor = conn.cursor()

        logger.info("正在执行 SQL 查询")
        cursor.execute(query)

        # 获取查询结果的列名 (转换为小写)
        # cursor.description 包含 (name, type, display_size, ...) 我们只需要 name
        columns = [col[0].lower() for col in cursor.description]
        rows = cursor.fetchall()

        # 关闭游标和连接 (释放资源)
        cursor.close()
        conn.close()

        # 将结果转换为字典列表
        data = []
        for row in rows:
            record = dict(zip(columns, row))

            # 处理 timestamp 字段 - 转换为 ISO 格式字符串
            if isinstance(record.get('timestamp'), datetime):
                record['timestamp'] = record['timestamp'].isoformat()

            # 处理 is_holiday 字段 - Oracle 可能返回 0/1 而非 True/False
            if 'is_holiday' in record and record['is_holiday'] in [0, 1]:
                record['is_holiday'] = bool(record['is_holiday'])

            data.append(record)

        logger.info(f"从 Oracle 获取了 {len(data)} 条记录")
        return data

    except oracledb.Error as e:
        logger.error(f"Oracle 查询错误: {e}")
        return []


# ============================================================================
# 数据上传
# ============================================================================

def upload_to_data_service(data: List[Dict[str, Any]], tenant_id: str) -> bool:
    """
    将数据上传到 data-service

    参数:
        data: 要上传的数据列表
        tenant_id: 租户 ID (用于标识数据归属)

    返回:
        bool: 上传是否成功
    """
    # 空数据直接返回失败
    if not data:
        return False

    # 预处理数据：转换时间戳格式为 data-service 需要的格式
    # Oracle 返回 ISO 格式如 "2023-05-03T00:00:00"，需要转换为 "2023-05-03 00:00:00"
    # 否则 data-service 无法解析
    for record in data:
        if 'timestamp' in record and record['timestamp']:
            ts = record['timestamp']
            # 如果是 ISO 格式 (带 T)，转换为空格分隔
            if 'T' in ts:
                record['timestamp'] = ts.replace('T', ' ')

    try:
        # 使用 httpx 发送 POST 请求
        with httpx.Client(timeout=60.0) as client:
            # 发送到 data-service 的 /api/v1/electricity 端点
            # data-service 会:
            # 1. 将数据保存到 PostgreSQL (electricity_data 表)
            # 2. 同时写入 InfluxDB (用于可视化)
            response = client.post(
                f"{DATA_SERVICE_URL}/api/v1/electricity",
                json=data
            )

            # 检查响应状态码
            if response.status_code == 200:
                result = response.json()
                logger.info(f"上传成功: {result.get('records', 0)} 条记录")
                return True
            else:
                logger.error(f"上传失败, 状态码: {response.status_code}, 响应: {response.text}")

    except Exception as e:
        logger.error(f"上传错误: {e}")

    return False


# ============================================================================
# 主同步函数
# ============================================================================

def sync(query: str, tenant_id: str = "oracle_tenant") -> Dict[str, Any]:
    """
    执行完整的同步流程: Oracle -> data-service -> InfluxDB

    参数:
        query: SQL 查询语句
        tenant_id: 目标租户 ID (必须在 data-service 中存在)

    返回:
        Dict: 同步结果, 包�� status, records, tenant_id
    """
    logger.info(f"开始同步数据到租户: {tenant_id}")

    # 第一步: 从 Oracle 查询数据
    data = fetch_electricity_data(query)

    # 检查是否获取到数据
    if not data:
        logger.warning("未获取到任何数据")
        return {"status": "no_data", "records": 0, "tenant_id": tenant_id}

    # 第二步: 为每条记录添加 tenant_id
    # data-service 要求每个数据记录必须包含 tenant_id 字段
    for record in data:
        record['tenant_id'] = tenant_id

    # 第三步: 上传到 data-service
    # data-service 会自动将数据写入 InfluxDB
    success = upload_to_data_service(data, tenant_id)

    return {
        "status": "success" if success else "failed",
        "records": len(data),
        "tenant_id": tenant_id
    }


# ============================================================================
# 命令行入口
# ============================================================================

if __name__ == "__main__":
    # 检查命令行参数
    if sys.argv[1] == '--help':
        print("""
Oracle 数据同步工具

用法:
  python sync.py [租户ID] "[SQL查询]"

示例:
  python sync.py 1028 "SELECT * FROM ELECTRICITY_DATA WHERE TENANT_ID = 1028 and ROWNUM <= 100
  python sync.py 1028 "SELECT TENANT_ID, TIMESTAMP, LOAD_KW, IS_HOLIDAY, TEMPERATURE, HUMIDITY FROM ELECTRICITY_DATA WHERE TENANT_ID = 1028" 
  python sync.py 1028 "SELECT * FROM ELECTRICITY_DATA WHERE timestamp > SYSDATE - 7" 

Docker 方式:
  docker build oracle-connector -t oracle-connector:test
  docker run --rm -it --network host oracle-connector:test bash
  docker compose up -d oracle-connector
  docker run --rm --network host oracle-connector:latest \\
    python3 /app/sync.py tenant_id "SELECT * FROM ELECTRICITY_DATA WHERE ROWNUM <= 100" 
        """.strip())
        sys.exit(1)

    # 获取命令行参数
    # 第一个参数是租户 ID (必需, 默认 "1028")
    # 第二个参数是 SQL 查询 (可选)
    # 修改这两个参数为默认值 "SELECT TENANT_ID, TIMESTAMP, LOAD_KW, IS_HOLIDAY, TEMPERATURE, HUMIDITY FROM ELECTRICITY_DATA WHERE TENANT_ID = 1028" 1028
    
    tenant_id = sys.argv[1] if len(sys.argv) > 1 else "1028"
    strsql = f"SELECT TENANT_ID, TIMESTAMP, LOAD_KW, IS_HOLIDAY, TEMPERATURE, HUMIDITY FROM ELECTRICITY_DATA WHERE TENANT_ID = {tenant_id}"
    query = sys.argv[2] if len(sys.argv) > 2 else strsql

    # 执行同步
    result = sync(query, tenant_id)

    # 打印结果 (JSON 格式)
    print(result)