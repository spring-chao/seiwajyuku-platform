FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt && pip check
COPY *.py service_knowledge.json ./wecom_bot/
USER 65534:65534
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=4s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health/live', timeout=2)"]
CMD ["python", "-m", "wecom_bot.cloud"]
