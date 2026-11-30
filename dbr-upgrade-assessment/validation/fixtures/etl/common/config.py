# Databricks notebook source
import collections
from distutils.util import strtobool  # expect: PY001

spark.conf.set("spark.sql.legacy.timeParserPolicy", "LEGACY")  # expect: SPK004
DEBUG = strtobool("false")


def is_mapping(value):
    return isinstance(value, collections.Mapping)  # expect: PY007
