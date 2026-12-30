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
    "audio": "Аудиодорожка",
    "cover": "Обложка или фото",
    "all": "Все вложения по ссылке",
    "file": "Отправить как файл",
    "fileon": "Отправлять загрузки как файлы",
    "fileoff": "Вернуть отправку как медиа",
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

HELP = (
    "<b>Пришлите ссылку или несколько ссылок</b>\n"
    "До 40 адресов через пробел, запятую или перенос строки. /sources — список сайтов.\n\n"
    "<b>Медиатека</b> · /app · /browser\n"
    "/save — сохранить вложение, /upload — загрузить с устройства\n"
    "/files · /music · /playlists · /safe · /shares · /settings\n\n"
    "<b>Найти и открыть</b>\n"
    "<code>/search северное сияние</code> — найти видео на YouTube\n"
    "<code>/gallery</code> — мои файлы. Можно добавить слово или название сайта.\n\n"
    "<b>Выбрать результат</b>\n"
    "/video · /audio · /image · /cover · /all — команда и ссылка\n"
    "/file — разово отправить файлом\n/fileon · /fileoff — запомнить режим для обычных ссылок\n\n"
    "<b>Кружочки</b>\n"
    "Пришлите видео с подписью /circle, ответьте на него или выберите кнопку под загрузкой.\n"
    "<code>/circle 0:15 20</code> — взять 20 секунд с отметки 0:15. Можно дописать ссылку. Максимум 60 секунд.\n\n"
    "<b>Каналы</b>\n"
    "<code>/bind yt @channel</code> — привязать YouTube. Для закрытого канала ответьте на пересланный пост командой /bind yt.\n"
    "/mirrors · /mirroron yt · /mirroroff yt · /unbind yt\n\n"
    "/history — история · /queue — очередь · /cancel — отмена"
)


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
