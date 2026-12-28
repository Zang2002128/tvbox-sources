# coding=utf-8
"""
ZIP0（zip0.com）— 归零box / TVBox Python 源

站点是官方公开检索站，提供 OpenAPI（/.well-known/openapi.json，
title = "ZIP0 Public Media Discovery API"），页面明写
「本站不存储视频文件，仅供检索公开接口。请支持正版内容。」

链路：
  搜索    GET /api/videos/search?query=<kw>&page=<n>&limit=<n>
          → data[].url 形如 /watch?source=<src>&id=<id>&episode=1
  详情    抓该播放页 → episodes:[{name:"第N集",url:"<m3u8>"}] + og:image 封面
  播放    episodes 里的 url 就是 m3u8 直链 ⇒ parse=0，不用解析器
"""

import re
import json
import requests
from urllib.parse import quote

try:
    from concurrent.futures import ThreadPoolExecutor
except ImportError:
    ThreadPoolExecutor = None

try:
    from base.spider import Spider
except ImportError:
    class Spider:
        def init(self, extend=""):
            pass


HOST = "https://zip0.com"
API = HOST + "/api/videos/search"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
TIMEOUT = 20
PIC_TIMEOUT = 5
PIC_WORKERS = 8

CATEGORIES = [
    ("电影", "电影"),
    ("电视剧", "电视剧"),
    ("短剧", "短剧"),
    ("综艺", "综艺"),
    ("纪录片", "纪录片"),
    ("体育", "体育"),
]

HEADERS = {"User-Agent": UA, "Accept": "application/json,text/plain,*/*"}

_session = requests.Session()
_session.headers.update(HEADERS)
_session.verify = False


def _get(url, **kw):
    if not url:
        return ""
    try:
        r = _session.get(url, timeout=TIMEOUT, **kw)
        r.encoding = "utf-8"
        return r.text
    except Exception:
        return ""


def _get_json(url, **kw):
    t = _get(url, **kw)
    if not t:
        return None
    try:
        return json.loads(t)
    except Exception:
        return None


def _pg(pg):
    try:
        v = int(pg)
        return v if v > 0 else 1
    except Exception:
        return 1


def _clean(s):
    return (s or "").strip()


def _search(keyword, page=1, limit=20):
    url = f"{API}?query={quote(keyword)}&page={page}&limit={limit}"
    d = _get_json(url)
    if not d or not d.get("success"):
        return [], {}
    return d.get("data") or [], d.get("pagination") or {}


def _split_src_id(url):
    m = re.search(r"[?&]source=([A-Za-z0-9_\-]+)", url or "")
    n = re.search(r"[?&]id=(\d+)", url or "")
    return (m.group(1) if m else None), (n.group(1) if n else None)


def _watch_url(src, vid, episode=1):
    return f"{HOST}/watch?source={src}&id={vid}&episode={episode}"


def _to_vod(item):
    url = item.get("url") or ""
    src, vid = _split_src_id(url)
    if src and vid:
        vod_id = f"{src}@{vid}"
    else:
        vod_id = vid or url
    return {
        "vod_id": vod_id,
        "vod_name": _clean(item.get("title")),
        "vod_pic": "",
        "vod_remarks": _clean(item.get("remarks") or ""),
        "vod_year": _clean(str(item.get("year") or "")),
        "vod_area": _clean(item.get("area") or ""),
        "vod_actor": _clean(item.get("actors") or ""),
        "vod_director": _clean(item.get("director") or ""),
        "vod_type": _clean(item.get("category") or ""),
        "vod_score": _clean(str(item.get("score") or "")),
    }


def _fetch_pic(vod):
    src, vid = _parse_vod_id(vod.get("vod_id"))
    if not src or not vid:
        return
    try:
        r = requests.get(_watch_url(src, vid), headers={"User-Agent": UA},
                         timeout=PIC_TIMEOUT, verify=False)
        r.encoding = "utf-8"
        html = r.text
    except Exception:
        return
    m = re.search(r'<meta property="og:image"[^>]*content="([^"]*)"', html)
    if m:
        vod["vod_pic"] = m.group(1).strip()


def _fill_pics(vods):
    if not vods:
        return vods
    if ThreadPoolExecutor is None:
        for v in vods:
            try:
                _fetch_pic(v)
            except Exception:
                pass
        return vods
    try:
        with ThreadPoolExecutor(max_workers=PIC_WORKERS) as ex:
            list(ex.map(lambda v: _safe_fetch(v), vods))
    except Exception:
        pass
    return vods


def _safe_fetch(v):
    try:
        _fetch_pic(v)
    except Exception:
        pass


def _parse_vod_id(vod_id):
    s = str(vod_id or "")
    if "@" in s:
        a, b = s.split("@", 1)
        return a, b
    return None, (s if s.isdigit() else None)


