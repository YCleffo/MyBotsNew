# Telegram gateway

The bot command (`python -m mybots.bot`) owns polling, the scheduler, and the durable
worker in one process. Its startup readiness call is `getMe`; polling does not begin
if the token or Bot API endpoint is invalid. A permanent polling error exits the
process so the supervisor can restart or report it.

```text
getUpdates -> telegram.updates inbox -> identity/chat resolution
           -> DownloadRequestService -> durable download job
```

`telegram.updates.update_id` is unique. The inbox insert and `telegram.polling_state`
checkpoint are committed in the same transaction as URL request creation, so a replay
cannot create another request and an accepted request is not lost before its offset is
advanced. The client supports a configurable base URL, including a Local Bot API server.

The gateway exposes Bot API primitives (`sendMessage`, media sends, media groups,
`getFile`, and streamed file downloads) but contains no source/downloader business logic.
