# Databricks notebook source
# MAGIC %md
# MAGIC ### Legacy Hive metastore ingest (validation fixture, never run)
# MAGIC Reads raw CSV from a mount and writes Hive tables. Lines marked `expect:` must be reported.

# COMMAND ----------

# MAGIC %run ./common/config

# COMMAND ----------

# MAGIC %pip install pandas==1.5.3 numpy==1.23.5  # expect: PIN002 PIN002

# COMMAND ----------

import numpy as np
import pandas as pd
from pyspark.sql import functions as F

raw = spark.read.format("csv").option("header", "true").load("/mnt/raw/sales/")
raw = raw.withColumn("source_file", F.input_file_name())  # expect: SPK001
raw = raw.withColumn("qty", F.col("qty").cast("int"))  # expect: ANSI002
raw.write.mode("overwrite").saveAsTable("sales_raw.transactions")

# COMMAND ----------

summary = raw.groupBy("store").count().toPandas()
weights = summary["count"].astype(np.float_)  # expect: NP001
for column, values in summary.iteritems():  # expect: PD001
    print(column)
history_df = history_df.append(summary)  # expect: PD002
ratio_type = np.float  # expect: NP002

# COMMAND ----------

# MAGIC %sql
# MAGIC CREATE TABLE IF NOT EXISTS sales_curated.daily STORED AS PARQUET AS
# MAGIC SELECT store, CAST(amount AS DECIMAL(10, 2)) AS amount  -- expect: ANSI001
# MAGIC FROM sales_raw.transactions

# COMMAND ----------

# Look-alikes that must not be reported.
results = []
results.append(1)
exact = np.float64(1.0)
flag = np.bool_(True)
from collections.abc import Mapping
import importlib
spark.sql("SELECT TRY_CAST(code AS INT) FROM sales_raw.transactions")
# summary.iteritems() was fine on pandas 1.x
