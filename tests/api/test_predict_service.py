import pytest
import requests
from datetime import datetime, timedelta


BASE_URL = "http://localhost:8003"


class TestPredictServiceHealth:
    def test_health_endpoint(self):
        response = requests.get(f"{BASE_URL}/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "predict-service"


class TestPrediction:
    def test_create_prediction(self, test_tenant_id):
        # 该测试假设模型已经训练好
        target_date = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')
        
        response = requests.post(
            f"{BASE_URL}/api/v1/predict",
            json={
                "tenant_id": test_tenant_id,
                "target_date": target_date,
                "model_type": "lightgbm"
            }
        )
        
        if response.status_code == 200:
            data = response.json()
            assert "predicted_load" in data
            assert "confidence_lower" in data
            assert "confidence_upper" in data
        elif response.status_code == 404:
            pytest.skip("Model not trained yet")

    def test_get_prediction_history(self, test_tenant_id):
        end_date = datetime.now().isoformat()[:10]
        start_date = (datetime.now() - timedelta(days=7)).isoformat()[:10]
        
        response = requests.get(
            f"{BASE_URL}/api/v1/predict/history",
            params={
                "tenant_id": test_tenant_id,
                "start_date": start_date,
                "end_date": end_date,
                "limit": 10
            }
        )
        assert response.status_code == 200
        assert isinstance(response.json(), list)

    def test_prediction_no_model(self):
        response = requests.post(
            f"{BASE_URL}/api/v1/predict",
            json={
                "tenant_id": "nonexistent_tenant",
                "target_date": "2026-04-25",
                "model_type": "lightgbm"
            }
        )
        assert response.status_code == 404