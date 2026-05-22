#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Oracle Connector API 服务

功能:
  - 提供 REST API 接口触发 Oracle 数据同步
  - 同步执行同步操作
  - 支持自定义查询和定时同步

使用前提:
  1. 需要 Oracle Instant Client (Thick mode)
  2. data-service 需要正在运行
  3. 目标 tenant 需要先创建

使用示例:
  # 启动服务
  python main.py

  # 触发同步
  curl -X POST "http://localhost:8010/sync?tenant_id=my_tenant&hours=24"

  # 测试 Oracle 连接
  curl "http://localhost:8010/test-oracle"
"""

import os
import structlog
from datetime import datetime
from typing import Optional, List, Dict, Any
from fastapi import FastAPI, HTTPException, Query
import oracledb
import pandas as pd
import httpx

oracledb.init_oracle_client(lib_dir="/opt/oracle")


# ============================================================================
# 日志配置
# ============================================================================

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.processors.JSONRenderer()
    ]
)

logger = structlog.get_logger()


# ============================================================================
# FastAPI 应用
# ============================================================================

app = FastAPI(
    title="Oracle Connector API",
    version="1.0.0",
    description="Oracle 数据库同步到 data-service 的 API 服务"
)


# ============================================================================
# 配置
# ============================================================================

# Oracle 连接配置 (从环境变量读取)
ORACLE_HOST = os.getenv("ORACLE_HOST", "192.168.1.102")
ORACLE_PORT = os.getenv("ORACLE_PORT", "1521")
ORACLE_SID = os.getenv("ORACLE_SID", "orcl")
ORACLE_USER = os.getenv("ORACLE_USER", "qx")
ORACLE_PASSWORD = os.getenv("ORACLE_PASSWORD", "111111")

# data-service 地址
DATA_SERVICE_URL = os.getenv("DATA_SERVICE_URL", "http://localhost:8001")

# 租户映射 (可选: Oracle 用户 -> 平台租户)
TENANT_MAPPING = {
    "default": "oracle_tenant"    # 默认租户
}


# ============================================================================
# Oracle 连接
# ============================================================================

def get_oracle_connection() -> oracledb.Connection:
    """
    创建 Oracle 数据库连接 (Thick mode)

    返回:
        oracledb.Connection: Oracle 连接对象
    """
    dsn = oracledb.makedsn(ORACLE_HOST, ORACLE_PORT, ORACLE_SID)
    return oracledb.connect(user=ORACLE_USER, password=ORACLE_PASSWORD, dsn=dsn)


# ============================================================================
# 数据查询
# ============================================================================

def get_table_columns(table_name: str) -> List[str]:
    """
    获取 Oracle 表的列名

    参数:
        table_name: 表名

    返回:
        List[str]: 列名列表
    """
    conn = get_oracle_connection()
    cursor = conn.cursor()
    cursor.execute(f"""
        SELECT column_name 
        FROM user_tab_columns 
        WHERE table_name = UPPER('{table_name}')
        ORDER BY column_id
    """)
    columns = [row[0] for row in cursor.fetchall()]
    cursor.close()
    conn.close()
    return columns


def fetch_electricity_data(
    query: str = None,
    table_name: str = "electricity_data",
    tenant_id: str = "oracle_tenant",
    hours: int = 168
) -> List[Dict[str, Any]]:
    """
    从 Oracle 查询电力数据

    参数:
        query: 自定义 SQL 查询 (可选)
        table_name: 表名 (默认: electricity_data)
        tenant_id: 目标租户 ID
        hours: 查询最近多少小时的数据

    返回:
        List[Dict]: 数据字典列表
    """

    if query is None:
        columns = get_table_columns(table_name)
        columns.remove("ID")
        col_list = ", ".join(columns)
        query = f"""
        SELECT {col_list} FROM {table_name}
        WHERE tenant_id = '{tenant_id}'
        AND timestamp >= trunc(SYSDATE - {hours}/24)
        """
        # ORDER BY timestamp DESC

    try:
        conn = get_oracle_connection()
        cursor = conn.cursor()
        logger.info(f"执行查询: {query}")
        cursor.execute(query)
        columns = [col[0].lower() for col in cursor.description]
        rows = cursor.fetchall()
        cursor.close()
        conn.close()

        data = []
        for row in rows:
            record = dict(zip(columns, row))
            if isinstance(record.get('timestamp'), datetime):
                record['timestamp'] = record['timestamp'].isoformat()
            if 'is_holiday' in record and record['is_holiday'] in [0, 1]:
                record['is_holiday'] = bool(record['is_holiday'])
            if 'tenant_id' in record:
                record['tenant_id'] = str(record['tenant_id'])
            record.pop('id', None)
            record.pop('is_overday', None)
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
        tenant_id: 目标租户 ID

    返回:
        bool: 是否上传成功
    """
    if not data:
        logger.warning("没有数据可上传")
        return False

    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{DATA_SERVICE_URL}/api/v1/electricity",
                json=data,
                headers={"X-Tenant-ID": tenant_id}
            )

            if response.status_code in [200, 202]:
                result = response.json()
                logger.info(f"上传成功: {result.get('records', 0)} 条记录")
                return True
            else:
                logger.error(f"上传失败, 状态码: {response.status_code}, 响应: {response.text}")
                return False

    except httpx.ConnectError as e:
        logger.error(f"无法连接到 data-service: {DATA_SERVICE_URL}, 错误: {e}")
        return False
    except Exception as e:
        logger.error(f"上传错误: {e}")
        return False


