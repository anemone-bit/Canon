---
title: shop 订单接口
service: shop
controller: OrderController
repo: shop
evidence: 示例
updated: 2026-01-01
---

# shop 订单接口

二级标题写成「方法 路径 — 名字」，Canon 会把它们收进接口清单，AI 用 `find_api` 能直接查到。表结构见 [[shop-库表结构]]。

## GET /orders — ListOrders

按创建时间倒序列出当前用户的订单。

| 参数 | 说明 |
|---|---|
| `status` | 可选，`pending` / `paid` / `cancelled` |
| `page` | 从 1 开始，每页 20 条 |

## POST /orders — CreateOrder

下单。库存不足返回 409。

## 待确认

- 超过 30 分钟没付款的订单会不会自动取消。
