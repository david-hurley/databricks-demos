// Databricks notebook source
import scala.collection.JavaConversions._  // expect: SC003

val ids = spark.table("sales_raw.transactions").select("id").collect().map(_.getLong(0)).to[List]  // expect: SC001
val doubled = Map("a" -> 1, "b" -> 2).mapValues(_ * 2)  // expect: SC006
