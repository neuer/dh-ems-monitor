FROM python:3.12-slim@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.lock ./requirements.lock
RUN python -m pip install \
    --disable-pip-version-check \
    --no-cache-dir \
    -r requirements.lock \
    && useradd --create-home --uid 10001 --shell /usr/sbin/nologin dcm

COPY . .
RUN chown -R dcm:dcm /app

USER 10001:10001

EXPOSE 9000

CMD ["python", "-m", "mock_ems"]
