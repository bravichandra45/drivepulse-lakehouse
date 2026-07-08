# Databricks notebook source
# MAGIC %md
# MAGIC # Silver — `silver.complaint` (Vector Search retrieval spine)
# MAGIC
# MAGIC Builds `<catalog>.silver.complaint` from `<catalog>.bronze.raw_complaints` for the
# MAGIC Claims Adjuster Copilot prototype. Two hard requirements for Databricks AI / Vector Search:
# MAGIC a **unique, non-null `complaint_id`** (primary key) and **Change Data Feed ON**.
# MAGIC
# MAGIC Prototype scope — lightweight: keep rows with a real narrative, recent model years,
# MAGIC dedupe on `complaint_id`, cap at 50k most recent. No heavy conforming.

# COMMAND ----------
# DBTITLE 1,Parameters
dbutils.widgets.text("catalog", "prod_claims", "Target catalog")   # this repo builds on prod_claims
CATALOG = dbutils.widgets.get("catalog")
SRC = f"{CATALOG}.bronze.raw_complaints"
DST = f"{CATALOG}.silver.complaint"

from pyspark.sql import functions as F

# COMMAND ----------
# DBTITLE 1,Transform
raw = spark.table(SRC)

silver = (
    raw
    # 2. real narrative only
    .where(F.col("CDESCR").isNotNull() & (F.length(F.trim(F.col("CDESCR"))) > 20))
    # 3. recent, well-formed model years
    .where(F.col("YEARTXT").rlike(r"^\d{4}$") & (F.col("YEARTXT").cast("int") >= 2015))
    # 4. select + rename to the exact target schema
    .select(
        F.col("CMPLID").alias("complaint_id"),
        F.col("MAKETXT").alias("make"),
        F.col("MODELTXT").alias("model"),
        F.col("YEARTXT").cast("int").alias("model_year"),
        F.col("STATE").alias("state"),
        F.to_date(F.col("DATEA"), "yyyyMMdd").alias("date_added"),
        (F.col("CRASH") == F.lit("Y")).alias("is_crash"),
        (F.col("FIRE") == F.lit("Y")).alias("is_fire"),
        F.col("INJURED").cast("int").alias("injured"),
        F.col("DEATHS").cast("int").alias("deaths"),
        F.col("COMPDESC").alias("component"),
        F.col("CDESCR").alias("narrative"),
    )
    # 1/5. unique non-null primary key
    .where(F.col("complaint_id").isNotNull())
    .dropDuplicates(["complaint_id"])
    # 6. cap to the 50k most recent
    .orderBy(F.col("date_added").desc_nulls_last())
    .limit(50000)
)

# COMMAND ----------
# DBTITLE 1,Write managed Delta with Change Data Feed ON
spark.sql(f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.silver")
(
    silver.write.format("delta")
    .mode("overwrite")
    .option("overwriteSchema", "true")
    .option("delta.enableChangeDataFeed", "true")
    .saveAsTable(DST)
)
# belt-and-suspenders: ensure the property is set on the table
spark.sql(f"ALTER TABLE {DST} SET TBLPROPERTIES (delta.enableChangeDataFeed = true)")

# COMMAND ----------
# DBTITLE 1,Verify — index-readiness gate
import json
chk = spark.sql(f"""
  SELECT count(*)                        AS rows,
         count(DISTINCT complaint_id)    AS unique_ids,
         sum(CASE WHEN complaint_id IS NULL THEN 1 ELSE 0 END) AS null_ids,
         round(avg(length(narrative)),1) AS avg_narrative_len,
         min(date_added)                 AS min_date,
         max(date_added)                 AS max_date
  FROM {DST}
""").collect()[0].asDict()

cdf = spark.sql(f"SHOW TBLPROPERTIES {DST} (delta.enableChangeDataFeed)").collect()[0].asDict()

out = {**chk, "cdf": cdf.get("value"),
       "unique_equals_rows": chk["rows"] == chk["unique_ids"] and chk["null_ids"] == 0}
print(json.dumps(out, indent=2, default=str))
dbutils.notebook.exit(json.dumps(out, default=str))