_EP_BLOCK_RE = re.compile(r'episodes:\s*(\[.*?\])\s*(?:,|\})', re.S)
_M3U8_RE = re.compile(r'https?://[A-Za-z0-9._\-/]+\.m3u8[^"\'\s\\]*')


def _parse_watch_page(url):
    html = _get(url)
    if not html:
        return "", "", "", []

    title = ""
    mh = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S)
    if mh:
        title = _clean(re.sub(r'<[^>]+>', '', mh.group(1)))
    if not title:
        m = re.search(r'<title>(.*?)\s*第\s*\d+\s*集在线播放', html, re.S)
        if m:
            title = _clean(m.group(1))
    if not title:
        m2 = re.search(r'<title>(.*?)</title>', html, re.S)
        title = _clean(m2.group(1)).split("｜")[0] if m2 else ""

    desc = ""
    m3 = re.search(r'<meta property="og:description"[^>]*content="([^"]*)"', html)
    if m3:
        desc = _clean(m3.group(1))

    pic = ""
    mp = re.search(r'<meta property="og:image"[^>]*content="([^"]*)"', html)
    if mp:
        pic = _clean(mp.group(1))

    eps = []
    seen = set()
    blk = _EP_BLOCK_RE.search(html)
    if blk:
        try:
            raw = re.sub(r'([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:', r'\1"\2":', blk.group(1))
            for it in json.loads(raw):
                name = _clean(it.get("name") or "")
                u = _clean(it.get("url") or "")
                if u and u not in seen:
                    seen.add(u)
                    eps.append((name, u))
        except Exception:
            eps = []

    if not eps:
        for i, u in enumerate(_M3U8_RE.findall(html), 1):
            if u not in seen:
                seen.add(u)
                eps.append((f"第{i}集", u))

    return title, desc, pic, eps


class Spider(Spider):

    def getName(self):
        return "ZIP0影视"

    def init(self, extend=""):
        return None

    def getDependence(self):
        return []

    def homeContent(self, filter=False):
        classes = [{"type_id": kw, "type_name": nm} for nm, kw in CATEGORIES]
        try:
            items, _ = _search("电影", page=1, limit=20)
            vods = [_to_vod(it) for it in items]
            _fill_pics(vods)
        except Exception:
            vods = []
        return {"class": classes, "list": vods, "filters": {}}

    def homeVideoContent(self):
        try:
            items, _ = _search("电视剧", page=1, limit=20)
            vods = [_to_vod(it) for it in items]
            _fill_pics(vods)
            return {"list": vods}
        except Exception:
            return {"list": []}

    def categoryContent(self, tid, pg=1, filter=False, extend=None):
        pg = _pg(pg)
        try:
            items, pagination = _search(tid or "电影", page=pg, limit=20)
            vods = [_to_vod(it) for it in items]
            _fill_pics(vods)
            pages = pagination.get("pages") or (pg + 1 if len(vods) >= 20 else pg)
            total = pagination.get("total") or len(vods)
        except Exception:
            vods, pages, total = [], pg, 0
        return {"list": vods, "page": pg, "pagecount": pages,
                "limit": 20, "total": total}

    def searchContent(self, key, quick=False, pg="1"):
        pg = _pg(pg)
        try:
            items, pagination = _search(key, page=pg, limit=20)
            vods = [_to_vod(it) for it in items]
            _fill_pics(vods)
            pages = pagination.get("pages") or (pg + 1 if len(vods) >= 20 else pg)
            total = pagination.get("total") or len(vods)
        except Exception:
            vods, pages, total = [], pg, 0
        return {"list": vods, "page": pg, "pagecount": pages,
                "limit": 20, "total": total}

    def detailContent(self, ids):
        try:
            if not ids:
                return {"list": []}
            raw = str(ids[0]) if isinstance(ids, (list, tuple)) else str(ids)
            src, vid = _parse_vod_id(raw)
            if not vid:
                return {"list": []}
            watch = _watch_url(src or "dyttzy", vid)
            title, desc, pic, eps = _parse_watch_page(watch)
            if not eps:
                return {"list": []}
            play_url = "#".join(f"{name}${u}" for name, u in eps)
            return {"list": [{
                "vod_id": raw,
                "vod_name": title or f"视频{vid}",
                "vod_pic": pic,
                "vod_content": desc,
                "vod_play_from": "ZIP0",
                "vod_play_url": play_url,
            }]}
        except Exception:
            return {"list": []}

    def playerContent(self, flag, id, vipFlags):
        url = (id or "").strip()
        if url.startswith("http") and ".m3u8" not in url.lower() and "/watch" in url:
            _, _, _, eps = _parse_watch_page(url)
            url = eps[0][1] if eps else ""
        return {
            "parse": 0,
            "playUrl": "",
            "url": url,
            "header": {"User-Agent": UA, "Referer": HOST + "/"},
            "format": "application/vnd.apple.mpegurl" if ".m3u8" in url.lower() else "",
        }

    def localProxy(self, param):
        return [404, "text/plain", b"", {}]

    def destroy(self):
        pass
