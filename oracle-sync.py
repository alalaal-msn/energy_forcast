#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Oracle 数据同步脚本 (CLI 版)

功能：
  - 从 Oracle 数据库查询电力数据
  - 自动将数据同步到 data-service
  - 支持命令行参数配置

使用前提：
  1. 需要安装: pip install oracledb --break-system-packages
  2. Thick mode 需要 Oracle Instant Client
  3. data-service 需要正在运行

使用示例：
  # 基本用法 (查询最近 168 小时的 ELECTRICITY_DATA 表)
  python oracle-sync.py

  # 指定表名和租户
  python oracle-sync.py --table ELECTRICITY_DATA --tenant my_tenant

  # 指定查询范围 (最近 24 小时, 最多 1000 条)
  python oracle-sync.py --hours 24 --limit 1000
"""

import os
import sys
import argparse
from datetime import datetime
from typing import List, Dict, Any
import oracledb
import httpx


# ============================================================================
# 配置
# ============================================================================

# Oracle 连接配置
ORACLE_CONFIG = {
    'host': '192.168.1.102',          # Oracle 服务器地址
    'port': 1521,                     # Oracle 端口
    'sid': 'orcl',                    # Oracle SID
    'user': 'qx',                     # Oracle 用户名
    'password': '111111'              # Oracle 密码
}

# data-service 地址
DATA_SERVICE_URL = 'http://localhost:8001'


# ============================================================================
# Oracle 连接
# ============================================================================

def get_oracle_connection() -> oracledb.Connection:
    """
    创建 Oracle 数据库连接 (Thin mode)

    注意: Thin mode 不支持老版本 Oracle 数据库
    如果连接失败，需要使用 Thick mode (见 oracle-connector/sync.py)

    返回:
        oracledb.Connection: Oracle 连接对象
    """
    dsn = oracledb.makedsn(
        ORACLE_CONFIG['host'],
        ORACLE_CONFIG['port'],
        ORACLE_CONFIG['sid']
    )
    return oracledb.connect(
        user=ORACLE_CONFIG['user'],
        password=ORACLE_CONFIG['password'],
        dsn=dsn
    )


# ============================================================================
# 表结构查询
# ============================================================================

def get_table_columns(table_name: str) -> List[str]:
    """
    获取 Oracle 表的列名

    参数:
        table_name: 表名 (大小写敏感)

    返回:
        List[str]: 列名列表
    """
    conn = get_oracle_connection()
    cursor = conn.cursor()

    # 查询 user_tab_columns 获取指定表的所有列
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


# ============================================================================
# 数据查询
# ============================================================================

def fetch_data(table_name: str, hours: int = 168, limit: int = 10000) -> List[Dict[str, Any]]:
    """
    从 Oracle 表查询电力数据

    参数:
        table_name: 表名
        hours: 查询最近多少小时的数据 (默认 168 = 7 天)
        limit: 最大返回记录数 (默认 10000)

    返回:
        List[Dict]: 数据字典列表
    """
    conn = get_oracle_connection()
    cursor = conn.cursor()

    # 构建查询: 获取最近 hours 小时的最新数据
    # 使用 SYSDATE - hours/24 计算起始时间
    query = f"""
        SELECT * FROM (
            SELECT * FROM {table_name}
            WHERE timestamp >= SYSDATE - {hours}/24
            ORDER BY timestamp DESC
        ) WHERE ROWNUM <= {limit}
    """

    cursor.execute(query)
    # 获取列名 (转换为小写)
    columns = [col[0].lower() for col in cursor.description]
    rows = cursor.fetchall()

    cursor.close()
    conn.close()

    # 转换为字典列表
    data = []
    for row in rows:
        record = dict(zip(columns, row))

        # 转换 timestamp 为 ISO 格式字符串
        if isinstance(record.get('timestamp'), datetime):
            record['timestamp'] = record['timestamp'].isoformat()

        # 确保 load_kw 字段存在
        if 'load_kw' not in record:
            record['load_kw'] = 0

        # 转换 is_holiday 为布尔值
        record['is_holiday'] = bool(record.get('is_holiday', 0))

        data.append(record)

    return data


# ============================================================================
# 数据上传
# ============================================================================

def upload_to_platform(data: List[Dict[str, Any]], tenant_id: str) -> bool:
    """
    将数据上传到 data-service

    参数:
        data: 要上传的数据
        tenant_id: 目标租户 ID

    返回:
        bool: 是否上传成功
    """
    try:
        # 为每条记录添加 tenant_id
        for record in data:
            record['tenant_id'] = tenant_id

        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{DATA_SERVICE_URL}/api/v1/electricity",
                json=data
            )

            if response.status_code == 200:
                result = response.json()
                print(f"✓ 上传成功: {result.get('records', 0)} 条记录")
                return True
            else:
                print(f"✗ 上传失败, HTTP状态码: {response.status_code}")
                return False
    except Exception as e:
        print(f"✗ 上传错误: {e}")
        return False


# ============================================================================
# 主函数
# ============================================================================

def main():
    """命令行入口"""
    # 创建参数解析器
    parser = argparse.ArgumentParser(
        description='Oracle 数据同步到 data-service',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
示例:
  python oracle-sync.py --table ELECTRICITY_DATA --tenant my_tenant
  python oracle-sync.py --hours 24 --limit 1000 --tenant test
        '''
    )
    parser.add_argument('--table', default='ELECTRICITY_DATA',
                      help='要同步的表名 (默认: ELECTRICITY_DATA)')
    parser.add_argument('--tenant', default='oracle_qx',
                      help='目标租户ID (默认: oracle_qx)')
    parser.add_argument('--hours', type=int, default=168,
                      help='同步最近N小时的数据 (默认: 168)')
    parser.add_argument('--limit', type=int, default=10000,
                      help='最大记录数 (默认: 10000)')

    # 解析命令行参数
    args = parser.parse_args()

    print(f"=== Oracle 数据同步 ===")
    print(f"表名: {args.table}")
    print(f"租户: {args.tenant}")
    print(f"范围: 最近 {args.hours} 小时, 最多 {args.limit} 条")
    print()

    # 第一步: 获取表结构
    print("正在获取表结构...")
    try:
        columns = get_table_columns(args.table)
        print(f"列: {', '.join(columns)}")
    except Exception as e:
        print(f"✗ 获取表结构失败: {e}")
        return

    # 第二步: 获取数据
    print("正在查询数据...")
    try:
        data = fetch_data(args.table, args.hours, args.limit)
        print(f"查询到 {len(data)} 条记录")
    except Exception as e:
        print(f"✗ 查询数据失败: {e}")
        return

    if not data:
        print("没有数据")
        return

    # 显示第一条数据示例
    print("\n数据示例 (第一条):")
    for k, v in data[0].items():
        print(f"  {k}: {v}")

    # 第三步: 上传到 data-service
    print("\n正在上传到 data-service...")
    success = upload_to_platform(data, args.tenant)

    if success:
        print("\n✓ 同步完成!")
    else:
        print("\n✗ 同步失败")


if __name__ == '__main__':
    main()