# ============================================================================
# 每日数据同步
# ============================================================================

def fetch_daily_data(
    tenant_id: str = "oracle_tenant",
    days: int = 365
) -> List[Dict[str, Any]]:
    try:
        conn = get_oracle_connection()
        cursor = conn.cursor()

        # discover column names from the table
        cols = get_table_columns("ELECTRICITY_DAY_DATA")
        if not cols:
            logger.error("Table ELECTRICITY_DAY_DATA not found or has no columns")
            conn.close()
            return []
        logger.info(f"ELECTRICITY_DAY_DATA columns: {cols}")

        # identify the date column – prefer common names
        upper_cols = [c.upper() for c in cols]
        date_col = None
        for candidate in ["DAY_DATE", "DATA_DATE", "RECORD_DATE", "MEASURE_DATE", "DATE", "TIMESTAMP"]:
            if candidate in upper_cols:
                date_col = cols[upper_cols.index(candidate)]
                break
        if not date_col:
            date_col = cols[0]
        logger.info(f"Using date column: {date_col}")

        col_list = ", ".join(cols)
        query = f"""
        SELECT {col_list} FROM ELECTRICITY_DAY_DATA
        WHERE tenant_id = '{tenant_id}'
        AND "{date_col}" >= trunc(SYSDATE - {days})
        ORDER BY "{date_col}" ASC
        """
        logger.info(f"执行每日数据查询: {query}")
        cursor.execute(query)
        result_columns = [col[0].lower() for col in cursor.description]
        rows = cursor.fetchall()
        cursor.close()
        conn.close()

        date_col_lower = date_col.lower()
        data = []
        for row in rows:
            record = dict(zip(result_columns, row))

            date_val = None
            if date_col_lower in record:
                v = record[date_col_lower]
                if isinstance(v, datetime):
                    date_val = v.strftime('%Y-%m-%d')
                elif isinstance(v, str):
                    date_val = v[:10]
                else:
                    date_val = str(v)

            entry = {
                'tenant_id': str(record.get('tenant_id', '')),
                'date': date_val or '',
                'load_kwh': 0.0,
                'avg_temperature': None,
                'avg_humidity': None,
                'is_holiday': False,
                'is_overday': False,
                'qiwen_h': None,
                'qiwen_l': None,
                'xiangdushidu': None,
                'fengxiang': None,
                'weather': None,
            }

            for kw_key in ['load_kwh', 'load_kw', 'LOAD_KWH', 'LOAD_KW']:
                if kw_key.lower() in record and record[kw_key.lower()] is not None:
                    try:
                        entry['load_kwh'] = float(record[kw_key.lower()])
                        break
                    except (ValueError, TypeError):
                        pass

            # Map qiwen_h, qiwen_l, xiangdushidu (Oracle column: XIANGDUISHIDU)
            for oracle_key, entry_key in [
                ('qiwen_h', 'qiwen_h'), ('QIWEN_H', 'qiwen_h'),
                ('qiwen_l', 'qiwen_l'), ('QIWEN_L', 'qiwen_l'),
                ('xiangdushidu', 'xiangdushidu'),
                ('XIANGDUISHIDU', 'xiangdushidu'),
            ]:
                lk = oracle_key.lower()
                if lk in record and record[lk] is not None:
                    try:
                        entry[entry_key] = float(record[lk])
                    except (ValueError, TypeError):
                        pass

            # Compute avg_temperature from qiwen_h/qiwen_l if available
            if entry['qiwen_h'] is not None and entry['qiwen_l'] is not None:
                entry['avg_temperature'] = (entry['qiwen_h'] + entry['qiwen_l']) / 2.0
            else:
                for temp_key in ['temperature', 'avg_temperature', 'TEMPERATURE']:
                    if temp_key.lower() in record and record[temp_key.lower()] is not None:
                        try:
                            entry['avg_temperature'] = float(record[temp_key.lower()])
                            break
                        except (ValueError, TypeError):
                            pass

            for hum_key in ['humidity', 'avg_humidity', 'HUMIDITY']:
                if hum_key.lower() in record and record[hum_key.lower()] is not None:
                    try:
                        entry['avg_humidity'] = float(record[hum_key.lower()])
                        break
                    except (ValueError, TypeError):
                        pass

            for holi_key in ['is_holiday', 'holiday', 'IS_HOLIDAY', 'HOLIDAY', 'IS_HOLIDAY_FLAG']:
                if holi_key.lower() in record:
                    v = record[holi_key.lower()]
                    if v is not None:
                        entry['is_holiday'] = bool(int(v)) if str(v) in ['0', '1'] else bool(v)
                        break

            for over_key in ['is_overday', 'IS_OVERDAY', 'overday', 'OVERDAY']:
                if over_key.lower() in record:
                    v = record[over_key.lower()]
                    if v is not None:
                        entry['is_overday'] = bool(int(v)) if str(v) in ['0', '1'] else bool(v)
                        break

            # Pass through fengxiang and weather as strings
            for str_key in ['fengxiang', 'FENGXIANG']:
                if str_key.lower() in record and record[str_key.lower()] is not None:
                    entry['fengxiang'] = str(record[str_key.lower()])
                    break
            for str_key in ['weather', 'WEATHER']:
                if str_key.lower() in record and record[str_key.lower()] is not None:
                    entry['weather'] = str(record[str_key.lower()])
                    break

            data.append(entry)

        logger.info(f"从 Oracle 获取了 {len(data)} 条每日记录")
        return data

    except oracledb.Error as e:
        logger.error(f"Oracle 每日数据查询错误: {e}")
        return []


