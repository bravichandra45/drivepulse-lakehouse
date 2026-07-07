# Databricks notebook source
# MAGIC %md
# MAGIC # Claims Fraud Model (US-M1)
# MAGIC Trains a fraud classifier on `gold.feature_fraud`, logs to **MLflow** (params, ROC-AUC,
# MAGIC PR-AUC, registered model), and writes per-claim fraud scores to `gold.mart_fraud_scores`.

# COMMAND ----------
# MAGIC %pip install -q "mlflow[databricks]" scikit-learn
# MAGIC %restart_python

# COMMAND ----------
dbutils.widgets.text("catalog", "prod_claims")
CATALOG = dbutils.widgets.get("catalog")

import json
import numpy as np
import pandas as pd
import mlflow
import mlflow.sklearn
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import train_test_split
from sklearn.metrics import (roc_auc_score, average_precision_score,
                             precision_score, recall_score, f1_score)

# COMMAND ----------
# DBTITLE 1,Load features
pdf = spark.table(f"{CATALOG}.gold.feature_fraud").toPandas()
NUM = ["policyholder_age", "total_claim_amount", "injury_claim", "property_claim", "vehicle_claim"]
CAT = ["source_system", "policyholder_sex", "auto_make", "vehicle_category", "severity", "claim_type", "fault"]
# (incident_location dropped — high cardinality address text)

X = pdf[NUM + CAT].copy()
for c in NUM:
    X[c] = pd.to_numeric(X[c], errors="coerce")
X[NUM] = X[NUM].fillna(0.0)
X[CAT] = X[CAT].fillna("NA").astype(str)
y = pdf["label"].astype(int)
print(f"rows={len(X)}  fraud_rate={y.mean():.4f}")

# COMMAND ----------
# DBTITLE 1,Train + MLflow
Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.25, stratify=y, random_state=42)
pre = ColumnTransformer([("cat", OneHotEncoder(handle_unknown="ignore"), CAT)], remainder="passthrough")
clf = Pipeline([("pre", pre),
                ("m", RandomForestClassifier(n_estimators=300, max_depth=12,
                                             class_weight="balanced", random_state=42, n_jobs=-1))])

mlflow.set_registry_uri("databricks-uc")
mlflow.set_experiment(f"/Users/{spark.sql('select current_user()').collect()[0][0]}/drivepulse_claims_fraud")

with mlflow.start_run(run_name="fraud_rf") as run:
    clf.fit(Xtr, ytr)
    proba = clf.predict_proba(Xte)[:, 1]
    pred = (proba >= 0.5).astype(int)
    metrics = {
        "roc_auc": float(roc_auc_score(yte, proba)),
        "pr_auc": float(average_precision_score(yte, proba)),
        "precision": float(precision_score(yte, pred, zero_division=0)),
        "recall": float(recall_score(yte, pred, zero_division=0)),
        "f1": float(f1_score(yte, pred, zero_division=0)),
    }
    mlflow.log_params({"model": "RandomForest", "n_estimators": 300, "max_depth": 12,
                       "class_weight": "balanced", "n_features_num": len(NUM), "n_features_cat": len(CAT)})
    mlflow.log_metrics(metrics)
    run_id = run.info.run_id
    from mlflow.models import infer_signature
    sig = infer_signature(Xtr, clf.predict(Xtr))
    try:
        mlflow.sklearn.log_model(clf, name="model", signature=sig, input_example=Xtr.iloc[:3],
                                 registered_model_name=f"{CATALOG}.gold.claims_fraud_model")
        registered = True
    except Exception as e:
        mlflow.sklearn.log_model(clf, name="model", signature=sig)   # fall back to run artifact
        registered = f"unregistered: {type(e).__name__}: {str(e)[:400]}"
print(json.dumps(metrics, indent=2))

# COMMAND ----------
# DBTITLE 1,Score every claim -> gold.mart_fraud_scores
pdf["fraud_probability"] = clf.predict_proba(X)[:, 1]
pdf["fraud_prediction"] = (pdf["fraud_probability"] >= 0.5).astype(int)
scores = spark.createDataFrame(
    pdf[["claim_id", "source_system", "fraud_probability", "fraud_prediction"]]
    .assign(model_run_id=run_id, label=y.values)
)
scores.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{CATALOG}.gold.mart_fraud_scores")
n_scored = scores.count()

# COMMAND ----------
dbutils.notebook.exit(json.dumps({**metrics, "n_scored": n_scored, "run_id": run_id, "registered": registered}))
