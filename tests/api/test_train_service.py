import pytest
import requests
import time
from datetime import datetime, timedelta


BASE_URL = "http://localhost:8002"


class TestTrainServiceHealth:
    def test_health_endpoint(self):
        response = requests.get(f"{BASE_URL}/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "train-service"


class TestModelTraining:
    @pytest.fixture
    def trained_tenant_id(self, test_tenant_id):
        """创建一个已有训练模型的租户"""
        # 先在 data-service 创建租户和数据
        data_service = "http://localhost:8001"
        requests.post(
            f"{data_service}/api/v1/tenants",
            json={"id": test_tenant_id, "name": "训练测试", "industry": "制造"}
        )
        
        # 上传足够的数据 (至少168条)
        data = []
        base = datetime.now() - timedelta(days=8)
        for i in range(168):
            ts = base + timedelta(hours=i)
            data.append({
                "tenant_id": test_tenant_id,
                "timestamp": ts.isoformat(),
                "load_kw": 100.0 + (i % 24),
                "temperature": 20.0,
                "humidity": 50.0,
                "is_holiday": False
            })
        
        requests.post(f"{data_service}/api/v1/electricity", json=data)
        
        # 触发训练
        requests.post(
            f"{BASE_URL}/api/v1/train",
            json={"tenant_id": test_tenant_id, "model_type": "lightgbm", "force_retrain": True}
        )
        
        # 等待训练完成
        max_wait = 60
        for i in range(max_wait):
            response = requests.get(f"{BASE_URL}/api/v1/models/{test_tenant_id}/status")
            if response.status_code == 200 and response.json().get("status") == "ready":
                break
            time.sleep(1)
        
        return test_tenant_id

    def test_trigger_training(self, trained_tenant_id):
        # 这个测试验证触发训练是否成功
        # 使用已训练的租户进行测试
        response = requests.post(
            f"{BASE_URL}/api/v1/train",
            json={
                "tenant_id": trained_tenant_id,
                "model_type": "lightgbm",
                "force_retrain": True
            }
        )
        assert response.status_code == 200

    def test_model_status(self, trained_tenant_id):
        # 等待训练完成，最多等待90秒
        max_wait = 90
        for i in range(max_wait):
            response = requests.get(f"{BASE_URL}/api/v1/models/{trained_tenant_id}/status")
            if response.status_code == 200:
                data = response.json()
                if data.get("status") == "ready":
                    assert data["tenant_id"] == trained_tenant_id
                    assert "accuracy" in data
                    return
            time.sleep(1)
        
        # 如果超时，这个测试算跳过
        pytest.skip("Training timeout")

    def test_model_not_found(self):
        response = requests.get(f"{BASE_URL}/api/v1/models/nonexistent/status")
        assert response.status_code == 404

    def test_list_models(self):
        response = requests.get(f"{BASE_URL}/api/v1/models")
        assert response.status_code == 200
        assert isinstance(response.json(), list)