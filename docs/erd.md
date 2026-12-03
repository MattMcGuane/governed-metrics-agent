# Data model (the six Olist tables in this repo)

Olist publishes nine tables. This repo uses six. The other three (sellers, order reviews, geolocation) are not loaded, and no metric needs them. Column names, including the original `lenght` spelling, are as published.

```mermaid
erDiagram
    customers ||--o{ orders : places
    orders ||--|{ order_items : contains
    orders ||--o{ order_payments : "paid by"
    products ||--o{ order_items : "sold as"
    product_category_translation ||--o{ products : "names category of"

    customers {
        varchar customer_id PK "one per order"
        varchar customer_unique_id "the actual person"
        varchar customer_city
        varchar customer_state "27 states"
    }
    orders {
        varchar order_id PK
        varchar customer_id FK
        varchar order_status "8 values"
        timestamp order_purchase_timestamp "time column for every metric"
        timestamp order_delivered_customer_date
    }
    order_items {
        varchar order_id FK
        bigint order_item_id "line number within order"
        varchar product_id FK
        double price
        double freight_value
    }
    order_payments {
        varchar order_id FK
        bigint payment_sequential
        varchar payment_type
        double payment_value
    }
    products {
        varchar product_id PK
        varchar product_category_name FK
    }
    product_category_translation {
        varchar product_category_name PK
        varchar product_category_name_english
    }
```

## Reading it

- **Grain.** One row in `orders` is one order. Every sales metric counts distinct `order_id`.
- **Fan-out.** An order has one or more items and one or more payments, so joining items or payments multiplies rows. That is why the compiler uses `COUNT(DISTINCT o.order_id)`, and why a breakdown by product category can add up to more than the total.
- **Where the rules live.** `final_sales` needs `order_status = 'delivered'` plus a row in `order_payments`. The data checks compare `orders` with `order_payments`.
- **`customer_id` vs `customer_unique_id`.** `customer_id` is created per order. Use `customer_unique_id` to identify a repeat customer. No current metric does.
- **Partial tables.** Only some columns are shown above. See `data/README.md` for the rest.
