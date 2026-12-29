# Spark runs in Linux. This image has Java 17 and PySpark, nothing else.
#   docker build -t mandimind-spark spark
#   docker run --rm -v "${PWD}:/work" -w /work mandimind-spark python spark/compact_lake.py --src lake --dst lake_curated
FROM python:3.12-slim-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends openjdk-17-jre-headless \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir pyspark==4.0.5