def upload_daily_to_data_service(data: List[Dict[str, Any]], tenant_id: str) -> bool:
    if not data:
        logger.warning("没有每日数据可上传")
        return False

    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{DATA_SERVICE_URL}/api/v1/daily/import",
                json=data,
            )

            if response.status_code in [200, 202]:
                result = response.json()
                logger.info(f"每日数据上传成功: {result.get('records', 0)} 条记录")
                return True
            else:
                logger.error(f"每日数据上传失败, 状态码: {response.status_code}, 响应: {response.text}")
                return False

    except httpx.ConnectError as e:
        logger.error(f"无法连接到 data-service: {DATA_SERVICE_URL}, 错误: {e}")
        return False
    except Exception as e:
        logger.error(f"每日数据上传错误: {e}")
        return False


def sync_daily_from_oracle(
    tenant_id: str = "oracle_tenant",
    days: int = 365
) -> Dict[str, Any]:
    logger.info(f"开始同步每日数据到租户: {tenant_id}")
    data = fetch_daily_data(tenant_id, days)
    if not data:
        return {"status": "no_data", "records": 0}
    success = upload_daily_to_data_service(data, tenant_id)
    return {
        "status": "success" if success else "failed",
        "records": len(data),
        "tenant_id": tenant_id
    }


# ============================================================================
# 同步主函数
# ============================================================================

def sync_from_oracle(
    query: str = None,
    table_name: str = "electricity_data",
    tenant_id: str = "oracle_tenant",
    hours: int = 168
) -> Dict[str, Any]:
    """
    执行完整的同步流程

    参数:
        query: SQL 查询
        table_name: 表名
        tenant_id: 目标租户
        hours: 查询时间范围

    返回:
        Dict: 同步结果
    """
    logger.info(f"开始同步数据到租户: {tenant_id}")

    # 第一步: 从 Oracle 查询数据
    data = fetch_electricity_data(query, table_name, tenant_id, hours)

    if not data:
        return {"status": "no_data", "records": 0}

    # 第二步: 上传到 data-service
    success = upload_to_data_service(data, tenant_id)

    return {
        "status": "success" if success else "failed",
        "records": len(data),
        "tenant_id": tenant_id
    }


# ============================================================================
# API 端点
# ============================================================================

@app.get("/health")
async def health_check():
    """
    健康检查端点

    返回:
        JSON: 服务状态
    """
    return {"status": "healthy", "service": "oracle-connector"}


