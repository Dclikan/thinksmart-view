#!/usr/bin/env python3
"""汽水音乐 (Soda Music / Qishui) 全栈适配模块。

支持双模式无缝运行：
1. 独立 API 服务模式（推荐）：通过配置 qishui_api_base（如 http://192.168.x.x:3300 或 http://127.0.0.1:3300）
   对接 guowenye/qishui-api 等独立服务，支持完整 PC 签名（X-Helios/X-Medusa）、扫码登录、个人歌单与高品质音频。
2. 本机纯 Python 直连兜底模式：未配置外部 API 或外部服务不可达时，自动回退直连汽水上游接口
   （api.qishui.com / beta-luna.douyin.com / music.douyin.com），支持抖音扫码登录、发现页推荐歌单、
   歌单详情、H5 SEO 曲目与歌词、以及本地 spade_a -> AES-128-CTR 密钥解析（配合 ffmpeg -decryption_key 流式解密）。
"""
import base64
import contextlib
import hashlib
import io
import json
import logging
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger('qqmusic')

UA_WEB = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
)
UA_APP = 'Luna/19.1.0 Android'
UA_PC = 'LunaPC/3.0.0(290101097)'

LUNA_API_HOST = 'https://beta-luna.douyin.com'
PC_API_HOST = 'https://api.qishui.com'
MUSIC_SHARE_HOST = 'https://music.douyin.com'

PASSPORT_FIXED = {
    'aid': '386088',
    'passport_jssdk_version': '2.4.13',
    'passport_jssdk_type': 'normal',
    'is_from_ttaccountsdk': '1',
    'next': 'https://api.qishui.com',
    'need_logo': 'false',
    'need_short_url': 'false',
    'is_frontier': 'true',
    'is_new_login': '1',
    'iid': '27960026095955',
    'version_code': '30020100',
}

# 汽水音乐官方场景模式列表（对应手机 App「模式」选择，id 即官方 scene_mode_id / radio_id）
TOPLISTS = [
    {'id': 9,  'name': '🎵 抖音漫游', 'desc': '抖音热门与潮流金曲漫游推荐', 'sub': 'scene_mode_douyin_roam'},
    {'id': 4,  'name': '🌙 深夜 EMO', 'desc': '夜深人静时的情绪共鸣单曲', 'sub': 'scene_mode_emo'},
    {'id': 8,  'name': '😴 助眠模式', 'desc': '轻柔舒缓的睡前助眠音乐流', 'sub': 'scene_mode_bedtime'},
    {'id': 7,  'name': '🎧 DJ模式',   'desc': '动感节拍与热门 DJ 混音', 'sub': 'scene_mode_dj'},
    {'id': 3,  'name': '🍃 Chill 放松', 'desc': '轻松慵懒的午后放松氛围', 'sub': 'scene_mode_chill'},
    {'id': 2,  'name': '🏃 动感健身', 'desc': '高燃节拍助力运动与健身', 'sub': 'scene_mode_sport'},
    {'id': 1,  'name': '🚇 通勤必听', 'desc': '上下班路上的节奏好歌', 'sub': 'scene_mode_commute'},
    {'id': 6,  'name': '📖 专注模式', 'desc': '适合学习、阅读与深度专注', 'sub': 'scene_mode_focus'},
    {'id': 16, 'name': '📻 怀旧老歌', 'desc': '经典华语与时代记忆金曲', 'sub': 'scene_mode_nostalgic'},
    {'id': 10, 'name': '🇭🇰 粤语',     'desc': '经典与流行粤语金曲电台', 'sub': 'scene_mode_cantonese'},
    {'id': 12, 'name': '🏮 国风',     'desc': '古韵国风与东方美学旋律', 'sub': 'scene_mode_chinese_style'},
    {'id': 15, 'name': '🌍 欧美',     'desc': '欧美流行与热单精选', 'sub': 'scene_mode_english'},
    {'id': 25, 'name': '🎹 轻音乐',   'desc': '纯净无词的轻音乐与钢琴曲', 'sub': 'scene_mode_non_vocal'},
    {'id': 21, 'name': '☀️ 治愈',     'desc': '温暖人心的治愈系旋律', 'sub': 'scene_mode_heal'},
    {'id': 5,  'name': '🎉 快乐时光', 'desc': '明快欢愉的好心情单曲', 'sub': 'scene_mode_happy'},
    {'id': 24, 'name': '🎤 说唱',     'desc': '华语与欧美潮流说唱节拍', 'sub': 'scene_mode_rap'},
    {'id': 29, 'name': '🎸 民谣',     'desc': '温柔走心的吉他与民谣故事', 'sub': 'scene_mode_folk'},
    {'id': 11, 'name': '⚡ 电音',     'desc': '电子节拍与律动精选', 'sub': 'scene_mode_electronic'},
    {'id': 31, 'name': '🎙️ KTV必点',  'desc': '经典传唱 KTV 必点金曲', 'sub': 'scene_mode_ktv'},
    {'id': 14, 'name': '🌊 沉浸0.8x', 'desc': '慢速沉浸氛围感 0.8x 版本', 'sub': 'scene_mode_slow_motion'},
    {'id': 18, 'name': '🍷 小酒馆',   'desc': '微醺爵士与深夜小酒馆氛围', 'sub': 'scene_mode_drunk'},
    {'id': 22, 'name': '🇰🇷 K-pop',    'desc': '韩流人气偶像与热门新曲', 'sub': 'scene_mode_kpop'},
    {'id': 30, 'name': '🇯🇵 日语',     'desc': 'J-Pop 与动漫人气金曲', 'sub': 'scene_mode_jpop'},
    {'id': 33, 'name': '🚗 驾车',     'desc': '公路兜风与夜间驾驶歌单', 'sub': 'scene_mode_car_mode'},
]

# 兼容旧版数字榜单 ID（如语音点播“热歌榜/新歌榜”时无缝映射到对应汽水模式）
_LEGACY_TOP_ID_MAP = {
    26: 9,   # 热歌榜 -> 抖音漫游
    62: 7,   # 飙升榜 -> DJ模式
    27: 5,   # 新歌榜 -> 快乐时光
    59: 10,  # 香港地区榜 -> 粤语
    61: 16,  # 台湾地区榜 -> 怀旧老歌
    17: 30,  # 日本榜 -> 日语
}

_TOPLIST_BY_ID = {x['id']: x for x in TOPLISTS}

_FAVS_PATH = Path('/home/ubuntu/.config/thinksmart-qqmusic/qishui_favs.json')
_FAVS_LOCK = threading.Lock()
_QR_LOCK = threading.Lock()
_QR_SESSIONS = {}
_CACHE_LOCK = threading.Lock()
_DISCOVER_CACHE = {'ts': 0.0, 'playlists': []}
_TOPLIST_CACHE = {}
_USER_PL_CACHE = {'ts': 0.0, 'key': '', 'playlists': []}
_SMARTBOX_CACHE = {}

_DEVICE_ID = ''.join(str(random.randint(0, 9)) for _ in range(16))
_INSTALL_ID = ''.join(str(random.randint(0, 9)) for _ in range(16))

_LOCAL_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DEFAULT_OPENER = urllib.request.build_opener()

# 由宿主 thinksmart-qqmusic.py 注入的读写配置回调（默认提供独立文件读写以便单独测试）
_load_cfg_fn = None
_save_cfg_fn = None
_search_hm_cb = None


def configure_hooks(load_config_fn=None, save_config_fn=None, search_has_more_cb=None, favs_path: Path = None):
    global _load_cfg_fn, _save_cfg_fn, _search_hm_cb, _FAVS_PATH
    if load_config_fn is not None:
        _load_cfg_fn = load_config_fn
    if save_config_fn is not None:
        _save_cfg_fn = save_config_fn
    if search_has_more_cb is not None:
        _search_hm_cb = search_has_more_cb
    if favs_path is not None:
        _FAVS_PATH = Path(favs_path)


def _get_cfg() -> dict:
    if _load_cfg_fn is not None:
        return _load_cfg_fn()
    return {}


