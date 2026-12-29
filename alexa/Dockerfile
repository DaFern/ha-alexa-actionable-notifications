FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/lambda
WORKDIR /app
COPY lambda/requirements.txt lambda/requirements.txt
COPY requirements-app.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements-app.txt \
    && python -m pip check
COPY lambda/ lambda/
COPY interactionModels/custom/en-GB.json interactionModels/custom/en-GB.json
COPY app/ app/
RUN python app/model_release.py
EXPOSE 8099 8590
CMD ["python", "app/server.py"]
