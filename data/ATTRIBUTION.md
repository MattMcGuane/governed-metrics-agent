# Dataset attribution

Brazilian E-Commerce Public Dataset by Olist  
Olist & André Sionek (2018)

- Official source: https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce
- DOI: https://doi.org/10.34740/KAGGLE/DSV/195341
- License (from the official Kaggle dataset page, JSON-LD `license.name`, checked 2026-12-01): Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International (CC BY-NC-SA 4.0)
- License text: https://creativecommons.org/licenses/by-nc-sa/4.0/

The files in `data/olist/` are **unmodified rows exported from the original CSVs to parquet, 6 of 9 tables** (customers, orders, order_items, order_payments, products, product_category_translation). Geolocation, order reviews, and sellers are not in this snapshot. The export used Zstandard compression; the row values were not changed.

The official Kaggle download requires a Kaggle account (`requiresSubscription: true` on the dataset's DataDownload metadata). The CSVs this export was made from were downloaded on 2026-12-01 without a Kaggle login from the public, unauthenticated Hugging Face file tree:

https://huggingface.co/datasets/miminmoons/olist-ecommerce-for-delivery-and-review-prediction

(files under `data/`). That Hugging Face dataset card is tagged `license: mit`. That tag does **not** relicense the original Olist data. The governing license remains CC BY-NC-SA 4.0.

**The data portion of this repository stays CC BY-NC-SA 4.0 and is for non-commercial use only.** Do not use it commercially. Any derivative work must stay under CC BY-NC-SA 4.0 and retain this attribution. The project *code* is MIT (see `/LICENSE`); that license does not apply to these files.

Row counts verified with DuckDB 2.0.1 (America/New_York):

| Table | Rows |
| --- | ---: |
| customers | 99,441 |
| orders | 99,441 |
| order_items | 112,650 |
| order_payments | 103,886 |
| products | 32,951 |
| product_category_translation | 71 |
