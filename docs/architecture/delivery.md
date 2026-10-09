# Delivery

`TelegramDeliveryPlanner` is a pure planning component. It maps available Media Core
assets to `sendPhoto`, `sendVideo`, `sendAudio`, or `sendDocument` and forms only valid
photo/video media groups of 2–10 entries. Larger compatible collections are chunked in
source order. Audio and documents remain standalone in this phase.

The delivery schema retains its transport-neutral `delivery.deliveries` and
`delivery.delivery_items` shape. Migrations `0010` and `0011` add Telegram routing and
durable per-item send state. The scheduler reconciles terminal download requests into a
canonical `delivery` job handled by the existing worker.

Retryable Telegram transport and API errors record the last error while keeping the
delivery non-terminal. A terminal job failure marks all unsent delivery items failed;
items already marked sent remain sent. The scheduler also reconciles exhausted retries
after lease recovery. A retry plans only items that are not yet sent.

Execution is durable at-least-once with best-effort duplicate suppression. A crash after
Telegram accepts a send but before the database commit can still produce a duplicate;
the Bot API does not offer a transactional exactly-once boundary.
