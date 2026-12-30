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
from mybots.telegram.commands import MENU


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
        wanted = [{"command": key, "description": label} for key, label in MENU.items()]
        # Keep extra operator commands and all language-specific scopes intact.
        wanted.extend(item for item in old if item["command"] not in MENU)
        if len(wanted) > 100:
            raise SystemExit("The private command list exceeds Telegram's limit")
        if old != wanted and sys.argv[1] == "apply":
            if not await client.call("setMyCommands", {**scope, "commands": wanted}):
                raise SystemExit("Telegram rejected the command menu")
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
