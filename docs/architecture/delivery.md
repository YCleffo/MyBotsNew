# Delivery

`TelegramDeliveryPlanner` is a pure planning component. It maps available Media Core
assets to `sendPhoto`, `sendVideo`, `sendAudio`, or `sendDocument` and forms only valid
photo/video media groups of 2–10 entries. Larger compatible collections are chunked in
source order. Audio and documents remain standalone in this phase.

The delivery schema retains its transport-neutral `delivery.deliveries` and
`delivery.delivery_items` shape. Migration `0010_telegram_gateway` adds only routing
context required for Telegram: chat ID, original-message reply target, optional topic ID,
and download request relation.