def _put_cfg(cfg: dict):
    if _save_cfg_fn is not None:
        _save_cfg_fn(cfg)


def get_api_base(cfg: dict = None) -> str:
    c = cfg if isinstance(cfg, dict) else _get_cfg()
    raw = str(c.get('qishui_api_base') or os.environ.get('QISHUI_API_BASE') or '').strip().rstrip('/')
    if raw and re.match(r'^https?://', raw, re.I):
        return raw
    return ''


def _get_sessionid(cfg: dict = None) -> str:
    c = cfg if isinstance(cfg, dict) else _get_cfg()
    sid = str(c.get('qishui_sessionid') or '').strip()
    if sid:
        return sid
    ck = str(c.get('cookies_str') or '')
    m = re.search(r'(?:^|;\s*)sessionid=([^;\s]+)', ck, re.I)
    return m.group(1).strip() if m else ''


def _get_cookie_header(cfg: dict = None) -> str:
    c = cfg if isinstance(cfg, dict) else _get_cfg()
    ck = str(c.get('cookies_str') or '').strip()
    sid = str(c.get('qishui_sessionid') or '').strip()
    if ck:
        if sid and 'sessionid=' not in ck.lower():
            return f'sessionid={sid}; {ck}'
        return ck
    if sid:
        return f'sessionid={sid}'
    return ''


def _default_quality_label(cfg: dict = None) -> str:
    c = cfg if isinstance(cfg, dict) else _get_cfg()
    ql = str(c.get('quality_level') or 'lossless').lower()
    if ql == 'standard':
        return '标准 128k'
    if ql == 'hq':
        return 'HQ 高品质'
    return 'SQ 极高音质'


# ==============================================================================
# 1. Spade_A -> AES-128 Hex Key 解密（用于 ffmpeg -decryption_key 流式解密）
# ==============================================================================

def _decode_base36(cp: int) -> int:
    if 48 <= cp <= 57:
        return cp - 48
    if 97 <= cp <= 122:
        return cp - 97 + 10
    return 0xFF


def _bit_count(n: int) -> int:
    return bin(n & 0xFFFFFFFF).count('1')


def _decrypt_spade_inner(spade_key: bytes) -> bytes:
    buf = bytes([0xFA, 0x55]) + spade_key
    out = bytearray(len(spade_key))
    for i, b in enumerate(spade_key):
        val = (b ^ buf[i]) - _bit_count(i) - 21
        while val < 0:
            val += 0xFF
        out[i] = val & 0xFF
    return bytes(out)


def decrypt_spade_a(spade_a: str) -> str:
    """将汽水音乐下发的 spade_a 解码为 32 位十六进制 AES-128 密钥；无效则返回空串。"""
    s = str(spade_a or '').strip()
    if not s:
        return ''
    if re.fullmatch(r'[0-9a-fA-F]{32}', s):
        return s.lower()
    try:
        raw = base64.b64decode(s)
        n = len(raw)
        if n < 3:
            return ''
        pad_len = (raw[0] ^ raw[1] ^ raw[2]) - 48
        if pad_len < 0 or n < pad_len + 2:
            return ''
        inner = raw[1:n - pad_len]
        decoded = _decrypt_spade_inner(inner)
        if not decoded:
            return ''
        skip = _decode_base36(decoded[0])
        msg_len = n - pad_len - 2
        end_idx = 1 + msg_len - skip
        if end_idx <= 1 or end_idx > len(decoded):
            return ''
        hex_key = decoded[1:end_idx].decode('utf-8', errors='ignore').strip()
        return hex_key.lower() if re.fullmatch(r'[0-9a-fA-F]{32}', hex_key) else ''
    except Exception:
        return ''


# ==============================================================================
# 2. HTTP 工具（支持对接独立 qishui-api 与直连汽水上游）
# ==============================================================================

def _is_local_url(url: str) -> bool:
    try:
        host = (urllib.parse.urlsplit(url).hostname or '').lower()
        return host in ('127.0.0.1', 'localhost', '::1')
    except Exception:
        return False


def _http_request(
    url: str,
    method: str = 'GET',
    params: dict = None,
    json_body: dict = None,
    form_body: dict = None,
    headers: dict = None,
    timeout: float = 10.0,
) -> tuple[int, dict, bytes]:
    if params:
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        sep = '&' if '?' in url else '?'
        url = f'{url}{sep}{qs}'
    hdrs = dict(headers or {})
    data = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/json; charset=utf-8')
    elif form_body is not None:
        data = urllib.parse.urlencode(form_body).encode('utf-8')
        hdrs.setdefault('Content-Type', 'application/x-www-form-urlencoded')
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    opener = _LOCAL_NO_PROXY_OPENER if _is_local_url(url) else _DEFAULT_OPENER
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, 'status', 200)
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            set_cookies = resp.headers.get_all('Set-Cookie') or []
            if set_cookies:
                resp_hdrs['set-cookie-list'] = set_cookies
            return status, resp_hdrs, resp.read(4 * 1024 * 1024)
    except urllib.error.HTTPError as he:
        body = b''
        with contextlib.suppress(Exception):
            body = he.read(512 * 1024)
        resp_hdrs = {k.lower(): v for k, v in (he.headers.items() if he.headers else [])}
        he.close()
        return int(getattr(he, 'code', 500)), resp_hdrs, body


def _api_call(
    path: str,
    method: str = 'GET',
    params: dict = None,
    json_body: dict = None,
    with_auth: bool = False,
    timeout: float = 10.0,
) -> dict | None:
    """调用用户配置的独立 qishui-api 服务；未配置或失败时返回 None 以触发本机兜底。"""
    cfg = _get_cfg()
    base = get_api_base(cfg)
    if not base:
        return None
    hdrs = {'User-Agent': UA_WEB}
    if with_auth:
        ck = _get_cookie_header(cfg)
        if ck:
            hdrs['Cookie'] = ck
        sid = _get_sessionid(cfg)
        if sid and method.upper() == 'POST':
            json_body = dict(json_body or {})
            json_body.setdefault('sessionid', sid)
    try:
        status, _, raw = _http_request(
            f'{base}{path}',
            method=method,
            params=params,
            json_body=json_body,
            headers=hdrs,
            timeout=timeout,
        )
        if status >= 500 or not raw:
            return None
        parsed = json.loads(raw.decode('utf-8', errors='replace'))
        if not isinstance(parsed, dict):
            return None
        if parsed.get('code') == 0 and 'data' in parsed:
            return parsed.get('data') if isinstance(parsed.get('data'), dict) else {'value': parsed.get('data')}
        if status == 200 and 'code' not in parsed:
            return parsed
        return None
    except Exception as e:
        log.debug('qishui-api %s %s fallback: %s', method, path, e)
        return None


def _pc_headers(cfg: dict = None) -> dict:
    c = cfg if isinstance(cfg, dict) else _get_cfg()
    h = {
        'User-Agent': UA_PC,
        'Content-Type': 'application/json; charset=utf-8',
    }
    xh = str(c.get('qishui_x_helios') or os.environ.get('QISHUI_X_HELIOS') or '').strip()
    xm = str(c.get('qishui_x_medusa') or os.environ.get('QISHUI_X_MEDUSA') or '').strip()
    if xh:
        h['X-Helios'] = xh
    if xm:
        h['X-Medusa'] = xm
    ck = _get_cookie_header(c)
    if ck:
        h['Cookie'] = ck
    return h


def _app_headers(cfg: dict = None) -> dict:
    """beta-luna.douyin.com 的公开/发现/场景模式接口不可携带 PC sessionid，否则触发 1000006 风控。"""
    return {
        'User-Agent': UA_APP,
        'Content-Type': 'application/json; charset=utf-8',
    }


def _web_headers(cfg: dict = None, cookie: str = '') -> dict:
    h = {'User-Agent': UA_WEB}
    ck = cookie or _get_cookie_header(cfg)
    if ck:
        h['Cookie'] = ck
    return h


# ==============================================================================
# 3. 通用数据规范化（转换为 ThinkSmart 标准 Track / Playlist 结构）
# ==============================================================================

