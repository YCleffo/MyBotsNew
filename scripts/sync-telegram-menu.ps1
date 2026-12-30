[CmdletBinding()]
param([switch]$Apply)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
Push-Location (Join-Path $PSScriptRoot "..")
try {
    $mode = if ($Apply) { "apply" } else { "check" }
    @'
import asyncio
import os
import sys

from pydantic import SecretStr

from mybots.telegram.client import TelegramBotApiClient
from mybots.config import load_settings
from mybots.telegram.commands import private_commands
from mybots.telegram.gateway import TelegramGateway


async def main():
    client = TelegramBotApiClient(
        base_url=os.environ["TELEGRAM_BOT_API_BASE_URL"],
        token=SecretStr(os.environ["TELEGRAM_BOT_TOKEN"]),
        timeout_seconds=20,
    )
    try:
        me = await client.call("getMe")
        scope = {"scope": {"type": "all_private_chats"}}
        old = await client.call("getMyCommands", scope)
        only = load_settings().runtime.telegram_only
        gateway = TelegramGateway(client, telegram_only=only)
        wanted = private_commands(old, telegram_only=only)
        if len(wanted) > 100:
            raise SystemExit("The private command list exceeds Telegram's limit")
        if sys.argv[1] == "apply":
            await gateway.sync_private_commands()
        if only and await gateway.menu_url():
            raise SystemExit("Mini App menu button is still active")
        actual = await client.call("getMyCommands", scope)
        print("Bot @%s, private chat menu, %d commands" % (me["username"], len(actual)))
        print(" ".join("/" + item["command"] for item in actual))
        if actual != wanted:
            raise SystemExit("The private menu differs from this release")
    finally:
        await client.close()


asyncio.run(main())
'@ | docker compose exec -T mybots-app python - $mode
    if ($LASTEXITCODE -ne 0) { throw "Telegram menu check failed." }
}
finally {
    Pop-Location
}
