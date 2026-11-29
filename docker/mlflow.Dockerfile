# MLflow tracking server with S3 support, serving artifacts through itself
# (--artifacts-destination), so clients need no S3 credentials.
FROM python:3.12-slim
RUN pip install --no-cache-dir "mlflow==3.18.0" "boto3>=1.34"
COPY docker/mlflow-start.sh /usr/local/bin/mlflow-start
ENTRYPOINT ["sh", "/usr/local/bin/mlflow-start"]