def _pick_url(val) -> str:
    if not val:
        return ''
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list):
        for item in val:
            u = _pick_url(item)
            if u:
                return u
        return ''
    if isinstance(val, dict):
        urls = val.get('urls')
        uri = str(val.get('uri') or '')
        if isinstance(urls, list) and urls:
            first = str(urls[0] or '')
            if first:
                return f'{first}{uri}' if (uri and not first.endswith(uri)) else first
        for k in ('url', 'cover_url', 'coverURL', 'template', 'uri'):
            u = val.get(k)
            if isinstance(u, str) and u.startswith(('http://', 'https://')):
                return u
    return ''


def _normalize_duration(raw_dur) -> int:
    try:
        d = float(raw_dur or 0)
    except (TypeError, ValueError):
        return 0
    if d <= 0:
        return 0
    # 汽水接口常返回毫秒（如 245000），大于 7200 视为毫秒转秒
    if d > 7200:
        d = d / 1000.0
    return max(1, int(round(d)))


def _extract_artists_str(raw_artists, fallback: str = '') -> str:
    if isinstance(raw_artists, str) and raw_artists.strip():
        return raw_artists.strip()
    names = []
    if isinstance(raw_artists, list):
        for a in raw_artists:
            if isinstance(a, str) and a.strip():
                names.append(a.strip())
            elif isinstance(a, dict):
                nm = (
                    a.get('name')
                    or a.get('simple_display_name')
                    or (a.get('user_info') or {}).get('nickname')
                    or ''
                )
                nm = str(nm).strip()
                if nm and nm not in names:
                    names.append(nm)
    return ' / '.join(names) if names else (fallback or '未知歌手')


def format_qishui_track(raw: dict, default_q: str = None) -> dict | None:
    """将任意汽水 track/feed_item 结构规范化为 ThinkSmart 播放器标准 track 字典。"""
    if not isinstance(raw, dict):
        return None
    # 解包 feed item / track_wrapper / entity
    t = raw
    if 'track' in t and isinstance(t['track'], dict):
        t = t['track']
    elif 'entity' in t and isinstance(t['entity'], dict):
        ent = t['entity']
        if isinstance(ent.get('track_wrapper'), dict) and isinstance(ent['track_wrapper'].get('track'), dict):
            t = ent['track_wrapper']['track']
        elif isinstance(ent.get('track'), dict):
            t = ent['track']

    tid = str(t.get('id') or t.get('track_id') or t.get('mid') or '').strip()
    title = str(t.get('name') or t.get('title') or t.get('trackName') or '').strip()
    if not tid or not title:
        return None

    album = t.get('album') if isinstance(t.get('album'), dict) else {}
    album_name = str(album.get('name') or t.get('album_name') or '').strip()
    cover = (
        _pick_url(t.get('cover_url'))
        or _pick_url(t.get('coverURL'))
        or _pick_url(t.get('cover'))
        or _pick_url(album.get('cover_url'))
        or _pick_url(album.get('url_cover'))
        or _pick_url(album.get('coverURL'))
    )
    artist = _extract_artists_str(t.get('artists'), str(t.get('artist') or t.get('artist_name') or '').strip())
    dur = _normalize_duration(t.get('duration') or t.get('duration_ms'))
    # 判断是否 VIP / 限免
    vip = bool(t.get('only_vip_playable') or t.get('is_vip') or (t.get('raw') or {}).get('only_vip_playable'))
    dq = default_q or _default_quality_label()

    return {
        'mid': tid,
        'media_mid': str(t.get('vid') or tid),
        'title': title,
        'artist': artist,
        'album': album_name,
        'cover': cover,
        'thumb': cover,
        'duration': dur,
        'vip': vip,
        'source': '汽水音乐',
        'quality': dq,
        'url': None,
        'is_local': False,
        'is_live': False,
        'radio_id': '',
        'desc': '',
    }


def extract_track_id(text: str) -> str:
    s = str(text or '').strip()
    if not s:
        return ''
    if re.fullmatch(r'\d{10,24}', s):
        return s
    m = re.search(r'(?:track_id|song_id|item_id)=([0-9]{10,24})', s)
    if m:
        return m.group(1)
    m2 = re.search(r'/(?:track|song)/([0-9]{10,24})', s)
    if m2:
        return m2.group(1)
    return ''


def extract_playlist_id(text: str) -> str:
    s = str(text or '').strip()
    if not s:
        return ''
    if re.fullmatch(r'\d{10,24}', s):
        return s
    m = re.search(r'playlist_id=([0-9]{10,24})', s)
    if m:
        return m.group(1)
    m2 = re.search(r'/playlist/([0-9]{10,24})', s)
    if m2:
        return m2.group(1)
    return ''


def _find_first_by_keys(obj, keys: set, depth: int = 0):
    if obj is None or depth > 8:
        return None
    if isinstance(obj, list):
        for item in obj:
            res = _find_first_by_keys(item, keys, depth + 1)
            if res is not None and res != '':
                return res
        return None
    if not isinstance(obj, dict):
        return None
    for k, v in obj.items():
        nk = str(k).replace('_', '').replace('-', '').lower()
        if nk in keys and v is not None and v != '':
            return v
    for v in obj.values():
        res = _find_first_by_keys(v, keys, depth + 1)
        if res is not None and res != '':
            return res
    return None


