# Databricks notebook source
# MAGIC %md
# MAGIC # Claims Severity Model (US-M2)
# MAGIC Predicts claim amount (severity) for claims that carry a monetary amount (insurance).
# MAGIC Logs to MLflow (RMSE/MAE/R2, registered model); writes predictions to `gold.mart_severity_predictions`.

# COMMAND ----------
# MAGIC %pip install -q "mlflow[databricks]" scikit-learn
# MAGIC %restart_python

# COMMAND ----------
dbutils.widgets.text("catalog", "prod_claims")
CATALOG = dbutils.widgets.get("catalog")

import json
import numpy as np
import pandas as pd
import mlflow, mlflow.sklearn
from mlflow.models import infer_signature
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder
from sklearn.ensemble import RandomForestRegressor
from sklearn.model_selection import train_test_split
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score

# COMMAND ----------
# DBTITLE 1,Load — only claims with a monetary amount (insurance)
pdf = spark.table(f"{CATALOG}.gold.feature_fraud").toPandas()
pdf["total_claim_amount"] = pd.to_numeric(pdf["total_claim_amount"], errors="coerce")
pdf = pdf[pdf["total_claim_amount"].notna() & (pdf["total_claim_amount"] > 0)].copy()

NUM = ["policyholder_age"]
CAT = ["policyholder_sex", "auto_make", "severity", "claim_type"]
X = pdf[NUM + CAT].copy()
X[NUM] = X[NUM].apply(pd.to_numeric, errors="coerce").fillna(0.0)
X[CAT] = X[CAT].fillna("NA").astype(str)
y = pdf["total_claim_amount"].astype(float)
print(f"rows={len(X)}  mean_amount={y.mean():.0f}")

# COMMAND ----------
# DBTITLE 1,Train + MLflow
Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.25, random_state=42)
pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore"), CAT)], remainder="passthrough")
reg = Pipeline([("pre", pre),
                ("m", RandomForestRegressor(n_estimators=300, max_depth=12, random_state=42, n_jobs=-1))])

mlflow.set_registry_uri("databricks-uc")
mlflow.set_experiment(f"/Users/{spark.sql('select current_user()').collect()[0][0]}/drivepulse_claims_severity")

with mlflow.start_run(run_name="severity_rf") as run:
    reg.fit(Xtr, ytr)
    pred = reg.predict(Xte)
    rmse = float(np.sqrt(mean_squared_error(yte, pred)))
    metrics = {"rmse": rmse, "mae": float(mean_absolute_error(yte, pred)), "r2": float(r2_score(yte, pred))}
    mlflow.log_params({"model": "RandomForestRegressor", "n_estimators": 300, "max_depth": 12})
    mlflow.log_metrics(metrics)
    run_id = run.info.run_id
    sig = infer_signature(Xtr, reg.predict(Xtr))
    try:
        mlflow.sklearn.log_model(reg, name="model", signature=sig, input_example=Xtr.iloc[:3],
                                 registered_model_name=f"{CATALOG}.gold.claims_severity_model")
        registered = True
    except Exception as e:
        mlflow.sklearn.log_model(reg, name="model", signature=sig)
        registered = f"unregistered: {type(e).__name__}: {str(e)[:300]}"
print(json.dumps(metrics, indent=2))

# COMMAND ----------
# DBTITLE 1,Predictions -> gold.mart_severity_predictions
pdf["predicted_amount"] = reg.predict(X)
out = spark.createDataFrame(
    pdf[["claim_id", "source_system", "total_claim_amount", "predicted_amount"]]
    .rename(columns={"total_claim_amount": "actual_amount"}).assign(model_run_id=run_id)
)
out.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{CATALOG}.gold.mart_severity_predictions")
n = out.count()

# COMMAND ----------
dbutils.notebook.exit(json.dumps({**metrics, "n_predicted": n, "run_id": run_id, "registered": registered}))
