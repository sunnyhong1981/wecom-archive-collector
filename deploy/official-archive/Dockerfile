FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates libcurl4 libstdc++6 libssl3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY deploy/official-archive/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY archive_collector /app/archive_collector
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 LD_LIBRARY_PATH=/opt/wecom-sdk
USER 10001:10001
ENTRYPOINT ["python", "-m", "archive_collector"]
