FROM python:3.12-slim
WORKDIR /app
COPY identity.py server.py bridge_store.py guest.py guest-admin.py discord_api.py ./
COPY public ./public
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 3010
CMD ["python3","server.py"]
