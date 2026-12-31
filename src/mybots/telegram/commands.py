"""Pure parsing of Telegram bot command grammar."""

from __future__ import annotations

from dataclasses import dataclass

from mybots.downloads.models import DownloadAction
from mybots.downloads.quality import VideoQuality


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    name: str
    argument: str
    action: DownloadAction | None = None


REPORT_COMMANDS = frozenset({"/stats", "/logs", "/errors", "/user"})
FAST_COMMANDS = frozenset(
    {*REPORT_COMMANDS, "/start", "/help", "/me", "/history", "/status", "/sources", "/cancel"}
)

_ACTIONS = {
    "/image": DownloadAction.IMAGE,
    "/video": DownloadAction.VIDEO,
    "/audio": DownloadAction.AUDIO,
    "/all": DownloadAction.ALL,
    "/cover": DownloadAction.IMAGE,
    "/file": DownloadAction.DOCUMENT,
    "/circle": DownloadAction.VIDEO_NOTE,
}

_ALIASES = {
    "/queue": "/status",
    "/yt": "/search",
    "/heph": "/help",
    "/photo": "/image",
    "/mp3": "/audio",
    "/round": "/circle",
    "/note": "/circle",
    "/miniapp": "/app",
    "/web": "/browser",
    "/video_note": "/circle",
    "/file__on": "/fileon",
    "/file__off": "/fileoff",
    "/file_on": "/fileon",
    "/file_off": "/fileoff",
}

_CIRCLE_SUFFIXES = frozenset({"@circle", "@c", "/circle", "circle", "кружок", "@кружок", "c"})

_TAGS = {
    **dict.fromkeys(("@video", "@vid", "@v", "@mp4"), DownloadAction.VIDEO),
    **dict.fromkeys(("@img", "@image", "@photo", "@pic"), DownloadAction.IMAGE),
    **dict.fromkeys(("@audio", "@mp3", "@music"), DownloadAction.AUDIO),
    "@file": DownloadAction.DOCUMENT,
    "@media": DownloadAction.AUTO,
}


_QUALITY_TAGS = {
    "s": VideoQuality.SMALL,
    "small": VideoQuality.SMALL,
    "fast": VideoQuality.SMALL,
    "m": VideoQuality.MEDIUM,
    "medium": VideoQuality.MEDIUM,
    "h": VideoQuality.HIGH,
    "high": VideoQuality.HIGH,
    "max": VideoQuality.MAX,
}


def split_quality(text: str) -> tuple[str, VideoQuality]:
    """Read standalone @tags, plus bare quality suffixes after a URL."""
    words = text.split()
    tail = len(words)
    while tail and (
        words[tail - 1].lower() in _TAGS
        or words[tail - 1].lower().removeprefix("@") in _QUALITY_TAGS
    ):
        tail -= 1
    if not tail or not words[tail - 1].lower().startswith(("https://", "http://")):
        tail = len(words)
    chosen: VideoQuality | None = None
    remaining: list[str] = []
    for index, word in enumerate(words):
        tag = word.lower()
        quality = (
            _QUALITY_TAGS.get(tag.removeprefix("@"))
            if tag.startswith("@") or index >= tail
            else None
        )
        if quality is None:
            remaining.append(word)
        elif chosen and quality != chosen:
            raise ValueError("conflicting video quality tags")
        else:
            chosen = quality
    return (" ".join(remaining) if chosen else text, chosen or VideoQuality.MEDIUM)


def tagged_action(text: str) -> DownloadAction | None:
    return next((_TAGS[w] for w in text.lower().split() if w in _TAGS), None)


