import pytest
import os
import time
import subprocess
import requests
from typing import Generator


@pytest.fixture(scope="session")
def docker_services() -> Generator[dict, None, None]:
    """启动 Docker Compose 服务，只在测试会话开始时启动一次"""
    compose_dir = "/home/alan/code/energy_forecast_system"
    
    # 清理并启动服务
    subprocess.run(["docker", "compose", "down"], cwd=compose_dir, capture_output=True)
    subprocess.run(["docker", "compose", "up", "-d"], cwd=compose_dir, capture_output=True)
    
    # 等待服务就绪
    services = {
        "api-gateway": "http://localhost:8000/health",
        "data-service": "http://localhost:8001/health",
        "train-service": "http://localhost:8002/health",
        "predict-service": "http://localhost:8003/health",
    }
    
    max_wait = 60
    for name, url in services.items():
        for i in range(max_wait):
            try:
                r = requests.get(url, timeout=2)
                if r.status_code == 200:
                    print(f"✓ {name} ready")
                    break
            except:
                pass
            time.sleep(1)
    
    yield services
    
    # 测试完成后不清理，保持服务运行
    # subprocess.run(["docker", "compose", "down"], cwd=compose_dir, capture_output=True)


@pytest.fixture
def test_tenant_id() -> str:
    return "test_tenant_" + str(int(time.time()))


@pytest.fixture
def sample_electricity_data() -> list:
    import datetime
    data = []
    base = datetime.datetime.now() - datetime.timedelta(days=7)
    for i in range(168):
        ts = base + datetime.timedelta(hours=i)
        hour = ts.hour
        data.append({
            "tenant_id": "test_tenant_temp",
            "timestamp": ts.isoformat(),
            "load_kw": 100 + 50 * (1 if 8 <= hour <= 18 else 0),
            "temperature": 20.0,
            "humidity": 50.0,
            "is_holiday": False
        })
    return data