FROM python:3.15-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b
WORKDIR /app
COPY requirements.txt .
RUN apk add --no-cache tzdata && pip install --no-cache-dir -r requirements.txt
COPY . .
ENV MEAD_DB=/data/mead.db
USER 1000:1000
EXPOSE 8770
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8770"]
