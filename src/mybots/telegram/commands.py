"""Pure parsing of Telegram bot command grammar."""

from __future__ import annotations

from dataclasses import dataclass

from mybots.downloads.models import DownloadAction


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    name: str
    argument: str
    action: DownloadAction | None = None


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

_TAGS = {
    **dict.fromkeys(("@video", "@vid", "@v", "@mp4"), DownloadAction.VIDEO),
    **dict.fromkeys(("@img", "@image", "@photo", "@pic"), DownloadAction.IMAGE),
    **dict.fromkeys(("@audio", "@mp3", "@music"), DownloadAction.AUDIO),
    "@file": DownloadAction.DOCUMENT,
}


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
    "queue": "Активные загрузки",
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


_LIBRARY_HELP = (
    "<b>Медиатека</b> · /app · /browser\n"
    "/save — сохранить вложение, /upload — загрузить с устройства\n"
    "/files · /music · /playlists · /safe · /shares · /settings\n\n"
    "<code>/gallery</code> — мои файлы. Можно добавить слово или название сайта.\n\n"
)

_DOWNLOAD_HELP = (
    "<code>/search северное сияние</code> — найти видео на YouTube\n\n"
    "<b>Выбрать результат</b>\n"
    "/video · /audio · /image · /cover · /all — команда и ссылка\n"
    "После ссылки можно написать @video, @img, @audio или @file.\n"
    "/file — разово отправить файлом\n/fileon · /fileoff — запомнить режим для обычных ссылок\n"
    "Также работают /file__on и /file__off.\n\n"
    "<b>Кружочки</b>\n"
    "Пришлите видео с подписью /circle, ответьте на него или выберите кнопку под загрузкой.\n"
    "<code>/circle 0:15 20</code> — взять 20 секунд с отметки 0:15. Можно дописать ссылку. Максимум 60 секунд.\n\n"
    "<b>Каналы</b>\n"
    "<code>/bind yt @channel</code> — привязать YouTube. Для закрытого канала ответьте на пересланный пост командой /bind yt.\n"
    "/bind_yt · /bind_inst · /bind_th · /bind_vk · /bind_sp · /bind_ym · /bind_sc\n"
    "/mirrors · /mirroron yt · /mirroroff yt · /unbind yt\n\n"
    "/history — история · /queue — очередь · /cancel — отмена одной задачи. Если их несколько, выберите номер в /queue."
)


def help_text(*, telegram_only: bool, maximum: int) -> str:
    settings = "" if telegram_only else " Оставлять ссылки можно в /settings."
    library = "" if telegram_only else _LIBRARY_HELP
    return (
        "<b>Пришлите ссылку или несколько ссылок</b>\n"
        f"До {maximum} адресов через пробел, запятую или перенос строки. /sources — список сайтов.\n"
        f"В личном чате бот убирает команды и принятые ссылки.{settings}\n"
        "Нажмите название сайта рядом со словом «Источник», чтобы открыть оригинал.\n\n"
        + library
        + _DOWNLOAD_HELP
    )


HELP = help_text(telegram_only=False, maximum=40)


def parse_command(text: str) -> ParsedCommand | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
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