MENU = {
    "start": "Начать сначала",
    "app": "Открыть MyBots",
    "upload": "Загрузка с телефона или компьютера",
    "save": "Сохранить вложение в медиатеку",
    "files": "Папки и место на диске",
    "music": "Плеер и мои аудиофайлы",
    "playlists": "Мои плейлисты",
    "shares": "Ссылки и доступ",
    "safe": "Личный сейф",
    "settings": "Мои настройки",
    "browser": "Одноразовый вход в браузере",
    "help": "Команды и примеры",
    "guide": "Мой гид в TXT",
    "guide_md": "Мой гид в Markdown",
    "song": "Поиск трека по названию и исполнителю",
    "sources": "Доступные источники",
    "search": "Найти видео на YouTube",
    "gallery": "Мои файлы и поиск по ним",
    "circle": "Кружочек из видео или ссылки",
    "circleon": "Автокружочки для новых видео",
    "circleoff": "Отключить автокружочки",
    "remux": "Перепаковать видео в MP4",
    "video": "Скачать видео",
    "image": "Фото по ссылке",
    "audio": "Аудиодорожка",
    "cover": "Обложка или фото",
    "all": "Все вложения по ссылке",
    "file": "Отправить как файл",
    "fileon": "Отправлять загрузки как файлы",
    "fileoff": "Вернуть отправку как медиа",
    "file__on": "Включить отправку файлами",
    "file__off": "Выключить отправку файлами",
    "history": "Мои последние загрузки",
    "me": "Мой ID для настройки доступа",
    "queue": "Загрузки и место в очереди",
    "cancel": "Отменить загрузку",
    "mirrors": "Мои каналы",
    "bind": "Привязать канал к источнику",
    "mirroron": "Включить публикацию в канал",
    "mirroroff": "Приостановить публикацию",
    "unbind": "Удалить привязку канала",
}

LIBRARY_COMMANDS = frozenset(
    {
        "/app",
        "/upload",
        "/save",
        "/files",
        "/music",
        "/playlists",
        "/shares",
        "/safe",
        "/settings",
        "/browser",
        "/gallery",
        "/get",
        "/remux",
        "/mon",
        "/moff",
    }
)


def private_commands(current: list[dict[str, str]], *, telegram_only: bool) -> list[dict[str, str]]:
    wanted = [{"command": name, "description": label} for name, label in MENU.items()]
    wanted.extend(item for item in current if item.get("command") not in MENU)
    if telegram_only:
        wanted = [
            item
            for item in wanted
            if (cmd := parse_command("/" + item["command"])) and cmd.name not in LIBRARY_COMMANDS
        ]
    return wanted


def help_text(*, telegram_only: bool, maximum: int) -> str:
    library = (
        ""
        if telegram_only
        else (
            "\n\n<b>Медиатека</b> · /app · /browser · /gallery · /save\n"
            "/guide library — гид по медиатеке · /settings — сохранять ссылки в чате"
        )
    )
    return (
        f"<b>Пришлите ссылку</b> · лимит адресов в сообщении — {maximum}.\n"
        "Бот уберёт принятую ссылку из чата. Оригинал — по ссылке рядом с «Источник».\n\n"
        "<b>Качество</b> · после ссылки @s 360p · @m 720p по умолчанию · @h 1080p · @max максимум. Для скорости — @fast.\n"
        "<b>Файлы</b> · добавьте @file после ссылки. Для фото и видео вместе пришлите ссылку без пометок.\n"
        "<b>Кружок</b> · <code>ссылка @c</code> или ответьте на видео командой /circle.\n"
        "<b>Поиск</b> · <code>/search северное сияние</code> или <code>/song Mango Mister Lambo</code>\n"
        "<b>Канал</b> · <code>/bind inst @channel</code>, затем <code>/mirroron inst</code>\n\n"
        "/queue — очередь · /cancel — отмена · /history — история\n"
        "/sources — сайты · /guide — TXT · /guide_md — Markdown" + library
    )


HELP = help_text(telegram_only=False, maximum=40)


def parse_command(text: str) -> ParsedCommand | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
        # Reuse /circle timing, validation and delivery. Only match whole
        # words after a URL so paths and query parameters remain untouched.
        if stripped.lower().startswith(("https://", "http://")):
            words = stripped.split()
            for index, word in enumerate(words[1:], 1):
                tag = word.lower()
                if tag in _CIRCLE_SUFFIXES and (index == 1 or tag.startswith(("@", "/"))):
                    words.pop(index)
                    return ParsedCommand("/circle", " ".join(words), DownloadAction.VIDEO_NOTE)
        return None
    parts = stripped.split(maxsplit=1)
    name = parts[0].split("@", 1)[0].lower()
    argument = parts[1] if len(parts) > 1 else ""
    if name.startswith("/bind_"):
        return ParsedCommand("/bind", f"{name[6:]} {argument}".strip())
    if name.startswith("/get_") and not argument:
        return ParsedCommand("/get", name[5:])
    if name.startswith("/cancel_") and not argument:
        return ParsedCommand("/cancel", name[8:])
    name = _ALIASES.get(name, name)
    return ParsedCommand(name, argument, _ACTIONS.get(name))
