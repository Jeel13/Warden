# Development image for the fictional MerchantHub upstream. Not a production image.
FROM python:3.12-slim
ARG WITH_DEV=false
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$WITH_DEV" = "true" ]; then pip install --no-cache-dir -r requirements-dev.txt; fi
COPY . .
RUN useradd --system --no-create-home hub && chown -R hub /srv
USER hub
EXPOSE 9000
CMD ["uvicorn", "--factory", "merchant_hub.main:create_app", "--host", "0.0.0.0", "--port", "9000", "--no-access-log"]
