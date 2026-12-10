FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /srv
COPY nightwatch/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY nightwatch/app ./app
# exactly ONE worker: all night state lives in this process's memory
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --workers 1 --log-level info"]
