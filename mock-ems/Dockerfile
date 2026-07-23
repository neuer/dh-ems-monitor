FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY . .

EXPOSE 9000

CMD ["python", "-m", "http.server", "9000", "--bind", "0.0.0.0"]
