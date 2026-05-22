import os
from datetime import datetime, timedelta
from airflow import DAG
from airflow.operators.python import PythonOperator
from airflow.operators.postgres_operator import PostgresOperator
import httpx
import structlog

logger = structlog.get_logger()

ORACLE_CONNECTOR_URL = os.getenv("ORACLE_CONNECTOR_URL", "http://host.docker.internal:8010")

default_args = {
    'owner': 'airflow',
    'depends_on_past': False,
    'start_date': datetime(2024, 1, 1),
    'email_on_failure': False,
    'email_on_retry': False,
    'retries': 2,
    'retry_delay': timedelta(minutes=5),
}


def get_all_tenants(**context):
    with httpx.Client() as client:
        response = client.get("http://api-gateway:8000/api/v1/tenants")
        if response.status_code == 200:
            tenants = response.json()
            context['ti'].xcom_push(key='tenants', value=tenants)
            return tenants
        return []


def trigger_training(tenant_id: str, model_type: str = "lightgbm", **context):
    with httpx.Client() as client:
        response = client.post(
            "http://train-service:8002/api/v1/train",
            json={
                "tenant_id": tenant_id,
                "model_type": model_type,
                "force_retrain": True
            },
            timeout=60.0
        )
        logger.info(f"Triggered training for tenant {tenant_id}", status=response.status_code)
        return response.json()


def wait_for_training(tenant_id: str, timeout: int = 1800, **context):
    import time
    start_time = time.time()

    while time.time() - start_time < timeout:
        with httpx.Client() as client:
            response = client.get(
                f"http://train-service:8002/api/v1/models/{tenant_id}/status"
            )
            if response.status_code == 200:
                status = response.json()
                if status.get('status') == 'ready':
                    logger.info(f"Training completed for tenant {tenant_id}")
                    return True
        time.sleep(30)

    logger.warning(f"Training timeout for tenant {tenant_id}")
    return False


def generate_daily_predictions(tenant_id: str, **context):
    from datetime import datetime, timedelta

    target_date = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')

    with httpx.Client() as client:
        response = client.post(
            "http://predict-service:8003/api/v1/predict",
            json={
                "tenant_id": tenant_id,
                "target_date": target_date,
                "model_type": "lightgbm"
            },
            timeout=30.0
        )
        logger.info(f"Generated prediction for tenant {tenant_id}", status=response.status_code)
        return response.json()


def sync_all_tenants_data(**context):
    tenants = context['ti'].xcom_pull(key='tenants', task_ids='get_all_tenants')
    if not tenants:
        logger.warning("No tenants found for sync")
        return
    for tenant in tenants:
        try:
            with httpx.Client(timeout=120.0) as client:
                response = client.post(
                    f"{ORACLE_CONNECTOR_URL}/sync",
                    params={"tenant_id": tenant['id'], "hours": 48}
                )
                logger.info(f"Data synced for {tenant['id']}", status=response.status_code)
        except Exception as e:
            logger.error(f"Failed to sync data for {tenant['id']}: {e}")


def trigger_all_training(**context):
    tenants = context['ti'].xcom_pull(key='tenants', task_ids='get_all_tenants')

    if not tenants:
        logger.warning("No tenants found")
        return

    for tenant in tenants:
        trigger_training(tenant['id'], model_type='lightgbm')


dag = DAG(
    'daily_model_training',
    default_args=default_args,
    description='Daily model retraining for all tenants',
    schedule_interval='0 2 * * *',
    catchup=False,
    tags=['ml', 'training'],
)

get_tenants = PythonOperator(
    task_id='get_all_tenants',
    python_callable=get_all_tenants,
    provide_context=True,
    dag=dag,
)

sync_data = PythonOperator(
    task_id='sync_all_tenants_data',
    python_callable=sync_all_tenants_data,
    provide_context=True,
    dag=dag,
)

train_models = PythonOperator(
    task_id='trigger_all_training',
    python_callable=trigger_all_training,
    provide_context=True,
    dag=dag,
)

generate_predictions = PythonOperator(
    task_id='generate_predictions',
    python_callable=lambda **context: [
        generate_daily_predictions(t['id'])
        for t in context['ti'].xcom_pull(key='tenants', task_ids='get_all_tenants') or []
    ],
    provide_context=True,
    dag=dag,
)

get_tenants >> sync_data >> train_models >> generate_predictions