@app.get("/holiday")
async def check_holiday(date: str = Query(..., description="日期字符串 (YYYY-MM-DD)")):
    """
    检查指定日期是否为节假日（查询 JN_HOLIDAY 表）
    参数:
        date: 日期字符串 (YYYY-MM-DD)
    返回:
        JSON: {"date": "YYYY-MM-DD", "is_holiday": 0/1}
    """
    try:
        from datetime import datetime
        check_date = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="日期格式错误，需要 YYYY-MM-DD")

    try:
        conn = get_oracle_connection()
        cursor = conn.cursor()

        # 查询 JN_HOLIDAY 表
        cursor.execute("""
            SELECT COUNT(*) as cnt
            FROM JN_HOLIDAY
            WHERE :check_date BETWEEN begin_date AND end_date
        """, {"check_date": check_date})

        result = cursor.fetchone()
        cnt = result[0] if result else 0

        cursor.close()
        conn.close()

        is_holiday = 1 if cnt > 0 else 0
        logger.info(f"节假日查询: {check_date}, 结果: {is_holiday}")

        return {"date": date, "is_holiday": is_holiday}

    except oracledb.Error as e:
        logger.error(f"Oracle 节假日查询错误: {e}")
        raise HTTPException(status_code=500, detail=f"Oracle 查询错误: {str(e)}")


@app.get("/test-oracle")
async def test_oracle():
    """
    测试 Oracle 数据库连接

    返回:
        JSON: 连接状态和服务器时间
    """
    try:
        conn = get_oracle_connection()
        cursor = conn.cursor()

        # 查询 Oracle 服务器时间
        cursor.execute("SELECT SYSDATE FROM DUAL")
        result = cursor.fetchone()

        cursor.close()
        conn.close()

        return {"status": "connected", "time": str(result[0])}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@app.post("/sync-daily")
async def trigger_daily_sync(
    tenant_id: str = "oracle_tenant",
    days: int = 365
):
    result = sync_daily_from_oracle(tenant_id, days)
    return result


@app.post("/sync")
async def trigger_sync(
    query: str = None,
    table_name: str = "electricity_data",
    tenant_id: str = "oracle_tenant",
    hours: int = 168
):
    """
    触发数据同步 (同步执行)

    参数:
        query: 自定义 SQL 查询 (可选)
        table_name: 表名 (默认: electricity_data)
        tenant_id: 目标租户 ID (默认: oracle_tenant)
        hours: 查询最近多少小时 (默认: 168 = 7天)

    返回:
        JSON: 同步结果
    """
    result = sync_from_oracle(query, table_name, tenant_id, hours)
    return result


@app.get("/sync")
async def get_sync_status():
    """
    获取同步服务状态

    返回:
        JSON: 服务状态
    """
    return {"status": "ready", "service": "oracle-connector"}


@app.get("/daily-features")
async def get_daily_features(
    start_date: str = None,
    end_date: str = None
):
    """
    获取未来日期的预测特征（节假日、补班、天气）
    数据来源: DAY_PREDICTED_FEATURE_DATA 表

    参数:
        start_date: 开始日期 YYYY-MM-DD (默认: 今天)
        end_date: 结束日期 YYYY-MM-DD (默认: 7天内)

    返回:
        JSON: [{date, is_holiday, is_overday, qiwen_h, qiwen_l, xiangdushidu, fengxiang, weather}, ...]
    """
    try:
        conn = get_oracle_connection()
        cursor = conn.cursor()

        from datetime import datetime, timedelta
        today = datetime.now().date()

        if start_date:
            sd = datetime.strptime(start_date, "%Y-%m-%d").date()
        else:
            sd = today

        if end_date:
            ed = datetime.strptime(end_date, "%Y-%m-%d").date()
        else:
            ed = today + timedelta(days=7)

        query = """
            SELECT timestamp, is_holiday, is_overday, qiwen_h, qiwen_l,
                   xiangduishidu, fengxiang, weather
            FROM DAY_PREDICTED_FEATURE_DATA
            WHERE timestamp >= :sd AND timestamp <= :ed
            ORDER BY timestamp ASC
        """
        cursor.execute(query, {"sd": sd, "ed": ed + timedelta(days=1)})
        rows = cursor.fetchall()
        cursor.close()
        conn.close()

        results = []
        for row in rows:
            ts, is_holi, is_over, qh, ql, xsd, fx, weather = row
            results.append({
                "date": ts.strftime("%Y-%m-%d") if hasattr(ts, 'strftime') else str(ts)[:10],
                "is_holiday": bool(is_holi) if is_holi is not None else False,
                "is_overday": bool(is_over) if is_over is not None else False,
                "qiwen_h": float(qh) if qh is not None else None,
                "qiwen_l": float(ql) if ql is not None else None,
                "xiangdushidu": float(xsd) if xsd is not None else None,
                "fengxiang": fx,
                "weather": weather,
            })

        return {"status": "success", "features": results}

    except Exception as e:
        logger.error(f"获取预测特征错误: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============================================================================
# 主入口
# ============================================================================

if __name__ == "__main__":
    import uvicorn
    # 启动 FastAPI 服务
    uvicorn.run(app, host="0.0.0.0", port=8010)