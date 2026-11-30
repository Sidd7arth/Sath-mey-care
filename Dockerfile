FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    APP_ENV=production AUTH_MODE=supabase MEDICINE_SEARCH_PROVIDER=abdm \
    PYTHONPATH=/opt/caresaar/client
WORKDIR /opt/caresaar
COPY backend/ /build/backend/
RUN python -m pip install --no-cache-dir /build/backend && rm -r /build/backend
COPY client/caresaar/ client/caresaar/
RUN groupadd --gid 10001 caresaar && useradd --uid 10001 --gid caresaar --no-create-home caresaar \
    && install -d -m 0700 -o caresaar -g caresaar /opt/caresaar/.caresaar_data
USER caresaar
EXPOSE 3000
CMD ["python", "-m", "uvicorn", "caresaar.web:app", "--host", "0.0.0.0", "--port", "3000", "--no-access-log"]
