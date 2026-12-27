FROM python:3.12-slim
WORKDIR /app
COPY worker.py bridge_store.py ./
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python3","worker.py"]