def _extract_balanced_json(text: str, start_idx: int) -> str:
    depth = 0
    in_str = False
    esc = False
    for idx in range(start_idx, len(text)):
        ch = text[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return text[start_idx:idx + 1]
    return ''


def _parse_share_page_song(url: str) -> dict | None:
    """解析汽水音乐分享页（含短链重定向）中的 _ROUTER_DATA。"""
    try:
        status, _, raw = _http_request(url, headers=_web_headers(), timeout=10.0)
        if status >= 400 or not raw:
            return None
        html_text = raw.decode('utf-8', errors='replace')
        marker = html_text.find('_ROUTER_DATA')
        if marker < 0:
            return None
        brace = html_text.find('{', marker)
        if brace < 0:
            return None
        js = _extract_balanced_json(html_text, brace)
        if not js:
            return None
        router_data = json.loads(js)
        loader = router_data.get('loaderData') or {}
        audio_opt = None
        for cand in (
            loader.get('track_page'),
            loader.get('song_(id)/page'),
            loader.get('track_(id)/page'),
            *loader.values(),
        ):
            if isinstance(cand, dict) and isinstance(cand.get('audioWithLyricsOption'), dict):
                audio_opt = cand['audioWithLyricsOption']
                break
        if not audio_opt:
            return None
        return audio_opt
    except Exception as e:
        log.debug('qishui share page parse error: %s', e)
        return None


# ==============================================================================
# 4. 扫码登录 / 账号绑定 / 独立 API 地址配置 / 登出
# ==============================================================================

def _make_qr_data_uri(raw_qr: str) -> str:
    s = str(raw_qr or '').strip()
    if not s:
        return ''
    if s.startswith('data:image/'):
        return s
    # 如果上游已经返回 PNG 的纯 base64
    if s.startswith('iVBORw0KGgo'):
        return f'data:image/png;base64,{s}'
    # 如果是 URL，尝试使用本机 qrcode 库生成二维码 PNG
    if s.startswith(('http://', 'https://')):
        try:
            import qrcode
            img = qrcode.make(s)
            buf = io.BytesIO()
            img.save(buf, format='PNG')
            return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
        except Exception:
            return s
    return f'data:image/png;base64,{s}'


def _extract_sessionid_from_headers(hdrs: dict) -> str:
    candidates = list(hdrs.get('set-cookie-list') or [])
    if hdrs.get('set-cookie'):
        candidates.append(hdrs['set-cookie'])
    for val in candidates:
        m = re.search(r'(?:^|[;,]\s*)sessionid=([^;,\s]+)', str(val), re.I)
        if m:
            return m.group(1).strip()
    return ''


def _cookie_header_from_headers(hdrs: dict) -> str:
    candidates = list(hdrs.get('set-cookie-list') or [])
    if hdrs.get('set-cookie'):
        candidates.append(hdrs['set-cookie'])
    parts = []
    for val in candidates:
        p = str(val).split(';', 1)[0].strip()
        if p and '=' in p:
            parts.append(p)
    return '; '.join(parts)


def _fetch_profile_with_session(sessionid: str, extra_cookie: str = '') -> dict:
    """用 sessionid 拉取当前汽水账号资料。"""
    uid_fallback = sessionid[:12] if sessionid else ''
    profile = {
        'uin': uid_fallback,
        'uid': '',
        'userId': uid_fallback,
        'nick': '汽水用户',
        'nickname': '汽水用户',
        'vip': False,
        'isVip': False,
        'avatarUrl': '',
        'loginType': 'douyin',
        'provider': 'qishui',
    }
    # 1. 优先走独立 qishui-api
    data = _api_call('/auth/me', method='POST', json_body={'sessionid': sessionid}, with_auth=False, timeout=8.0)
    if isinstance(data, dict) and isinstance(data.get('profile'), dict):
        p = data['profile']
        if p.get('id') or p.get('nickname'):
            uid_s = str(p.get('id') or '')
            uin_s = str(p.get('douyin_id') or uid_s or uid_fallback)
            nick_s = str(p.get('nickname') or '汽水用户')
            vip_b = bool(p.get('is_vip'))
            profile.update({
                'uid': uid_s,
                'uin': uin_s,
                'userId': uin_s,
                'nick': nick_s,
                'nickname': nick_s,
                'vip': vip_b,
                'isVip': vip_b,
            })
            return profile

    # 2. 兜底直连 /luna/pc/me
    try:
        ck = f'sessionid={sessionid}' + (f'; {extra_cookie}' if extra_cookie else '')
        hdrs = _pc_headers()
        hdrs['Cookie'] = ck
        status, _, raw = _http_request(
            f'{PC_API_HOST}/luna/pc/me',
            method='GET',
            params={'aid': PASSPORT_FIXED['aid']},
            headers=hdrs,
            timeout=8.0,
        )
        if status == 200 and raw:
            body = json.loads(raw.decode('utf-8', errors='replace'))
            info = body.get('my_info') or body.get('user') or body
            if isinstance(info, dict) and (info.get('id') or info.get('nickname')):
                uid_s = str(info.get('id') or '')
                uin_s = str(info.get('douyin_id') or uid_s or uid_fallback)
                nick_s = str(info.get('nickname') or info.get('name') or '汽水用户')
                vip_b = bool(info.get('is_vip'))
                ava_s = _pick_url(info.get('medium_avatar_url') or info.get('thumb_avatar_url') or info.get('avatar_url'))
                profile.update({
                    'uid': uid_s,
                    'uin': uin_s,
                    'userId': uin_s,
                    'nick': nick_s,
                    'nickname': nick_s,
                    'vip': vip_b,
                    'isVip': vip_b,
                    'avatarUrl': ava_s,
                })
    except Exception as e:
        log.debug('qishui _fetch_profile_with_session direct err: %s', e)
    return profile


def qishui_qr_create(mode: str = 'douyin') -> dict:
    """创建汽水音乐（抖音 App 扫码）登录二维码。"""
    # 1. 优先走独立 qishui-api
    api_data = _api_call('/auth/qrcode', method='GET', timeout=10.0)
    if isinstance(api_data, dict) and api_data.get('token'):
        token = str(api_data['token'])
        qr_img = _make_qr_data_uri(api_data.get('qrcode') or api_data.get('qrcode_index_url') or '')
        with _QR_LOCK:
            _QR_SESSIONS[token] = {'ts': time.time(), 'via_api': True, 'cookie': ''}
        return {
            'ok': True,
            'mode': 'douyin',
            'qrsig': token,
            'qr_img': qr_img,
            'qr_image': qr_img,
            'qr_url': str(api_data.get('qrcode_index_url') or ''),
            'copywriting': str(api_data.get('copywriting') or '请使用抖音 App 扫码登录汽水音乐'),
        }

    # 2. 兜底直连抖音 Passport 二维码接口
    try:
        status, hdrs, raw = _http_request(
            f'{PC_API_HOST}/passport/web/get_qrcode/',
            method='GET',
            params={
                'passport_jssdk_version': PASSPORT_FIXED['passport_jssdk_version'],
                'passport_jssdk_type': PASSPORT_FIXED['passport_jssdk_type'],
                'is_from_ttaccountsdk': PASSPORT_FIXED['is_from_ttaccountsdk'],
                'aid': PASSPORT_FIXED['aid'],
                'next': PASSPORT_FIXED['next'],
                'need_logo': PASSPORT_FIXED['need_logo'],
                'need_short_url': PASSPORT_FIXED['need_short_url'],
                'is_new_login': PASSPORT_FIXED['is_new_login'],
            },
            headers={'User-Agent': UA_WEB},
            timeout=10.0,
        )
        body = json.loads(raw.decode('utf-8', errors='replace')) if raw else {}
        d = body.get('data') if isinstance(body.get('data'), dict) else body
        token = str(d.get('token') or '').strip()
        if not token:
            return {'ok': False, 'error': '获取汽水音乐登录二维码失败，请稍后重试或配置独立 qishui-api'}
        qr_img = _make_qr_data_uri(d.get('qrcode') or d.get('qrcode_index_url') or '')
        ck = _cookie_header_from_headers(hdrs)
        with _QR_LOCK:
            # 清理过期 token
            now = time.time()
            for k in [k for k, v in _QR_SESSIONS.items() if now - v.get('ts', 0) > 600]:
                _QR_SESSIONS.pop(k, None)
            _QR_SESSIONS[token] = {'ts': now, 'via_api': False, 'cookie': ck}
        return {
            'ok': True,
            'mode': 'douyin',
            'qrsig': token,
            'qr_img': qr_img,
            'qr_image': qr_img,
            'qr_url': str(d.get('qrcode_index_url') or ''),
            'copywriting': str(d.get('copywriting') or '请使用抖音 App 扫码登录汽水音乐'),
        }
    except Exception as e:
        log.warning('qishui_qr_create error: %s', e)
        return {'ok': False, 'error': f'二维码获取失败：{e}'}


def _save_login_session(sessionid: str, extra_cookie: str = '', login_type: str = 'douyin') -> dict:
    profile = _fetch_profile_with_session(sessionid, extra_cookie)
    profile['loginType'] = login_type
    cfg = _get_cfg()
    cfg['qishui_sessionid'] = sessionid
    cfg['cookies_str'] = f'sessionid={sessionid}' + (f'; {extra_cookie}' if extra_cookie else '')
    cfg['uin'] = profile.get('uin') or sessionid[:12]
    cfg['user_profile'] = profile
    _put_cfg(cfg)
    with _CACHE_LOCK:
        _USER_PL_CACHE['ts'] = 0.0
    return profile


def qishui_qr_check(token: str, mode: str = 'douyin') -> dict:
    """轮询汽水音乐扫码状态；status: waiting / scanned / ok / expired / error。"""
    tok = str(token or '').strip()
    if not tok:
        return {'ok': False, 'status': 'error', 'msg': '缺少二维码令牌'}
    with _QR_LOCK:
        sess = _QR_SESSIONS.get(tok) or {}

    raw_status = ''
    sessionid = ''
    extra_ck = ''

    if sess.get('via_api'):
        api_data = _api_call('/auth/qrcode/status', method='POST', json_body={'token': tok}, timeout=8.0)
        if isinstance(api_data, dict):
            raw_status = str(api_data.get('status') or '').strip().lower()
            auth = api_data.get('auth') if isinstance(api_data.get('auth'), dict) else {}
            sessionid = str(auth.get('sessionid') or '').strip()
    else:
        try:
            status_code, hdrs, raw = _http_request(
                f'{PC_API_HOST}/passport/web/check_qrconnect/',
                method='POST',
                params={
                    'passport_jssdk_version': PASSPORT_FIXED['passport_jssdk_version'],
                    'passport_jssdk_type': PASSPORT_FIXED['passport_jssdk_type'],
                    'is_from_ttaccountsdk': PASSPORT_FIXED['is_from_ttaccountsdk'],
                    'aid': PASSPORT_FIXED['aid'],
                    'iid': PASSPORT_FIXED['iid'],
                },
                form_body={
                    'need_logo': PASSPORT_FIXED['need_logo'],
                    'need_short_url': PASSPORT_FIXED['need_short_url'],
                    'is_frontier': PASSPORT_FIXED['is_frontier'],
                    'token': tok,
                    'is_new_login': PASSPORT_FIXED['is_new_login'],
                    'next': PASSPORT_FIXED['next'],
                },
                headers=_web_headers(cookie=sess.get('cookie', '')),
                timeout=8.0,
            )
            body = json.loads(raw.decode('utf-8', errors='replace')) if raw else {}
            d = body.get('data') if isinstance(body.get('data'), dict) else body
            raw_status = str(d.get('status') or '').strip().lower()
            sessionid = _extract_sessionid_from_headers(hdrs)
            extra_ck = _cookie_header_from_headers(hdrs)
        except Exception as e:
            log.warning('qishui_qr_check error: %s', e)
            return {'ok': False, 'status': 'error', 'msg': f'状态检查失败：{e}'}

    if raw_status in ('confirmed', '3', 'success'):
        with _QR_LOCK:
            _QR_SESSIONS.pop(tok, None)
        if not sessionid:
            return {'ok': False, 'code': 68, 'status': 'error', 'error': '已确认但未获取到 sessionid，请改用 Cookie 绑定', 'msg': '已确认但未获取到 sessionid，请改用 Cookie 绑定'}
        profile = _save_login_session(sessionid, extra_ck, login_type='douyin')
        return {'ok': True, 'code': 0, 'status': 'ok', 'message': f"欢迎回来，{profile.get('nick', '汽水用户')}", 'msg': f"欢迎回来，{profile.get('nick', '汽水用户')}", 'profile': profile}
    if raw_status in ('scanned', '2'):
        return {'ok': True, 'code': 67, 'status': 'scanned', 'message': '已扫码，请在抖音 App 中点击确认登录', 'msg': '已扫码，请在抖音 App 中点击确认登录'}
    if raw_status in ('expired', '4', 'refused', '5', 'canceled'):
        with _QR_LOCK:
            _QR_SESSIONS.pop(tok, None)
        return {'ok': True, 'code': 65, 'status': 'expired', 'message': '二维码已失效或取消，请重新获取', 'msg': '二维码已失效或取消，请重新获取'}
    return {'ok': True, 'code': 66, 'status': 'waiting', 'message': '等待抖音 App 扫码...', 'msg': '等待抖音 App 扫码...'}


def qishui_bind_account(raw_input: str) -> dict:
    """多功能绑定入口：
    - 输入 http(s)://... -> 设置独立 qishui-api 服务地址并探测可用性
    - 输入 sessionid=... / Cookie 字符串 -> 绑定汽水账号登录态
    - 输入汽水歌单分享链接 / 歌单 ID -> 收藏到自定义汽水歌单
    """
    raw = str(raw_input or '').strip()
    if not raw:
        return {'ok': False, 'error': '请输入 qishui-api 地址、Cookie/sessionid 或歌单链接'}

    # 1. 汽水歌单分享链接
    if 'qishui.douyin.com' in raw or 'music.douyin.com' in raw:
        pid = extract_playlist_id(raw)
        if not pid:
            # 尝试跟踪短链重定向
            try:
                _, _, _ = _http_request(raw, timeout=6.0)
            except Exception:
                pass
        if pid:
            cfg = _get_cfg()
            custom_pls = list(cfg.get('qishui_custom_playlists') or [])
            if pid not in custom_pls:
                custom_pls.insert(0, pid)
                cfg['qishui_custom_playlists'] = custom_pls[:20]
                _put_cfg(cfg)
            return {'ok': True, 'msg': f'已添加汽水歌单 {pid}，请到「我的」查看'}
        return {'ok': False, 'error': '未能从链接中提取汽水歌单 ID'}

    # 2. 独立 qishui-api 地址
    if re.match(r'^https?://', raw, re.I):
        return set_qishui_config(api_base=raw)

    # 3. sessionid 或完整 Cookie
    m = re.search(r'(?:^|;\s*)sessionid=([^;\s]+)', raw, re.I)
    if m:
        sid = m.group(1).strip()
        profile = _save_login_session(sid, raw, login_type='cookie')
        return {'ok': True, 'msg': f"已绑定汽水账号：{profile.get('nick', '汽水用户')}", 'profile': profile}
    if re.fullmatch(r'[0-9a-fA-F]{16,96}', raw):
        profile = _save_login_session(raw, '', login_type='cookie')
        return {'ok': True, 'msg': f"已绑定汽水账号：{profile.get('nick', '汽水用户')}", 'profile': profile}

    return {'ok': False, 'error': '未识别的输入格式：支持 qishui-api 地址 (http://...) 或汽水 sessionid/Cookie'}


def qishui_logout() -> dict:
    cfg = _get_cfg()
    cfg['qishui_sessionid'] = ''
    cfg['cookies_str'] = ''
    cfg['uin'] = ''
    cfg['qm_keyst'] = ''
    cfg['user_profile'] = None
    _put_cfg(cfg)
    with _CACHE_LOCK:
        _USER_PL_CACHE['ts'] = 0.0
    return {'ok': True, 'msg': '已退出汽水音乐账号'}


def get_qishui_config() -> dict:
    cfg = _get_cfg()
    base = get_api_base(cfg)
    api_ok = False
    if base:
        try:
            st, _, _ = _http_request(f'{base}/api/capabilities', timeout=2.5)
            api_ok = (200 <= st < 400)
        except Exception:
            api_ok = False
    return {
        'ok': True,
        'api_base': base,
        'api_reachable': api_ok,
        'mode': 'api' if (base and api_ok) else 'h5_direct',
        'has_session': bool(_get_sessionid(cfg)),
        'has_sign_headers': bool(cfg.get('qishui_x_helios') or cfg.get('qishui_x_medusa')),
    }


def set_qishui_config(api_base: str = None, x_helios: str = None, x_medusa: str = None) -> dict:
    cfg = _get_cfg()
    if api_base is not None:
        cleaned = str(api_base).strip().rstrip('/')
        if cleaned and not re.match(r'^https?://', cleaned, re.I):
            return {'ok': False, 'error': 'API 地址必须以 http:// 或 https:// 开头'}
        cfg['qishui_api_base'] = cleaned
    if x_helios is not None:
        cfg['qishui_x_helios'] = str(x_helios).strip()
    if x_medusa is not None:
        cfg['qishui_x_medusa'] = str(x_medusa).strip()
    _put_cfg(cfg)
    with _CACHE_LOCK:
        _DISCOVER_CACHE['ts'] = 0.0
        _TOPLIST_CACHE.clear()
        _USER_PL_CACHE['ts'] = 0.0
    info = get_qishui_config()
    if info['api_base']:
        info['msg'] = (
            f"已连接独立汽水 API 服务：{info['api_base']}"
            if info['api_reachable']
            else f"已保存汽水 API 地址（当前暂不可达，将自动使用本机 H5 兜底）：{info['api_base']}"
        )
    else:
        info['msg'] = '已切换为本机纯 Python 直连模式'
    return info


# ==============================================================================
# 5. 搜索与输入联想
# ==============================================================================

def _parse_search_tracks(data: dict, dq: str) -> list:
    tracks = []
    seen = set()
    if not isinstance(data, dict):
        return tracks

    def _add(raw_item):
        ft = format_qishui_track(raw_item, default_q=dq)
        if ft and ft['mid'] not in seen:
            seen.add(ft['mid'])
            tracks.append(ft)

    # 1. qishui-api /search/mixed 规范化结构
    if isinstance(data.get('tracks'), list):
        for item in data['tracks']:
            _add(item)
    # 2. 上游 /luna/pc/search/track 或 /luna/pc/search/mixed 的 result_groups 结构
    groups = data.get('result_groups')
    if not isinstance(groups, list) and isinstance(data.get('upstream'), dict):
        groups = data['upstream'].get('result_groups')
    if isinstance(groups, list):
        for g in groups:
            if not isinstance(g, dict):
                continue
            for item in (g.get('data') or []):
                _add(item)
    return tracks


def qishui_search(query: str, limit: int = 25, page: int = 1) -> list:
    q = str(query or '').strip()
    if not q:
        return []
    dq = _default_quality_label()

    # 若用户直接粘贴了汽水分享链接或 track_id / playlist_id
    if 'qishui.douyin.com' in q or 'music.douyin.com' in q or re.fullmatch(r'\d{12,24}', q):
        pid = extract_playlist_id(q)
        if pid:
            return qishui_playlist_tracks(pid, limit=limit)
        tid = extract_track_id(q)
        if tid:
            info = _fetch_song_detail(tid)
            if info:
                ft = format_qishui_track(info, default_q=dq)
                if ft:
                    return [ft]
        elif q.startswith(('http://', 'https://')):
            opt = _parse_share_page_song(q)
            if opt:
                ft = format_qishui_track(opt.get('trackInfo') or opt, default_q=dq)
                if ft:
                    return [ft]

    # 若关键词直接命中汽水官方场景模式名（如“深夜emo”“助眠”“粤语”“抖音漫游”），直接拉该模式推荐流
    ql_clean = re.sub(r'(?:模式|电台|音乐|歌曲|歌)$', '', q.lower()).strip()
    if page == 1 and ql_clean:
        for m in TOPLISTS:
            m_clean = re.sub(r'^[^\w\u4e00-\u9fff]+', '', m['name']).strip().lower()
            m_short = re.sub(r'(?:模式|必听|必点|时光)$', '', m_clean).strip()
            if ql_clean in (m_clean, m_short) or (len(ql_clean) >= 2 and ql_clean in m_clean):
                mode_tracks = qishui_toplist(m['id'], limit=limit, refresh=False)
                if mode_tracks:
                    if _search_hm_cb:
                        _search_hm_cb(q, limit, page, False)
                    return mode_tracks[:limit]

    cursor = max(0, (max(1, int(page)) - 1) * max(1, int(limit)))

    # 1. 优先走独立 qishui-api
    api_data = _api_call(
        '/search/mixed',
        method='GET',
        params={'keywords': q, 'cursor': cursor},
        with_auth=True,
        timeout=8.0,
    )
    if api_data is None:
        api_data = _api_call(
            '/search',
            method='GET',
            params={'keywords': q, 'cursor': cursor},
            with_auth=True,
            timeout=8.0,
        )
    if isinstance(api_data, dict):
        tracks = _parse_search_tracks(api_data, dq)
        if tracks:
            if _search_hm_cb:
                _search_hm_cb(q, limit, page, len(tracks) >= limit)
            return tracks[:limit]

    # 2. 兜底直连 /luna/pc/search/track 与 /luna/pc/search/mixed
    pc_params = {
        'aid': '386088',
        'app_name': 'luna_pc',
        'region': 'cn',
        'geo_region': 'cn',
        'os_region': 'cn',
        'device_id': _DEVICE_ID,
        'iid': _INSTALL_ID,
        'version_name': '3.0.0',
        'version_code': '30000000',
        'channel': 'official',
        'build_mode': 'master',
        'ac': 'wifi',
        'tz_name': 'Asia/Shanghai',
        'device_platform': 'windows',
        'device_type': 'Windows',
        'os_version': 'Windows 11',
        'fp': _DEVICE_ID,
        'q': q,
        'cursor': cursor,
        'search_method': 'input',
    }
    for ep in ('/luna/pc/search/track', '/luna/pc/search/mixed'):
        try:
            st, _, raw = _http_request(
                f'{PC_API_HOST}{ep}',
                method='GET',
                params=pc_params,
                headers=_pc_headers(),
                timeout=8.0,
            )
            if st == 200 and raw:
                body = json.loads(raw.decode('utf-8', errors='replace'))
                tracks = _parse_search_tracks(body, dq)
                if tracks:
                    if _search_hm_cb:
                        _search_hm_cb(q, limit, page, len(tracks) >= limit)
                    return tracks[:limit]
        except Exception as e:
            log.debug('qishui direct search %s err: %s', ep, e)

    # 3. 当官方搜索因缺少 X-Helios/X-Medusa 签名返回空时：在用户云端歌单 + 本地收藏 + 发现推荐曲库中模糊检索兜底
    if page == 1:
        matched = []
        seen_m = set()
        ql = q.lower()
        tokens = [t for t in re.split(r'\s+', ql) if t]

        def _match_and_add(items):
            for t in (items or []):
                if not isinstance(t, dict) or not t.get('mid'):
                    continue
                hay = f"{t.get('title', '')} {t.get('artist', '')} {t.get('album', '')}".lower()
                if all(tok in hay for tok in tokens):
                    if t['mid'] not in seen_m:
                        seen_m.add(t['mid'])
                        matched.append(t)

        _match_and_add(_load_local_favs())
        try:
            pls = qishui_user_playlists(force=False)
            for pl in pls[:6]:
                pid = str(pl.get('id') or '')
                if pid and pid != 'local_fav':
                    _match_and_add(qishui_playlist_tracks(pid, limit=60))
                if len(matched) >= limit:
                    break
        except Exception as e:
            log.debug('qishui fallback library search err: %s', e)
        if matched:
            if _search_hm_cb:
                _search_hm_cb(q, limit, page, False)
            return matched[:limit]

    if _search_hm_cb:
        _search_hm_cb(q, limit, page, False)
    return []


def qishui_smartbox(query: str) -> dict:
    q = str(query or '').strip()
    if not q:
        return {'ok': True, 'songs': [], 'singers': []}
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _SMARTBOX_CACHE.get(q)
        if hit and now - hit[0] < 120:
            return hit[1]
    tracks = qishui_search(q, limit=8, page=1)
    songs = [{'name': t['title'], 'singer': t['artist'], 'mid': t['mid']} for t in tracks[:6]]
    singers = []
    seen_s = set()
    for t in tracks:
        ar = (t.get('artist') or '').split('/')[0].strip()
        if ar and ar != '未知歌手' and ar not in seen_s:
            seen_s.add(ar)
            singers.append({'name': ar})
            if len(singers) >= 4:
                break
    res = {'ok': True, 'songs': songs, 'singers': singers}
    with _CACHE_LOCK:
        if len(_SMARTBOX_CACHE) > 64:
            _SMARTBOX_CACHE.clear()
        _SMARTBOX_CACHE[q] = (now, res)
    return res


# ==============================================================================
# 6. 发现页推荐 / 榜单 / 用户歌单 / 歌单曲目 / 我喜欢
# ==============================================================================

def _fetch_discover_playlists(count: int = 16) -> list:
    now = time.monotonic()
    with _CACHE_LOCK:
        if _DISCOVER_CACHE['playlists'] and now - _DISCOVER_CACHE['ts'] < 300:
            return list(_DISCOVER_CACHE['playlists'])

    pls = []
    # 1. 优先走独立 qishui-api
    api_data = _api_call('/recommend/playlist', method='GET', params={'count': count}, timeout=8.0)
    if isinstance(api_data, dict) and isinstance(api_data.get('playlists'), list):
        for p in api_data['playlists']:
            if isinstance(p, dict) and p.get('id'):
                pls.append({
                    'id': str(p['id']),
                    'name': str(p.get('title') or p.get('name') or '推荐歌单'),
                    'count': int(p.get('count_tracks') or 0),
                    'cover': _pick_url(p.get('cover_url') or p.get('cover')),
                    'desc': str(p.get('description') or '汽水发现推荐'),
                })

    # 2. 兜底直连 /luna/discover/mix
    if not pls:
        try:
            st, _, raw = _http_request(
                f'{LUNA_API_HOST}/luna/discover/mix',
                method='POST',
                json_body={'count': count},
                headers=_app_headers(),
                timeout=8.0,
            )
            if st == 200 and raw:
                body = json.loads(raw.decode('utf-8', errors='replace'))
                for blk in (body.get('inner_block') or []):
                    for res in (blk.get('resources') or []):
                        ent = res.get('entity') or {}
                        p = ent.get('playlist') or res.get('playlist')
                        if isinstance(p, dict) and p.get('id'):
                            pls.append({
                                'id': str(p['id']),
                                'name': str(p.get('title') or p.get('name') or '推荐歌单'),
                                'count': int(p.get('count_tracks') or p.get('track_count') or 0),
                                'cover': _pick_url(p.get('url_cover') or p.get('cover')),
                                'desc': str(p.get('description') or '汽水发现推荐'),
                            })
        except Exception as e:
            log.debug('qishui discover/mix direct err: %s', e)

    if pls:
        with _CACHE_LOCK:
            _DISCOVER_CACHE['ts'] = now
            _DISCOVER_CACHE['playlists'] = list(pls)
    return pls


def qishui_radio_mode_tracks(mode_id: int, count: int = 25) -> list:
    """调用汽水官方 /luna/feed/radio/tracks 拉取指定场景模式的实时推荐曲目流。"""
    dq = _default_quality_label()
    tracks = []
    seen = set()

    def _collect(items):
        for item in (items or []):
            ft = format_qishui_track(item, default_q=dq)
            if ft and ft['mid'] not in seen:
                seen.add(ft['mid'])
                tracks.append(ft)

    # 1. 优先走独立 qishui-api
    api_data = _api_call(
        '/radio/tracks',
        method='GET',
        params={'radio_id': str(mode_id), 'count': min(max(10, int(count)), 40)},
        timeout=8.0,
    )
    if isinstance(api_data, dict):
        _collect(api_data.get('items'))
        if tracks:
            return tracks[:count]

    # 2. 兜底直连 /luna/feed/radio/tracks（匿名 App 头，免签名）
    try:
        st, _, raw = _http_request(
            f'{LUNA_API_HOST}/luna/feed/radio/tracks',
            method='POST',
            json_body={'radio_id': str(mode_id), 'count': min(max(10, int(count)), 40), 'cursor': ''},
            headers=_app_headers(),
            timeout=8.0,
        )
        if st == 200 and raw:
            body = json.loads(raw.decode('utf-8', errors='replace'))
            _collect(body.get('items'))
    except Exception as e:
        log.debug('qishui direct radio/tracks(%s) err: %s', mode_id, e)
    return tracks[:count]


def qishui_toplist(top_id: int = 9, limit: int = 30, refresh: bool = False) -> list:
    real_id = _LEGACY_TOP_ID_MAP.get(int(top_id), int(top_id))
    now = time.monotonic()
    if not refresh:
        with _CACHE_LOCK:
            hit = _TOPLIST_CACHE.get(real_id)
            if hit and now - hit[0] < 300:
                return list(hit[1][:limit])

    # 1. 优先通过汽水官方场景模式电台接口拉取该模式实时推荐流
    tracks = qishui_radio_mode_tracks(real_id, count=limit)

    # 2. 若未取到，回退到发现页推荐歌单
    if not tracks:
        discover_pls = _fetch_discover_playlists(count=16)
        if discover_pls:
            chosen = discover_pls[real_id % len(discover_pls)]
            tracks = qishui_playlist_tracks(chosen['id'], limit=limit)

    if tracks:
        with _CACHE_LOCK:
            _TOPLIST_CACHE[real_id] = (now, list(tracks))
    return tracks[:limit]


def _load_local_favs() -> list:
    with _FAVS_LOCK:
        try:
            if _FAVS_PATH.is_file():
                data = json.loads(_FAVS_PATH.read_text(encoding='utf-8'))
                if isinstance(data, list):
                    return [x for x in data if isinstance(x, dict) and x.get('mid')]
        except Exception:
            pass
    return []


def _save_local_favs(items: list):
    with _FAVS_LOCK:
        try:
            _FAVS_PATH.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            tmp = _FAVS_PATH.with_suffix('.tmp')
            tmp.write_text(json.dumps(items[:500], ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(tmp, _FAVS_PATH)
        except Exception as e:
            log.warning('Failed to save qishui favs: %s', e)


def qishui_fav_state(mid: str):
    m = str(mid or '').strip()
    if not m:
        return None
    favs = _load_local_favs()
    return any(str(x.get('mid')) == m for x in favs)


def qishui_fav_set(mid: str, on: bool, track_meta: dict = None) -> dict:
    m = str(mid or '').strip()
    if not m:
        return {'ok': False, 'error': '无效歌曲 ID'}
    favs = _load_local_favs()
    if on:
        favs = [x for x in favs if str(x.get('mid')) != m]
        item = dict(track_meta) if isinstance(track_meta, dict) else {}
        item['mid'] = m
        item.setdefault('title', f'歌曲 {m}')
        item.setdefault('artist', '未知歌手')
        item.setdefault('source', '汽水音乐')
        item['url'] = None
        favs.insert(0, item)
        _save_local_favs(favs)
        return {'ok': True, 'mid': m, 'liked': True, 'msg': '已加入我喜欢'}
    else:
        favs = [x for x in favs if str(x.get('mid')) != m]
        _save_local_favs(favs)
        return {'ok': True, 'mid': m, 'liked': False, 'msg': '已取消喜欢'}


def qishui_user_playlists(force: bool = False) -> list:
    cfg = _get_cfg()
    sid = _get_sessionid(cfg)
    cache_key = f"{get_api_base(cfg)}|{sid[:8]}"
    now = time.monotonic()
    with _CACHE_LOCK:
        if not force and _USER_PL_CACHE['key'] == cache_key and (now - _USER_PL_CACHE['ts'] < 120):
            return list(_USER_PL_CACHE['playlists'])

    out = []
    seen_ids = set()

    # 1. 本地「我喜欢」收藏夹始终置顶（如果有收藏）
    local_favs = _load_local_favs()
    if local_favs:
        out.append({
            'id': 'local_fav',
            'name': '❤️ 我喜欢（本机收藏）',
            'count': len(local_favs),
            'cover': local_favs[0].get('cover') or '',
            'desc': '在设备大屏红心收藏的汽水歌曲',
        })
        seen_ids.add('local_fav')

    # 2. 若已登录汽水账号，拉取云端「我的歌单」
    if sid:
        got_cloud = []
        api_data = _api_call('/me/playlists', method='POST', json_body={'sessionid': sid}, with_auth=True, timeout=8.0)
        if isinstance(api_data, dict) and isinstance(api_data.get('playlists'), list):
            got_cloud = api_data['playlists']
        else:
            try:
                st, _, raw = _http_request(
                    f'{PC_API_HOST}/luna/pc/me/playlist',
                    method='GET',
                    params={
                        'aid': PASSPORT_FIXED['aid'],
                        'iid': PASSPORT_FIXED['iid'],
                        'version_code': PASSPORT_FIXED['version_code'],
                    },
                    headers=_pc_headers(cfg),
                    timeout=8.0,
                )
                if st == 200 and raw:
                    body = json.loads(raw.decode('utf-8', errors='replace'))
                    if isinstance(body.get('playlists'), list):
                        got_cloud = body['playlists']
            except Exception as e:
                log.debug('qishui direct me/playlist err: %s', e)

        for p in got_cloud:
            if not isinstance(p, dict):
                continue
            pid = str(p.get('id') or '').strip()
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            out.append({
                'id': pid,
                'name': str(p.get('title') or p.get('name') or '我的歌单'),
                'count': int(p.get('count_tracks') or p.get('track_count') or 0),
                'cover': _pick_url(p.get('cover_url') or p.get('url_cover') or p.get('cover')),
                'desc': str(p.get('description') or '汽水云端歌单'),
            })

    # 3. 用户手动绑定的自定义歌单
    for pid in (cfg.get('qishui_custom_playlists') or []):
        pid_s = str(pid).strip()
        if pid_s and pid_s not in seen_ids:
            seen_ids.add(pid_s)
            out.append({
                'id': pid_s,
                'name': f'🎵 收藏歌单 {pid_s[-6:]}',
                'count': 0,
                'cover': '',
                'desc': '自定义绑定的汽水歌单',
            })

    # 4. 补充汽水发现页推荐歌单（确保未登录也有歌单可听）
    for dp in _fetch_discover_playlists(count=8):
        if dp['id'] not in seen_ids:
            seen_ids.add(dp['id'])
            out.append(dp)

    with _CACHE_LOCK:
        _USER_PL_CACHE.update(ts=now, key=cache_key, playlists=list(out))
    return out


def qishui_playlist_tracks(playlist_id: str, limit: int = 160) -> list:
    pid = str(playlist_id or '').strip()
    if not pid:
        return []
    if pid == 'local_fav':
        return _load_local_favs()[:limit]

    dq = _default_quality_label()
    tracks = []
    seen = set()

    def _collect(items):
        for item in (items or []):
            ft = format_qishui_track(item, default_q=dq)
            if ft and ft['mid'] not in seen:
                seen.add(ft['mid'])
                tracks.append(ft)

    # 1. 优先走独立 qishui-api
    api_data = _api_call(
        '/playlist/detail',
        method='GET',
        params={'playlist_id': pid, 'count': min(limit, 50)},
        with_auth=True,
        timeout=8.0,
    )
    if isinstance(api_data, dict):
        _collect(api_data.get('media_resources'))
        if tracks:
            return tracks[:limit]

    # 2. 兜底直连 /luna/playlist/detail
    try:
        st, _, raw = _http_request(
            f'{LUNA_API_HOST}/luna/playlist/detail',
            method='POST',
            json_body={'playlist_id': pid, 'count': min(limit, 50)},
            headers=_app_headers(),
            timeout=8.0,
        )
        if st == 200 and raw:
            body = json.loads(raw.decode('utf-8', errors='replace'))
            _collect(body.get('media_resources'))
    except Exception as e:
        log.debug('qishui direct playlist/detail err: %s', e)

    return tracks[:limit]


# ==============================================================================
# 7. 单曲详情、音频流解析与歌词
# ==============================================================================

def _fetch_song_detail(track_id: str) -> dict | None:
    tid = extract_track_id(track_id) or str(track_id or '').strip()
    if not tid:
        return None
    # 1. 优先走独立 qishui-api
    api_data = _api_call('/song/detail', method='GET', params={'track_id': tid}, with_auth=True, timeout=8.0)
    if isinstance(api_data, dict) and (api_data.get('track_id') or api_data.get('audio_url')):
        return api_data
    # 2. 兜底直连 H5 SEO 曲目接口
    try:
        st, _, raw = _http_request(
            f'{LUNA_API_HOST}/luna/h5/seo_track',
            method='GET',
            params={'track_id': tid, 'device_platform': 'web'},
            headers=_web_headers(),
            timeout=8.0,
        )
        if st == 200 and raw:
            body = json.loads(raw.decode('utf-8', errors='replace'))
            tr = (body.get('seo_track') or {}).get('track') or {}
            vm_raw = (body.get('track_player') or {}).get('video_model')
            audio_url = ''
            spade_a = ''
            if vm_raw:
                with contextlib.suppress(Exception):
                    vm = json.loads(vm_raw) if isinstance(vm_raw, str) else vm_raw
                    vlist = vm.get('video_list') if isinstance(vm, dict) else None
                    if isinstance(vlist, list) and vlist:
                        # 按音质偏好选择码率最高或适中的流
                        best = vlist[0]
                        if isinstance(best, dict):
                            audio_url = str(best.get('main_url') or best.get('backup_url') or '')
                            spade_a = str(best.get('spade_a') or '')
                    elif isinstance(vlist, dict):
                        for v in vlist.values():
                            if isinstance(v, dict) and (v.get('main_url') or v.get('backup_url')):
                                audio_url = str(v.get('main_url') or v.get('backup_url') or '')
                                spade_a = str(v.get('spade_a') or '')
                                break
            if not spade_a:
                spade_a = str(_find_first_by_keys(body, {'spadea'}) or '')
            return {
                'track_id': str(tid),
                'name': tr.get('name') or '',
                'artists': tr.get('artists') or [],
                'album': tr.get('album') or {},
                'duration': tr.get('duration') or 0,
                'audio_url': audio_url,
                'spade_a': spade_a,
                'lyric': (body.get('lyric') or {}).get('content') or '',
                'raw': body,
            }
    except Exception as e:
        log.debug('qishui h5/seo_track err: %s', e)
    return None


def resolve_qishui_stream(track_id: str, media_mid: str = '') -> dict:
    """解析汽水音乐播放流地址；若为 CENC 加密流，同时返回 decryption_key (32位 hex)。"""
    tid = extract_track_id(track_id) or str(track_id or '').strip()
    if not tid:
        return {}
    cfg = _get_cfg()
    dq = _default_quality_label(cfg)

    audio_url = ''
    spade_a = ''
    hex_key = ''

    # 1. 优先走独立 qishui-api /download/url
    params = {'track_id': tid}
    sid = _get_sessionid(cfg)
    if sid:
        params['sessionid'] = sid
    api_data = _api_call('/download/url', method='GET', params=params, with_auth=True, timeout=10.0)
    if isinstance(api_data, dict):
        audio_url = str(api_data.get('audio_url') or '').strip()
        spade_a = str(api_data.get('spade_a') or '').strip()
        hex_key = str(api_data.get('hex_key') or '').strip()

    # 2. 兜底走 H5 SEO 曲目接口
    if not audio_url:
        detail = _fetch_song_detail(tid)
        if isinstance(detail, dict):
            audio_url = str(detail.get('audio_url') or '').strip()
            spade_a = str(detail.get('spade_a') or '').strip()

    # 3. 最终兜底：解析分享页 _ROUTER_DATA
    if not audio_url:
        opt = _parse_share_page_song(f'{MUSIC_SHARE_HOST}/qishui/share/track?track_id={tid}')
        if isinstance(opt, dict):
            audio_url = str(opt.get('url') or '').strip()

    if not audio_url:
        return {}

    dec_key = ''
    if re.fullmatch(r'[0-9a-fA-F]{32}', hex_key):
        dec_key = hex_key.lower()
    elif spade_a:
        dec_key = decrypt_spade_a(spade_a)

    res = {
        'url': audio_url,
        'source': '汽水音乐',
        'quality': dq,
        'headers': {'User-Agent': UA_WEB},
        '_url_ts': time.monotonic(),
    }
    if dec_key:
        res['decryption_key'] = dec_key
    return res


def _parse_lrc_text(lrc_text: str) -> list:
    out = []
    if not isinstance(lrc_text, str) or not lrc_text.strip():
        return out
    for line in lrc_text.splitlines():
        tags = re.findall(r'\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]', line)
        if not tags:
            continue
        text = re.sub(r'\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]', '', line).strip()
        if not text:
            continue
        for mm, ss, ms in tags:
            sec = int(mm) * 60 + int(ss) + (int(ms.ljust(3, '0')[:3]) / 1000.0 if ms else 0.0)
            out.append((round(sec, 2), text))
    out.sort(key=lambda x: x[0])
    return out


def qishui_lyric(track_id: str) -> list:
    """拉取汽水音乐歌词并解析为 [(sec, text), ...] 列表。"""
    tid = extract_track_id(track_id) or str(track_id or '').strip()
    if not tid:
        return []
    # 1. 优先走独立 qishui-api /lyric
    api_data = _api_call('/lyric', method='GET', params={'track_id': tid}, timeout=6.0)
    if isinstance(api_data, dict):
        if isinstance(api_data.get('lines'), list) and api_data['lines']:
            out = []
            for item in api_data['lines']:
                if isinstance(item, dict) and item.get('text'):
                    t_ms = float(item.get('time_ms') or item.get('start_ms') or 0)
                    out.append((round(t_ms / 1000.0, 2), str(item['text']).strip()))
            if out:
                return out
        if api_data.get('lrc'):
            parsed = _parse_lrc_text(str(api_data['lrc']))
            if parsed:
                return parsed

    # 2. 兜底从 H5 SEO 曲目提取
    detail = _fetch_song_detail(tid)
    if isinstance(detail, dict) and detail.get('lyric'):
        return _parse_lrc_text(str(detail['lyric']))
    return []
