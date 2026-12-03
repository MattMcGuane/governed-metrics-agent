# Data

The committed snapshot is `data/olist/*.parquet`: six of the nine Olist tables, unmodified rows exported from the original CSVs to parquet (Zstandard). See `ATTRIBUTION.md`. **License: CC BY-NC-SA 4.0, non-commercial only.** The built DuckDB file and any CSVs are gitignored.

## Use it

From the repo root, the ask CLI and the tests look for `data/olist.duckdb` and **build it automatically** from the parquet files the first time it is missing:

```bash
python -m governed_metrics_agent.ask --request '{"metric":"final_sales"}'
# or, to build it yourself:
python scripts/load_data.py          # data/olist/*.parquet -> data/olist.duckdb
python scripts/load_data.py --replace
```

`$OLIST_DB` overrides the path if you already have a database elsewhere (that file is used as-is and is not rebuilt).

## Optional: load from CSVs

The loader still accepts the official Olist CSV filenames if you have all nine tables (including geolocation, reviews, and sellers, which are not in the parquet snapshot):

```bash
python scripts/load_data.py --csv-dir /workspace/forge/data --output data/olist.duckdb --replace
python scripts/load_data.py --csv-dir data/raw --output data/olist.duckdb --replace
```

A public Hugging Face tree of the original CSVs (still CC BY-NC-SA 4.0; its MIT tag does not relicense the data):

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
```

Official source (needs a Kaggle account): `kaggle datasets download -d olistbr/brazilian-ecommerce -p data/raw --unzip`.

Expected row counts for the committed six tables: customers 99,441; orders 99,441; order_items 112,650; order_payments 103,886; products 32,951; product_category_translation 71.
