#!/usr/bin/env python3
"""
使用 cx_Oracle (需要 Oracle Instant Client) 连接 Oracle 数据库
"""

import os
import sys
import argparse
from datetime import datetime
from typing import List, Dict
import cx_Oracle
import httpx

ORACLE_CONFIG = {
    'host': '192.168.1.102',
    'port': 1521,
    'sid': 'orcl',
    'user': 'qx',
    'password': '111111'
}

DATA_SERVICE_URL = 'http://localhost:8001'

# 设置 Oracle 客户端路径
os.environ['TNS_ADMIN'] = '/opt/oracle'


def get_oracle_connection():
    dsn = cx_Oracle.makedsn(
        ORACLE_CONFIG['host'],
        ORACLE_CONFIG['port'],
        ORACLE_CONFIG['sid']
    )
    return cx_Oracle.connect(
        ORACLE_CONFIG['user'],
        ORACLE_CONFIG['password'],
        dsn
    )


def get_table_columns(table_name: str) -> List[str]:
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


def fetch_data(table_name: str, hours: int = 168, limit: int = 10000) -> List[Dict]:
    conn = get_oracle_connection()
    cursor = conn.cursor()
    
    query = f"""
        SELECT * FROM (
            SELECT * FROM {table_name}
            WHERE timestamp >= SYSDATE - {hours}/24
            ORDER BY timestamp DESC
        ) WHERE ROWNUM <= {limit}
    """
    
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
        
        if 'load_kw' not in record:
            record['load_kw'] = 0
        
        record['is_holiday'] = bool(record.get('is_holiday', 0))
        
        data.append(record)
    
    return data


def upload_to_platform(data: List[Dict], tenant_id: str) -> bool:
    try:
        with httpx.Client(timeout=60.0) as client:
            response = client.post(
                f"{DATA_SERVICE_URL}/api/v1/electricity",
                json=data
            )
            
            if response.status_code == 200:
                result = response.json()
                print(f"✓ 上传成功: {result.get('records', 0)} 条记录")
                return True
    except Exception as e:
        print(f"✗ 上传错误: {e}")
    
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--table', default='ELECTRICITY_DATA')
    parser.add_argument('--tenant', default='oracle_qx')
    parser.add_argument('--hours', type=int, default=24)
    parser.add_argument('--limit', type=int, default=10000)
    
    args = parser.parse_args()
    
    print(f"=== Oracle 数据同步 ===")
    print(f"表: {args.table}, 租户: {args.tenant}")
    
    try:
        columns = get_table_columns(args.table)
        print(f"列: {', '.join(columns)}")
    except Exception as e:
        print(f"✗ 获取失败: {e}")
        return
    
    try:
        data = fetch_data(args.table, args.hours, args.limit)
        print(f"获取 {len(data)} 条")
    except Exception as e:
        print(f"✗ 获取数据失败: {e}")
        return
    
    if not data:
        print("无数据")
        return
    
    print("\n数据示例:", data[0])
    
    success = upload_to_platform(data, args.tenant)
    print("\n✓ 完成!" if success else "\n✗ 失败")


if __name__ == '__main__':
    main()