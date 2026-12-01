# Data (not in git)

This folder holds attribution and, after you run the loader, a local DuckDB file. Raw CSVs and `*.duckdb` are gitignored.

## Dataset

[Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) (Olist & André Sionek, 2018). License: **CC BY-NC-SA 4.0**. See `ATTRIBUTION.md`.

Official Kaggle download requires a free Kaggle account. On this project box the CSVs were already downloaded (2026-12-01) without a Kaggle login from a public Hugging Face file tree to `/workspace/forge/data/`. That Hugging Face card is tagged MIT; that tag does **not** relicense the original CSVs.

## How to get the CSVs

Option A — already on this box:

```bash
ls /workspace/forge/data/*.csv
```

Option B — Hugging Face (no Kaggle login; still CC BY-NC-SA 4.0):

```bash
BASE=https://huggingface.co/datasets/miminmoons/olist-ecommerce-for-delivery-and-review-prediction/resolve/main/data
mkdir -p data/raw
for f in \
  olist_customers_dataset.csv \
  olist_geolocation_dataset.csv \
  olist_order_items_dataset.csv \
  olist_order_payments_dataset.csv \
  olist_order_reviews_dataset.csv \
  olist_orders_dataset.csv \
  olist_products_dataset.csv \
  olist_sellers_dataset.csv \
  product_category_name_translation.csv
do
  curl -L --fail -o "data/raw/$f" "$BASE/$f"
done
python scripts/load_data.py --csv-dir data/raw --output data/olist.duckdb
```

Option C — official source (needs a Kaggle account):

```bash
kaggle datasets download -d olistbr/brazilian-ecommerce -p data/raw --unzip
python scripts/load_data.py --csv-dir data/raw --output data/olist.duckdb
```

Expected row counts (verified 2026-12-01 with DuckDB 2.0.1): customers 99,441; geolocation 1,000,163; order_items 112,650; payments 103,886; reviews 99,224; orders 99,441; products 32,951; sellers 3,095; category translation 71.
