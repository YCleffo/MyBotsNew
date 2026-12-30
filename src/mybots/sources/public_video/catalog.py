"""Public post identities. Only canonical, credential-free URLs reach extractors."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit


@dataclass(frozen=True, slots=True)
class Site:
    title: str
    hosts: str
    extractors: str
    media_domains: str
    # Shared CDN providers also host unrelated tenants. Match distributions exactly.
    cdn_hosts: tuple[str, ...] = ()

    def allows_network_host(self, host: str) -> bool:
        host = host.lower()
        return host in self.cdn_hosts or any(
            host == domain or host.endswith("." + domain) for domain in self.media_domains.split()
        )


SITES = {
    "vk": Site(
        "VK Видео",
        "vk.com m.vk.com www.vk.com vk.ru m.vk.ru vkvideo.ru m.vkvideo.ru www.vkvideo.ru",
        "vk",
        "vk.com vk.ru vkvideo.ru vkuseraudio.net vkuserlive.net vkuser.net userapi.com userapi.ru vk-cdn.net vk-cdn.com vkvd.ru vkvideo.net mycdn.me okcdn.ru",
    ),
    "tiktok": Site(
        "TikTok",
        "tiktok.com www.tiktok.com m.tiktok.com vm.tiktok.com vt.tiktok.com",
        "tiktok",
        "tiktok.com tiktokv.com tiktokcdn.com tiktokcdn-us.com tiktokcdn-eu.com tiktokv.us byteoversea.com ibytedtos.com ttwstatic.com",
    ),
    "twitter": Site(
        "X (Twitter)",
        "x.com www.x.com mobile.x.com twitter.com www.twitter.com mobile.twitter.com",
        "twitter",
        "x.com twitter.com twimg.com",
    ),
    "rutube": Site(
        "RUTUBE",
        "rutube.ru www.rutube.ru",
        "rutube",
        "rutube.ru rutubelist.ru rutube.video",
    ),
    "vimeo": Site(
        "Vimeo",
        "vimeo.com www.vimeo.com player.vimeo.com",
        "vimeo",
        "vimeo.com vimeocdn.com vimeo-cdn.com vimeo-prod-skyfire-std-us.storage.googleapis.com",
    ),
    "twitch": Site(
        "Twitch",
        "twitch.tv www.twitch.tv m.twitch.tv clips.twitch.tv",
        "twitch:vod,twitch:clips",
        "twitch.tv ttvnw.net twitchcdn.net twitchsvc.net jtvnw.net",
        cdn_hosts=("d1ndex63qxojbr.cloudfront.net",),
    ),
    "reddit": Site(
        "Reddit",
        "reddit.com www.reddit.com old.reddit.com m.reddit.com redd.it",
        "reddit",
        "reddit.com redditmedia.com redd.it redditstatic.com",
    ),
    "facebook": Site(
        "Facebook",
        "facebook.com www.facebook.com m.facebook.com fb.watch",
        "facebook,facebook:reel",
        "facebook.com fbcdn.net fbsbx.com",
    ),
    "dailymotion": Site(
        "Dailymotion",
        "dailymotion.com www.dailymotion.com dai.ly",
        "dailymotion",
        "dailymotion.com dmcdn.net",
    ),
    "ok": Site(
        "Одноклассники",
        "ok.ru www.ok.ru m.ok.ru odnoklassniki.ru www.odnoklassniki.ru",
        "odnoklassniki",
        "ok.ru odnoklassniki.ru mycdn.me okcdn.ru",
    ),
    "threads": Site(
        "Threads",
        "threads.com www.threads.com threads.net www.threads.net",
        "",
        "cdninstagram.com fbcdn.net",
    ),
    "pinterest": Site(
        "Pinterest",
        "pinterest.com www.pinterest.com ru.pinterest.com pinterest.ru www.pinterest.ru pin.it",
        "pinterest",
        "pinterest.com pinimg.com",
    ),
    "bilibili": Site(
        "Bilibili",
        "www.bilibili.com bilibili.com m.bilibili.com b23.tv",
        "bilibili",
        "bilibili.com bilivideo.com bilivideo.cn bilivideo.net hdslb.com biliimg.com",
        cdn_hosts=("upos-hz-mirrorakam.akamaized.net",),
    ),
    "likee": Site(
        "Likee",
        "likee.video www.likee.video",
        "likee",
        "likee.video like-video.com likeevideo.com",
    ),
}
PUBLIC_VIDEO_SOURCES = {key: site.title for key, site in SITES.items()}
_HOSTS = {host: key for key, site in SITES.items() for host in site.hosts.split()}
MAX_ITEMS = 20


@dataclass(frozen=True, slots=True)
class Target:
    key: str
    url: str
    external_id: str
    short: bool = False


def parse_url(url: str) -> Target:
    if len(url) > 4096 or "\\" in url or any(ord(c) < 33 for c in url):
        raise ValueError("Invalid post URL")
    parts = urlsplit(url)
    host = parts.netloc.lower()
    key = _HOSTS.get(host)
    if not key or parts.scheme not in {"http", "https"}:
        raise ValueError("Unsupported host")
    path = parts.path.removesuffix("/")
    query = parse_qs(parts.query, max_num_fields=64)
    if (
        host in {"vm.tiktok.com", "vt.tiktok.com", "pin.it", "fb.watch", "b23.tv"}
        or (key == "tiktok" and path.startswith("/t/"))
        or (key == "facebook" and path.startswith("/share/"))
    ):
        if re.fullmatch(r"/(?:t/|share/[vr]/)?[A-Za-z0-9_-]{3,96}", path):
            return Target(key, f"https://{host}{path}/", path.rsplit("/", 1)[1], short=True)
        raise ValueError("Invalid share link")
    if key == "vk":
        if path == "/video_ext.php" and "oid" in query and "id" in query:
            path = f"/video{query['oid'][0]}_{query['id'][0]}"
        elif "z" in query:
            path = "/" + query["z"][0].lstrip("/").split("/")[0]
        if m := re.fullmatch(r"/(video|clip)(-?\d{1,15}_\d{1,15})", path, re.ASCII):
            return Target(key, f"https://vk.com/{m[1]}{m[2]}", m[2])
    elif key == "tiktok":
        if m := re.fullmatch(r"/(@[A-Za-z0-9_.-]{1,128}|share)/video/([0-9]{5,25})", path):
            return Target(key, f"https://www.tiktok.com{path}", m[2])
    elif key == "twitter":
        if m := re.fullmatch(
            r"/(?:(?:[A-Za-z0-9_]{1,20}|i/web)/status|statuses)/([0-9]{1,22})(?:/(?:video|photo)/[1-4])?",
            path,
        ):
            return Target(key, f"https://x.com/i/status/{m[1]}", m[1])
    elif key == "rutube":
        if m := re.fullmatch(r"/(?:video|(?:play/)?embed)/([a-zA-Z0-9]{32})", path):
            return Target(key, f"https://rutube.ru/video/{m[1].lower()}/", m[1].lower())
    elif key == "vimeo":
        if m := re.fullmatch(r"/(?:video/)?([0-9]{1,20})", path):
            return Target(key, f"https://vimeo.com/{m[1]}", m[1])
    elif key == "twitch":
        if host != "clips.twitch.tv" and (m := re.fullmatch(r"/videos/([0-9]{1,20})", path)):
            return Target(key, f"https://www.twitch.tv/videos/{m[1]}", m[1])
        pattern = (
            r"/([A-Za-z0-9_-]{3,128})"
            if host == "clips.twitch.tv"
            else r"/(?:[A-Za-z0-9_]+/)?clip/([A-Za-z0-9_-]{3,128})"
        )
        if m := re.fullmatch(pattern, path):
            return Target(key, f"https://clips.twitch.tv/{m[1]}", m[1])
    elif key == "reddit":
        pattern = (
            r"/([a-z0-9]{3,20})"
            if host == "redd.it"
            else r"/(?:(?:r|user)/[A-Za-z0-9_-]+/)?comments/([a-z0-9]{3,20})(?:/[^/]+)?"
        )
        if m := re.fullmatch(pattern, path):
            return Target(key, f"https://www.reddit.com/comments/{m[1]}/", m[1])
    elif key == "facebook":
        if path in {"/watch", "/video.php"}:
            path = "/videos/" + query.get("v", [""])[0]
        if m := re.fullmatch(r"/(?:reel|(?:[\w.-]+/)?videos)/([0-9]{1,24})", path, re.ASCII):
            return Target(key, f"https://www.facebook.com/watch/?v={m[1]}", m[1])
    elif key == "dailymotion":
        pattern = (
            r"/([A-Za-z0-9]+)"
            if host == "dai.ly"
            else r"/(?:embed/)?video/([A-Za-z0-9]+)(?:_[^/]+)?"
        )
        if m := re.fullmatch(pattern, path):
            return Target(key, f"https://www.dailymotion.com/video/{m[1]}", m[1])
    elif key == "ok":
        if m := re.fullmatch(r"/video(?:embed)?/([0-9]{1,24})", path):
            return Target(key, f"https://ok.ru/video/{m[1]}", m[1])
    elif key == "threads":
        if m := re.fullmatch(r"/(?:(?:@[A-Za-z0-9_.]{1,64}/)?post|t)/([A-Za-z0-9_-]{3,64})", path):
            return Target(key, f"https://www.threads.com{path}", m[1])
    elif key == "pinterest":
        if m := re.fullmatch(r"/pin/(?:[\w-]+--)?([0-9]{1,25})", path):
            return Target(key, f"https://www.pinterest.com/pin/{m[1]}/", m[1])
    elif key == "bilibili":
        if m := re.fullmatch(r"/video/(BV[A-Za-z0-9]{10}|av[0-9]{1,20})", path):
            return Target(key, f"https://www.bilibili.com/video/{m[1]}", m[1])
    elif key == "likee":
        if m := re.fullmatch(r"/(?:@?[A-Za-z0-9_.-]+/video|v)/([A-Za-z0-9_]{2,40})", path):
            return Target(key, f"https://likee.video{path}", m[1])
    raise ValueError("Unsupported post URL")
