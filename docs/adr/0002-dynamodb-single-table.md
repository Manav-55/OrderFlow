# ADR 0002: DynamoDB single-table design

**Status:** accepted

## Context
Reserving inventory must be all-or-nothing across several products and must be recorded together with proof that the
reservation happened (so a retried step does not take stock twice). DynamoDB transactions only work within one table.
The access patterns are known up front: get an order by id, list a user's orders newest first, list the catalog, take or
return stock atomically.

## Decision
One table, generic key names (`PK`, `SK`) and one global secondary index (`GSI1`).

| Item | PK | SK | GSI1PK | GSI1SK |
|---|---|---|---|---|
| Order | `ORDER#<id>` | `META` | `USER#<userId>` | `ORDER#<createdAt>#<id>` |
| Stock | `SKU#<sku>` | `STOCK` | `CATALOG` | `SKU#<sku>` |
| Reservation marker | `ORDER#<id>` | `RESERVATION` | - | - |
| Payment marker | `ORDER#<id>` | `PAYMENT` | - | - |

GSI1 serves two patterns: "this user's orders, newest first" and "the whole catalog". A transaction can update stock rows
and write the reservation marker together, and a conditional write on the marker is what makes the step idempotent.

## Consequences
- No table scans anywhere; every access pattern is a key lookup or a Query.
- Atomic multi-item inventory changes without a distributed transaction.
- The model is harder to read than separate tables and new access patterns need design work up front. The trade-off is worth it
  for this workload, and this document and `common/store.py` (which owns every key format) are the mitigation.
- Item keys are an internal detail: the API returns shaped responses and never exposes them.
- DynamoDB Streams see every write, so the stream consumer filters to `SK = META` to ignore stock and marker traffic.
