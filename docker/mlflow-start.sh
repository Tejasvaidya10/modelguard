#!/bin/sh
# Create the artifact bucket (idempotent), then run the MLflow server.
set -eu
python - <<'PY'
import os
import boto3
import botocore.exceptions

s3 = boto3.client("s3", endpoint_url=os.environ["MLFLOW_S3_ENDPOINT_URL"])
try:
    s3.create_bucket(Bucket="mlflow")
except botocore.exceptions.ClientError as e:
    if e.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
        raise
PY
mkdir -p /mlflow
exec mlflow server \
  --host 0.0.0.0 --port 5000 \
  --backend-store-uri sqlite:////mlflow/mlflow.db \
  --artifacts-destination s3://mlflow
