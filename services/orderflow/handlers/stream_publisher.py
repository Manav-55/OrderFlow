"""DynamoDB Streams -> EventBridge (the "transactional outbox" pattern).

The order row is the single source of truth. Instead of the API writing to the database AND
publishing an event (which can fail half way and leave them out of sync), the API only writes the
row. DynamoDB Streams delivers every change reliably, and this function turns the interesting ones
into domain events. If publishing fails, the stream retries, so an event is never silently lost.

Partial failure: only records from the first failed entry onwards are retried (stream semantics).
"""

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from boto3.dynamodb.types import TypeDeserializer

from orderflow.common import aws, config, events, store

logger = Logger()
metrics = Metrics()

_deserializer = TypeDeserializer()
_BATCH = 10  # PutEvents accepts at most 10 entries per call


def _deserialize(image: dict | None) -> dict | None:
    if not image:
        return None
    return store.to_native({key: _deserializer.deserialize(value) for key, value in image.items()})


def build_entries(records: list[dict], bus_name: str) -> list[tuple[str, dict]]:
    """Return [(stream sequence number, EventBridge entry)] for the records that matter."""
    entries = []
    for record in records:
        if record.get("eventName") not in ("INSERT", "MODIFY"):
            continue
        change = record["dynamodb"]
        new = _deserialize(change.get("NewImage"))
        old = _deserialize(change.get("OldImage"))
        detail_type = events.classify_change(old, new)
        if detail_type is None:
            continue
        entries.append(
            (
                change["SequenceNumber"],
                events.bus_entry(detail_type, events.detail_from_order(new), bus_name),
            )
        )
    return entries


@logger.inject_lambda_context
@metrics.log_metrics
def handler(event, context):
    entries = build_entries(event.get("Records", []), config.event_bus_name())
    failed_sequences: list[str] = []

    for start in range(0, len(entries), _BATCH):
        chunk = entries[start : start + _BATCH]
        response = aws.events_client().put_events(Entries=[entry for _, entry in chunk])
        if response.get("FailedEntryCount", 0):
            for (sequence, _), result in zip(chunk, response["Entries"], strict=True):
                if "ErrorCode" in result:
                    logger.error("put_events failed", extra={"error": result, "sequence": sequence})
                    failed_sequences.append(sequence)

    published = len(entries) - len(failed_sequences)
    metrics.add_metric(name="EventsPublished", unit=MetricUnit.Count, value=published)
    logger.info("published events", extra={"published": published, "failed": len(failed_sequences)})

    if failed_sequences:
        # Stream batches are ordered: resume from the earliest failure
        first = min(failed_sequences, key=int)
        return {"batchItemFailures": [{"itemIdentifier": first}]}
    return {"batchItemFailures": []}
