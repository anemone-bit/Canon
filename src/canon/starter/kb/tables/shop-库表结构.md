---
title: shop 库表结构
service: shop
db: shop
evidence: 示例
updated: 2026-01-01
---

# shop 库表结构

三级标题写成反引号包着的表名，Canon 会把它们收进库表清单，AI 用 `find_table` 能直接查到。

### `orders`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | bigint | 主键 |
| `user_id` | bigint | 下单人 |
| `status` | varchar(16) | 状态，取值见 [[shop-订单接口]] |
| `created_at` | datetime | 下单时间 |

### `order_items`

| 字段 | 类型 | 说明 |
|---|---|---|
| `order_id` | bigint | 对应 `orders.id` |
| `sku` | varchar(32) | 商品编号 |
| `quantity` | int | 数量 |
