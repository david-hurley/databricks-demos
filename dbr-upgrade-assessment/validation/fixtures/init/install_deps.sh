#!/bin/bash
set -e
/databricks/python3/bin/python3.10 -m pip install numpy==1.22.4  # expect: PY009 PIN002
apt-get update && apt-get install -y libxml2-dev
