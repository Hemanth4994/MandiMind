# Athena reads the Parquet lake in S3 with SQL. Glue holds the table definitions (the "catalog").
#
#   weather_raw      the raw lake  s3://<bucket>/lake/weather_hourly/year=YYYY/city=slug/data.parquet
#                    partitions: year, city. New partitions are added with MSCK REPAIR TABLE.
#   weather_curated  the Spark output  s3://<bucket>/lake_curated/weather_hourly/year=YYYY/part-....parquet
#                    partition: year. `city` is a normal column here. Partition projection finds the year folders,
#                    so nothing has to be repaired.
#   weather_recent   the daily top-up  s3://<bucket>/lake_recent/weather_hourly/obs_date=YYYY-MM-DD/data.parquet
#                    partition: obs_date (a day, as text). `city` is a normal column. Projection finds the day folders.
#
# The column list below must match the Parquet files. tests/test_athena_schema.py checks that.

locals {
  weather_columns = [
    { name = "ts", type = "timestamp" },
    { name = "temperature_2m", type = "double" },
    { name = "relative_humidity_2m", type = "double" },
    { name = "precipitation", type = "double" },
    { name = "surface_pressure", type = "double" },
    { name = "cloud_cover", type = "double" },
    { name = "wind_speed_10m", type = "double" },
  ]

  parquet_input_format  = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
  parquet_output_format = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"
  parquet_serde         = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
}

resource "aws_glue_catalog_database" "lake" {
  name        = "mandimind"
  description = "MandiMind weather lake"
}

# A workgroup keeps the query results in our bucket and stops any query that scans more than 1 GB.
# The whole lake is about 110 MB, so the limit never gets in the way, and a mistake stays cheap.
#
# enforce_workgroup_configuration is false on purpose. When a workgroup forces the results location, dbt-athena
# leaves out `external_location` and Athena writes the dbt tables under athena-results/tables/. The lifecycle rule
# in main.tf deletes that prefix after 7 days, so the tables would lose their data. With false, dbt writes its tables
# to s3://<bucket>/dbt/ and only the query result files go to athena-results/ (the workgroup location is the default).
resource "aws_athena_workgroup" "lake" {
  name          = "mandimind"
  force_destroy = true

  configuration {
    enforce_workgroup_configuration    = false
    publish_cloudwatch_metrics_enabled = false
    bytes_scanned_cutoff_per_query     = 1073741824

    result_configuration {
      output_location = "s3://${aws_s3_bucket.lake.bucket}/athena-results/"

      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}

resource "aws_glue_catalog_table" "weather_raw" {
  database_name = aws_glue_catalog_database.lake.name
  name          = "weather_raw"
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    EXTERNAL       = "TRUE"
    classification = "parquet"
  }

  partition_keys {
    name = "year"
    type = "int"
  }

  partition_keys {
    name = "city"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.lake.bucket}/lake/weather_hourly/"
    input_format  = local.parquet_input_format
    output_format = local.parquet_output_format

    ser_de_info {
      serialization_library = local.parquet_serde
    }

    dynamic "columns" {
      for_each = local.weather_columns
      content {
        name = columns.value.name
        type = columns.value.type
      }
    }
  }
}

resource "aws_glue_catalog_table" "weather_curated" {
  database_name = aws_glue_catalog_database.lake.name
  name          = "weather_curated"
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    EXTERNAL                    = "TRUE"
    classification              = "parquet"
    "projection.enabled"        = "true"
    "projection.year.type"      = "integer"
    "projection.year.range"     = "2015,2035"
    "storage.location.template" = "s3://${aws_s3_bucket.lake.bucket}/lake_curated/weather_hourly/year=$${year}/"
  }

  partition_keys {
    name = "year"
    type = "int"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.lake.bucket}/lake_curated/weather_hourly/"
    input_format  = local.parquet_input_format
    output_format = local.parquet_output_format

    ser_de_info {
      serialization_library = local.parquet_serde
    }

    dynamic "columns" {
      for_each = local.weather_columns
      content {
        name = columns.value.name
        type = columns.value.type
      }
    }

    columns {
      name = "city"
      type = "string"
    }
  }
}

# The newest days, written every day by the Lambda function in topup.tf (pipelines/topup.py).
# obs_date is the local day of the rows. It is in the folder name, not in the file.
# The range starts on 2026-01-01 and ends at NOW. A day without a file simply gives no rows.
resource "aws_glue_catalog_table" "weather_recent" {
  database_name = aws_glue_catalog_database.lake.name
  name          = "weather_recent"
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    EXTERNAL                            = "TRUE"
    classification                      = "parquet"
    "projection.enabled"                = "true"
    "projection.obs_date.type"          = "date"
    "projection.obs_date.format"        = "yyyy-MM-dd"
    "projection.obs_date.range"         = "2026-01-01,NOW"
    "projection.obs_date.interval"      = "1"
    "projection.obs_date.interval.unit" = "DAYS"
    "storage.location.template"         = "s3://${aws_s3_bucket.lake.bucket}/lake_recent/weather_hourly/obs_date=$${obs_date}/"
  }

  partition_keys {
    name = "obs_date"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.lake.bucket}/lake_recent/weather_hourly/"
    input_format  = local.parquet_input_format
    output_format = local.parquet_output_format

    ser_de_info {
      serialization_library = local.parquet_serde
    }

    dynamic "columns" {
      for_each = local.weather_columns
      content {
        name = columns.value.name
        type = columns.value.type
      }
    }

    columns {
      name = "city"
      type = "string"
    }
  }
}
