-- Independent reference, one row per order. Multiple installments must
-- never multiply an order. Read the original snapshot, not agent tables.
CREATE TEMP VIEW reference_orders AS
SELECT o.order_id, o.order_purchase_timestamp AS placed,
       strftime(placed, '%Y-%m') AS month, c.customer_state, o.order_status,
       true AS total_order,
       o.order_status = 'delivered' AND p.order_id IS NOT NULL AS final_order,
       o.order_status IN ('canceled', 'unavailable') AS cancelled_order,
       o.order_status IN ('approved','created','invoiced','processing','shipped') AS open_order
FROM 'data/olist/orders.parquet' o
LEFT JOIN 'data/olist/customers.parquet' c USING (customer_id)
LEFT JOIN (SELECT DISTINCT order_id FROM 'data/olist/order_payments.parquet') p
  ON o.order_id = p.order_id;
