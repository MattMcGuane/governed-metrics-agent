# Dataset attribution

Brazilian E-Commerce Public Dataset by Olist  
Olist & André Sionek (2018)

- Official source: https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce
- DOI: https://doi.org/10.34740/KAGGLE/DSV/195341
- License (from the official Kaggle dataset page, JSON-LD `license.name`, checked 2026-12-01): Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International (CC BY-NC-SA 4.0)
- License text: https://creativecommons.org/licenses/by-nc-sa/4.0/

Official Kaggle download requires a Kaggle account (`requiresSubscription: true` on the dataset's DataDownload metadata). These CSVs were downloaded on 2026-12-01 without a Kaggle login from the public, unauthenticated Hugging Face file tree:

https://huggingface.co/datasets/miminmoons/olist-ecommerce-for-delivery-and-review-prediction

(files under `data/`). That Hugging Face dataset card is tagged `license: mit`. That tag does **not** relicense the original Olist CSVs. The governing license remains CC BY-NC-SA 4.0.

This local copy is for non-commercial personal learning and interview-demo use only. Do not use it commercially. Any derivative work must stay under CC BY-NC-SA 4.0 and retain this attribution.

Row counts verified with DuckDB 2.0.1 on 2026-12-01 (America/New_York), header excluded:

| File | Rows |
| --- | ---: |
| olist_customers_dataset.csv | 99,441 |
| olist_geolocation_dataset.csv | 1,000,163 |
| olist_order_items_dataset.csv | 112,650 |
| olist_order_payments_dataset.csv | 103,886 |
| olist_order_reviews_dataset.csv | 99,224 |
| olist_orders_dataset.csv | 99,441 |
| olist_products_dataset.csv | 32,951 |
| olist_sellers_dataset.csv | 3,095 |
| product_category_name_translation.csv | 71 |

Uncompressed size on disk: 121 MB.
