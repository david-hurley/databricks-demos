-- Databricks notebook source
SELECT
  element_at(tags, 5) AS fifth_tag,  -- expect: ANSI004
  to_date(order_dt, 'yyyyMMdd') AS order_date  -- expect: ANSI003
FROM sales_raw.transactions

-- COMMAND ----------

-- MAGIC %python
-- MAGIC from pyspark.sql.functions import *  # expect: PYS004
-- MAGIC from pyspark.sql.types import StructType
-- MAGIC rows = spark.table("sales_raw.transactions").rdd.map(lambda row: row.asDict()).collect()
