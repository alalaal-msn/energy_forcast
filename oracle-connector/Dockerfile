FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends wget unzip && \
    cd /tmp && \
    wget -q https://download.oracle.com/otn_software/linux/instantclient/2121000/instantclient-basiclite-linux.x64-21.21.0.0.0dbru.zip && \
    unzip -o instantclient-basiclite-linux.x64-21.21.0.0.0dbru.zip && \
    mv instantclient_21_21 /opt/oracle && \
    rm -f instantclient-basiclite-linux.x64-21.21.0.0.0dbru.zip && \
    rm -rf /var/lib/apt/lists/*

RUN (apt-get update && apt-get install -y libaio1t64 || true) && \
    if [ -f /usr/lib/x86_64-linux-gnu/libaio.so.1t64 ] && [ ! -f /usr/lib/x86_64-linux-gnu/libaio.so.1 ]; then \
        ln -s /usr/lib/x86_64-linux-gnu/libaio.so.1t64 /usr/lib/x86_64-linux-gnu/libaio.so.1; \
    fi

ENV LD_LIBRARY_PATH=/opt/oracle
ENV TNS_ADMIN=/opt/oracle

WORKDIR /app

COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r requirements.txt

COPY . .

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8010"]