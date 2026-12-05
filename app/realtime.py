import asyncio
import json
from collections.abc import AsyncIterator


class TransactionEventHub:
    def __init__(self, queue_size: int = 32):
        self._subscribers: set[asyncio.Queue[str]] = set()
        self._queue_size = queue_size

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event: dict) -> None:
        encoded = json.dumps(event, separators=(",", ":"), ensure_ascii=True)
        for queue in tuple(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(encoded)

    async def stream(self, queue: asyncio.Queue[str]) -> AsyncIterator[str]:
        yield ": connected\n\n"
        while True:
            try:
                data = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
            else:
                event = json.loads(data)
                yield (
                    f"id: {event['event_id']}\n"
                    "event: transaction\n"
                    f"data: {data}\n\n"
                )


transaction_event_hub = TransactionEventHub()


def publish_transaction_event(transaction: dict) -> None:
    transaction_event_hub.publish(
        {
            "event_id": transaction["transaction_id"],
            "transaction_id": transaction["transaction_id"],
            "currency": transaction["currency"],
            "direction": transaction["direction"],
        }
    )
