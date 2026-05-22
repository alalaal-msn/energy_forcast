import pytest
import requests
from datetime import datetime


BASE_URL = "http://localhost:8001"


class TestDataServiceHealth:
    def test_health_endpoint(self):
        response = requests.get(f"{BASE_URL}/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "data-service"


class TestTenant:
    def test_create_tenant(self, test_tenant_id):
        response = requests.post(
            f"{BASE_URL}/api/v1/tenants",
            json={
                "id": test_tenant_id,
                "name": "测试公司",
                "industry": "制造业"
            }
        )
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == test_tenant_id
        assert data["name"] == "测试公司"

    def test_get_tenant(self, test_tenant_id):
        # 先创建
        requests.post(
            f"{BASE_URL}/api/v1/tenants",
            json={"id": test_tenant_id, "name": "测试", "industry": "制造"}
        )
        
        # 获取
        response = requests.get(f"{BASE_URL}/api/v1/tenants/{test_tenant_id}")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == test_tenant_id

    def test_get_nonexistent_tenant(self):
        response = requests.get(f"{BASE_URL}/api/v1/tenants/nonexistent")
        assert response.status_code == 404

    def test_list_tenants(self, test_tenant_id):
        # 确保有租户
        requests.post(
            f"{BASE_URL}/api/v1/tenants",
            json={"id": test_tenant_id, "name": "列表测试", "industry": "制造"}
        )
        
        response = requests.get(f"{BASE_URL}/api/v1/tenants")
        assert response.status_code == 200
        assert isinstance(response.json(), list)


class TestElectricityData:
    def test_ingest_electricity_data(self, test_tenant_id):
        # 先创建租户
        requests.post(
            f"{BASE_URL}/api/v1/tenants",
            json={"id": test_tenant_id, "name": "用电测试", "industry": "制造"}
        )
        
        # 上传用电数据
        data = []
        base = datetime.now() - timedelta(days=3)
        for i in range(72):
            ts = base + timedelta(hours=i)
            data.append({
                "tenant_id": test_tenant_id,
                "timestamp": ts.isoformat(),
                "load_kw": 100.0 + i,
                "temperature": 20.0,
                "humidity": 50.0,
                "is_holiday": False
            })
        
        response = requests.post(
            f"{BASE_URL}/api/v1/electricity",
            json=data
        )
        assert response.status_code == 200
        assert response.json()["status"] == "accepted"

    def test_get_electricity_data(self, test_tenant_id):
        response = requests.get(
            f"{BASE_URL}/api/v1/electricity/{test_tenant_id}",
            params={"limit": 10}
        )
        assert response.status_code == 200
        assert isinstance(response.json(), list)


from datetime import timedelta
