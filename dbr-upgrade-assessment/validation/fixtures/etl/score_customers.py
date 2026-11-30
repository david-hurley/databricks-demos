import imp  # expect: PY002
import pyspark.pandas as ps  # expect: PYS001

customers = ps.read_table("crm.customers")
customers["segment"] = customers["segment"].str.replace("[^A-Z]", "")  # expect: PD009
spread = customers["lifetime_value"].mad()  # expect: PD004
customers.to_table("crm.customer_segments", mode="overwrite")
