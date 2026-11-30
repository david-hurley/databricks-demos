# Databricks notebook source
df = spark.range(10).withColumnRenamed("id", "n")
display(df.filter("n > 3"))
