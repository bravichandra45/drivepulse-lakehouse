# Databricks notebook source
# MAGIC %md
# MAGIC # Land NHTSA complaints (FLAT_CMPL.txt) into the claims landing zone
# MAGIC
# MAGIC One-off operational notebook. Downloads the NHTSA ODI complaints flat file
# MAGIC (`FLAT_CMPL.zip`, ~366 MB) **from the Databricks side** — the landing Volume is a
# MAGIC FUSE-mounted ADLS path, so extracting there writes straight to the lake via the
# MAGIC workspace managed identity (honors the "upload through Databricks" rule; no local
# MAGIC multi-GB round-trip).
# MAGIC
# MAGIC Downloads the zip to driver-local `/tmp`, extracts `FLAT_CMPL.txt` into the landing
# MAGIC Volume, then reports size / line count / field count. Idempotent: skips the download if
# MAGIC the extracted file is already present. Re-run the `claims_bronze_ingest` job afterwards —
# MAGIC Auto Loader picks up the new file and loads `raw_complaints`.

# COMMAND ----------
dbutils.widgets.text("catalog", "prod_claims", "Target catalog")
dbutils.widgets.text("landing_volume", "/Volumes/prod_claims/bronze/claims_landing_zone", "Landing volume (ADLS-backed)")
CATALOG = dbutils.widgets.get("catalog")
LANDING = dbutils.widgets.get("landing_volume").rstrip("/")

URL = "https://static.nhtsa.gov/odi/ffdd/cmpl/FLAT_CMPL.zip"
MEMBER = "FLAT_CMPL.txt"
DEST = f"{LANDING}/{MEMBER}"

import os, zipfile, urllib.request

# COMMAND ----------
# DBTITLE 1,Skip if already landed
if os.path.exists(DEST) and os.path.getsize(DEST) > 0:
    dbutils.notebook.exit(f"SKIP: {DEST} already present ({os.path.getsize(DEST):,} bytes)")

# COMMAND ----------
# DBTITLE 1,Download the zip to driver-local /tmp
tmp_zip = "/local_disk0/tmp/FLAT_CMPL.zip"
os.makedirs(os.path.dirname(tmp_zip), exist_ok=True)
print(f"downloading {URL} ...", flush=True)
req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
with urllib.request.urlopen(req, timeout=600) as r, open(tmp_zip, "wb") as f:
    while True:
        chunk = r.read(1 << 20)
        if not chunk:
            break
        f.write(chunk)
print(f"  zip downloaded: {os.path.getsize(tmp_zip):,} bytes")

# COMMAND ----------
# DBTITLE 1,Extract FLAT_CMPL.txt straight into the landing Volume
with zipfile.ZipFile(tmp_zip) as z:
    names = z.namelist()
    print("members:", names)
    member = MEMBER if MEMBER in names else next(n for n in names if n.upper().endswith("CMPL.TXT"))
    with z.open(member) as src, open(DEST, "wb") as dst:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            dst.write(chunk)
os.remove(tmp_zip)
print(f"  extracted -> {DEST} ({os.path.getsize(DEST):,} bytes)")

# COMMAND ----------
# DBTITLE 1,Report — size, line count, field count of first row
size = os.path.getsize(DEST)
with open(DEST, "r", encoding="latin-1") as f:
    first = f.readline()
    lines = 1 + sum(1 for _ in f)
n_fields = len(first.rstrip("\n").split("\t"))
summary = {"dest": DEST, "bytes": size, "lines": lines, "first_row_fields": n_fields}
print(summary)

# COMMAND ----------
import json
dbutils.notebook.exit(json.dumps(summary))
