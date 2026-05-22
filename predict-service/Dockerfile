FROM python:3.9-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r requirements.txt

COPY . .

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8003"]

# 修复 libgomp 问题 - 添加软链接
RUN ln -s /usr/lib/x86_64-linux-gnu/libgomp.so.1 /usr/local/lib/libgomp.so.1 || true
