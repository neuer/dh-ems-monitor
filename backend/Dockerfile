FROM python:3.12-slim@sha256:57cd7c3a7a273101a6485ba99423ee568157882804b1124b4dd04266317710de

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.lock ./requirements.lock
RUN python -m pip install \
    --disable-pip-version-check \
    --no-cache-dir \
    -r requirements.lock \
    && groupadd --gid 10001 dcm \
    && useradd \
       --uid 10001 \
       --gid 10001 \
       --no-create-home \
       --shell /usr/sbin/nologin \
       dcm \
    && install -d -o 10001 -g 10001 -m 0750 \
       /var/lib/dcm /var/lib/dcm/exports

COPY --chown=10001:10001 app ./app

USER 10001:10001
