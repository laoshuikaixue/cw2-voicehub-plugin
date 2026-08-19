"""VoiceHub 广播站排期"""
from __future__ import annotations
import hashlib, json, os, re, threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote
import requests
from ClassWidgets.SDK import CW2Plugin, PluginAPI, ConfigBaseModel
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot
from loguru import logger

WIDGET_ID = "widget_voicehub"
WIDGET_NAME = "VoiceHub 广播站排期"
DEFAULT_API_URL = "https://voicehub.lao-shui.top/api/songs/public"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"}
LAST_RESORT_DURATION = timedelta(minutes=4)
LOADING_TIMEOUT = timedelta(seconds=60)
RETRY_DELAY = timedelta(minutes=10)
LYRIC_CACHE_VERSION = 10
MIN_VALID_TENCENT_AUDIO_DURATION = timedelta(seconds=10)
INVALID_TENCENT_AUDIO_URL_SUFFIX = "/2149972737147268278.mp3"
_BACKGROUND_THREADS: List[QThread] = []

def _retain_running_thread(thread: QThread) -> None:
    _BACKGROUND_THREADS.append(thread)
    def release() -> None:
        try:
            _BACKGROUND_THREADS.remove(thread)
        except ValueError:
            pass
    thread.finished.connect(release)

class Song:
    def __init__(self, data: Dict[str, Any]) -> None:
        self.id=int(data.get("id",0) or 0)
        self.title=(data.get("title") or "未知歌曲").strip()
        self.artist=(data.get("artist") or "未知艺术家").strip()
        self.requester=(data.get("requester") or "未知").strip()
        self.vote_count=int(data.get("voteCount",0) or 0)
        self.music_platform=(data.get("musicPlatform") or "netease").strip().lower()
        self.music_id=(data.get("musicId") or data.get("musicMid") or str(self.id) or "").strip()
        self.play_url=(data.get("playUrl") or data.get("play_url") or "").strip()
        self.cover=(data.get("cover") or data.get("coverUrl") or data.get("picUrl") or data.get("albumPicUrl") or "").strip()
    def cache_key(self) -> str:
        p=_normalize_platform(self.music_platform)
        m=self.music_id if self.music_id else str(self.id)
        return f"{p}:{m}" if m else ""
    def to_dict(self) -> Dict[str, Any]:
        return {"id":self.id,"title":self.title,"artist":self.artist,"requester":self.requester,"voteCount":self.vote_count,"musicPlatform":self.music_platform,"musicId":self.music_id,"playUrl":self.play_url,"cover":self.cover}

class ScheduleItem:
    def __init__(self, data: Dict[str, Any]) -> None:
        self.id=int(data.get("id",0) or 0)
        self.play_date_str=(data.get("playDate") or "").strip()
        self.sequence=int(data.get("sequence",0) or 0)
        raw=data.get("song") or {}
        self.song=Song(raw) if isinstance(raw,dict) else Song({})
        self.play_time=data.get("playTime") or None
    @property
    def play_date(self) -> date:
        try:
            return datetime.strptime(self.play_date_str[:10],"%Y-%m-%d").date()
        except ValueError:
            return date.min
    def to_dict(self) -> Dict[str, Any]:
        return {"id":self.id,"playDate":self.play_date_str,"sequence":self.sequence,"song":self.song.to_dict(),"playTime":self.play_time}

class LyricLine:
    def __init__(self, start: timedelta, end: timedelta, text: str, translation: Optional[str]=None) -> None:
        self.start=start; self.end=end; self.text=text or ""; self.translation=translation or None
    def to_dict(self) -> Dict[str, Any]:
        return {"startMs":int(self.start.total_seconds()*1000),"endMs":int(self.end.total_seconds()*1000),"text":self.text,"translation":self.translation or ""}
    def clone(self) -> "LyricLine":
        return LyricLine(self.start,self.end,self.text,self.translation)
    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "LyricLine":
        return LyricLine(timedelta(milliseconds=data.get("startMs",0) or 0),timedelta(milliseconds=data.get("endMs",0) or 0),data.get("text","") or "",data.get("translation") or None)

class ScheduledSongPlayback:
    def __init__(self, item: ScheduleItem, duration: timedelta = LAST_RESORT_DURATION) -> None:
        self.item=item; self.duration=duration; self.lyrics: List[LyricLine]=[]; self.duration_source="fallback"; self.lyric_status="loading"
    @property
    def has_reliable_duration(self) -> bool:
        return self.duration>timedelta(0) and self.duration_source!="unresolved"
    def to_dict(self) -> Dict[str, Any]:
        return {"item":self.item.to_dict(),"durationMs":int(self.duration.total_seconds()*1000),"durationSource":self.duration_source,"lyricStatus":self.lyric_status,"lyrics":[l.to_dict() for l in self.lyrics]}

class PluginConfig(ConfigBaseModel):
    api_url: str = DEFAULT_API_URL
    enable_lyrics: bool = True
    broadcast_start_time: str = "12:20:00"
    netease_cookie: str = ""
    use_debug_schedule_date: bool = False
    debug_schedule_date: str = "1970-01-01"
    debug_playback_time: str = ""
    widget_width: int = 400

class LyricCacheEntry:
    def __init__(self, data: Dict[str, Any]) -> None:
        self.cache_key=data.get("cacheKey","")
        self.title=data.get("title","")
        self.artist=data.get("artist","")
        self.duration_ms=float(data.get("durationMs",0) or 0)
        self.duration_source=data.get("durationSource","fallback") or "fallback"
        self.lyric_status=data.get("lyricStatus","no-lyrics") or "no-lyrics"
        self.updated_at=datetime.fromisoformat(data.get("updatedAt","1970-01-01T00:00:00"))
        self.lyrics=[LyricLine.from_dict(x) for x in (data.get("lyrics") or [])]
    def dict(self) -> Dict[str, Any]:
        return {"cacheKey":self.cache_key,"title":self.title,"artist":self.artist,"durationMs":self.duration_ms,"durationSource":self.duration_source,"lyricStatus":self.lyric_status,"updatedAt":self.updated_at.isoformat(),"lyrics":[l.to_dict() for l in self.lyrics]}
    def is_usable(self) -> bool:
        return self.duration_ms>0 and len(self.lyrics)>0 and self.lyric_status.lower()!="no-lyrics"

class DailyLyricCache:
    def __init__(self, data: Dict[str, Any]) -> None:
        self.version=int(data.get("version",0) or 0)
        self.date=data.get("date","")
        self.schedule_signature=data.get("scheduleSignature","")
        self.has_cookie=bool(data.get("hasCookie",False))
        self.cookie_fingerprint=data.get("cookieFingerprint","")
        self.entries: Dict[str, LyricCacheEntry] = {k: LyricCacheEntry(v) for k,v in (data.get("entries") or {}).items()}
    def dict(self) -> Dict[str, Any]:
        return {"version":self.version,"date":self.date,"scheduleSignature":self.schedule_signature,"hasCookie":self.has_cookie,"cookieFingerprint":self.cookie_fingerprint,"entries":{k:v.dict() for k,v in self.entries.items()}}

def _cache_root() -> Path:
    base=Path(os.environ.get("APPDATA") or Path.home()/"AppData"/"Roaming")
    return base/"ClassWidgets"/"Plugins"/"VoiceHubComponent"/"Cache"
def _cache_path(for_date: date) -> Path:
    return _cache_root()/f"lyrics-cache-{for_date.isoformat()}.json"
def _load_cache(for_date: date, signature: str, fp: str) -> DailyLyricCache:
    path=_cache_path(for_date)
    try:
        if path.exists():
            cache=DailyLyricCache(json.loads(path.read_text(encoding="utf-8")))
            if cache.version!=LYRIC_CACHE_VERSION:
                return _fresh_cache(for_date,signature,fp)
            if cache.schedule_signature!=signature or cache.cookie_fingerprint!=fp:
                cache.entries.clear()
            cache.version=LYRIC_CACHE_VERSION
            cache.date=for_date.isoformat()
            cache.schedule_signature=signature
            cache.has_cookie=bool(fp)
            cache.cookie_fingerprint=fp
            return cache
    except Exception:
        pass
    return _fresh_cache(for_date,signature,fp)
def _fresh_cache(for_date: date, signature: str, fp: str) -> DailyLyricCache:
    return DailyLyricCache({"version":LYRIC_CACHE_VERSION,"date":for_date.isoformat(),"scheduleSignature":signature,"hasCookie":bool(fp),"cookieFingerprint":fp,"entries":{}})
def _save_cache(for_date: date, cache: DailyLyricCache) -> None:
    path=_cache_path(for_date)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache.dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass
def _cleanup_old_caches(current: date) -> None:
    cache_dir=_cache_root()
    current_name=_cache_path(current).name
    try:
        for fp in cache_dir.glob("lyrics-cache-*.json"):
            if fp.name!=current_name:
                fp.unlink(missing_ok=True)
    except Exception:
        pass
def _apply_cache(playback: ScheduledSongPlayback, entry: Optional[LyricCacheEntry]) -> None:
    if not entry:
        return
    playback.duration_source=entry.duration_source or "fallback"
    if playback.duration_source=="unresolved":
        playback.duration=timedelta(0)
    elif entry.duration_ms>0:
        playback.duration=timedelta(milliseconds=entry.duration_ms)
    else:
        playback.duration=LAST_RESORT_DURATION
    playback.lyric_status=entry.lyric_status or ("ready" if entry.lyrics else "no-lyrics")
    playback.lyrics=[line.clone() for line in entry.lyrics]

_LRC_TIME_RE=re.compile(r"\[(\d{1,2}):(\d{2})(?:[\.:](\d{1,3}))?\]")
_ENHANCED_WORD_RE=re.compile(r"<(\d{1,2}):(\d{2})(?:[\.:](\d{1,3}))?>([^<]*)")
_QRC_LINE_RE=re.compile(r"^\[(\d+),(\d+)\](.*)$", re.DOTALL)
_QRC_WORD_RE=re.compile(r"([^(]*)\((\d+),(\d+)\)")
_TTML_RE=re.compile(r'<(p|span)([^>]*)>(.*?)</(?:p|span)>', re.IGNORECASE|re.DOTALL)
_TTML_ATTR_RE=re.compile(r'(begin|end|dur)="([^"]*)"')
_LRC_META_RE=re.compile(r"^\[(ti|ar|al|by|offset|re|ve|k):", re.IGNORECASE)
_XML_TAG_RE=re.compile(r"<[^>]+>")
_QRC_EXTRACT_RE=re.compile(r'LyricContent="([\s\S]*?)"', re.IGNORECASE)

def _parse_best_lyrics(payload: Any) -> List[LyricLine]:
    if not isinstance(payload, _LyricPayload):
        return []
    if payload.ttml:
        lines=_parse_ttml(payload.ttml)
        if lines:
            return lines
    if payload.yrc:
        lines=_parse_qrc(payload.yrc)
        if lines:
            return lines
        lines=_parse_smart_lrc(payload.yrc)
        if lines:
            return lines
    return _parse_smart_lrc(payload.lrc)

def _parse_smart_lrc(text: Optional[str]) -> List[LyricLine]:
    if not text:
        return []
    lines=text.splitlines()
    if any(_ENHANCED_WORD_RE.search(line) for line in lines):
        result=_parse_enhanced_lrc(text)
        if result:
            return result
    if any(len(_LRC_TIME_RE.findall(line))>1 for line in lines):
        result=_parse_word_by_word_lrc(text)
        if result:
            return result
    return _parse_line_lrc(text)

def _parse_enhanced_lrc(text: str) -> List[LyricLine]:
    result: List[LyricLine]=[]
    for line in text.splitlines():
        line=line.strip()
        if not line or _LRC_META_RE.match(line):
            continue
        line_match=_LRC_TIME_RE.search(line)
        if not line_match:
            continue
        content=line[line_match.end():]
        word_matches=list(_ENHANCED_WORD_RE.finditer(content))
        merged="".join(wm.group(4) for wm in word_matches).strip() if word_matches else _ENHANCED_WORD_RE.sub("", content).strip()
        if not merged:
            continue
        start=_parse_lrc_timestamp(line_match.groups())
        end=(_parse_lrc_timestamp(word_matches[-1].groups())+timedelta(seconds=1)) if word_matches else start+timedelta(seconds=1)
        result.append(LyricLine(start, end, merged))
    _complete_line_ends(result)
    return result

def _parse_word_by_word_lrc(text: str) -> List[LyricLine]:
    result: List[LyricLine]=[]
    for line in text.splitlines():
        line=line.strip()
        if not line or _LRC_META_RE.match(line):
            continue
        matches=list(_LRC_TIME_RE.finditer(line))
        if not matches:
            continue
        segments: List[Tuple[timedelta, str]]=[]
        for i, match in enumerate(matches):
            content_start=match.end()
            content_end=matches[i+1].start() if i+1<len(matches) else len(line)
            seg=line[content_start:content_end]
            if seg:
                segments.append((_parse_lrc_timestamp(match.groups()), seg))
        if not segments:
            continue
        merged="".join(seg for _,seg in segments).strip()
        if not merged:
            continue
        result.append(LyricLine(min(start for start,_ in segments), segments[-1][0]+timedelta(seconds=1), merged))
    _complete_line_ends(result)
    return result

def _parse_line_lrc(text: str) -> List[LyricLine]:
    result: List[LyricLine]=[]
    for line in text.splitlines():
        line=line.strip()
        if not line or _LRC_META_RE.match(line):
            continue
        matches=list(_LRC_TIME_RE.finditer(line))
        if not matches:
            continue
        content=_LRC_TIME_RE.sub("", line).strip()
        if not content:
            continue
        for match in matches:
            result.append(LyricLine(_parse_lrc_timestamp(match.groups()), timedelta(0), content))
    result.sort(key=lambda x: x.start)
    for i,line in enumerate(result):
        line.end=result[i+1].start if i+1<len(result) else line.start+timedelta(seconds=5)
    return result

def _parse_qrc(text: Optional[str]) -> List[LyricLine]:
    result: List[LyricLine]=[]
    if not text:
        return result
    raw=_extract_qrc_content(text) or text
    for line in raw.splitlines():
        line=line.strip()
        if not line or _LRC_META_RE.match(line):
            continue
        m=_QRC_LINE_RE.match(line)
        if not m:
            continue
        begin=int(m.group(1)); dur=int(m.group(2))
        words=[w for w,_s,_d in _QRC_WORD_RE.findall(m.group(3)) if w]
        merged="".join(words).strip()
        if not merged:
            continue
        result.append(LyricLine(timedelta(milliseconds=begin), timedelta(milliseconds=begin+dur), merged))
    _complete_line_ends(result)
    return result

def _parse_ttml(text: Optional[str]) -> List[LyricLine]:
    result: List[LyricLine]=[]
    if not text:
        return result
    for m in _TTML_RE.finditer(text):
        merged=_decode_xml(_XML_TAG_RE.sub("", m.group(3))).strip()
        attrs=dict(_TTML_ATTR_RE.findall(m.group(2)))
        start_s=_parse_timecode(attrs.get("begin","")) if attrs.get("begin") else None
        if not merged or start_s is None:
            continue
        start=timedelta(seconds=start_s)
        explicit_end_s=_parse_timecode(attrs["end"]) if attrs.get("end") else None
        duration_s=_parse_timecode(attrs["dur"]) if attrs.get("dur") else None
        if explicit_end_s is not None:
            end=timedelta(seconds=explicit_end_s)
        elif duration_s is not None:
            end=start+timedelta(seconds=duration_s)
        else:
            end=start+timedelta(seconds=5)
        result.append(LyricLine(start, end, merged))
    _complete_line_ends(result)
    return result

def _complete_line_ends(lines: List[LyricLine]) -> None:
    lines.sort(key=lambda x: x.start)
    for i,line in enumerate(lines):
        next_line=lines[i+1] if i+1<len(lines) else None
        if next_line is not None and (line.end<=line.start or line.end>next_line.start):
            line.end=next_line.start
        elif line.end<=line.start:
            line.end=line.start+timedelta(seconds=5)

def _extract_qrc_content(raw: str) -> Optional[str]:
    m=_QRC_EXTRACT_RE.search(raw)
    if not m:
        return None
    return _decode_xml(m.group(1)).replace("\\n", "\n").replace("\\r", "\r")

def _decode_xml(value: str) -> str:
    return value.replace("&quot;", "\"").replace("&apos;", "'").replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")

def _parse_timecode(value: str) -> Optional[float]:
    value=value.strip()
    if not value:
        return None
    try:
        if value.lower().endswith("ms"):
            return float(value[:-2])/1000.0
        if value.lower().endswith("s"):
            return float(value[:-1])
        parts=value.split(":")
        if len(parts)==3:
            h,m,s=parts
            return int(h)*3600+int(m)*60+float(s)
        if len(parts)==2:
            m,s=parts
            return int(m)*60+float(s)
        return float(parts[0])
    except ValueError:
        return None

def _parse_lrc_timestamp(groups: Tuple) -> timedelta:
    minutes=int(groups[0]); seconds=int(groups[1])
    ms_text=(groups[2] or "0") if len(groups)>2 else "0"
    ms_text=(ms_text+"00")[:3]
    return timedelta(milliseconds=minutes*60000+seconds*1000+int(ms_text))

def _safe_float(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None

def _estimated_duration_from_lyrics(lyrics: List[LyricLine]) -> timedelta:
    if not lyrics:
        return timedelta(0)
    last=max((line.end for line in lyrics), default=timedelta(0))
    return last+timedelta(seconds=3) if last>timedelta(seconds=30) else timedelta(0)

def _align_translations(lyrics: List[LyricLine], translations: List[LyricLine]) -> None:
    if not translations:
        return
    i=j=0
    tolerance=timedelta(milliseconds=300)
    while i<len(lyrics) and j<len(translations):
        diff=lyrics[i].start-translations[j].start
        if abs(diff.total_seconds())<=tolerance.total_seconds():
            lyrics[i].translation=translations[j].text
            i+=1; j+=1
        elif diff<timedelta(0):
            i+=1
        else:
            j+=1

def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0

def _normalize_platform(platform: str) -> str:
    value=(platform or "").strip().lower()
    return value if value else "netease"

def _normalize_tencent_music_id(music_id: str) -> str:
    value=music_id.strip()
    return value[6:] if value.lower().startswith("qqmid:") else value

_LEGACY_NUMERIC_RE=re.compile(r"^\d+$")
def _is_tencent_legacy_id(music_id: str) -> bool:
    return bool(_LEGACY_NUMERIC_RE.match(_normalize_tencent_music_id(music_id)))

def _vkeys_id_param(platform: str, music_id: str) -> Tuple[str, str]:
    if platform=="tencent":
        normalized=_normalize_tencent_music_id(music_id)
        return ("id", normalized) if _is_tencent_legacy_id(normalized) else ("mid", normalized)
    return ("id", music_id.strip())

def _tencent_native_param(music_id: str) -> Tuple[str, str]:
    normalized=_normalize_tencent_music_id(music_id)
    return ("songid", normalized) if _is_tencent_legacy_id(normalized) else ("songmid", normalized)

def _song_cache_key(item: ScheduleItem) -> str:
    platform=_normalize_platform(item.song.music_platform)
    music_id=item.song.music_id if item.song.music_id else str(item.song.id)
    return f"{platform}:{music_id}" if music_id else ""

def _schedule_signature(items: List[ScheduleItem]) -> str:
    return "|".join(f"{it.id}:{it.song.id}:{_normalize_platform(it.song.music_platform)}:{it.song.music_id if it.song.music_id else it.song.id}:{it.sequence}" for it in sorted(items, key=lambda x: x.sequence))

def _cookie_fingerprint(cookie: str) -> str:
    if not cookie:
        return ""
    return hashlib.md5(cookie.strip().encode("utf-8")).hexdigest()

def _try_parse_debug_time(value: str) -> Optional[datetime]:
    text=(value or "").strip()
    if not text:
        return None
    tz=timezone(timedelta(hours=8))
    for fmt in (r"%Y-%m-%d %H:%M:%S", r"%Y-%m-%d %H:%M", r"%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz)
        except ValueError:
            pass
    hm=_try_parse_clock(text)
    if hm is not None:
        return datetime.combine(_now_bj().date(), datetime.min.time(), tzinfo=tz)+hm
    return None

def _try_parse_clock(value: str) -> Optional[timedelta]:
    text=(value or "").strip()
    if not text:
        return None
    for fmt in (r"%H:%M:%S", r"%H:%M"):
        try:
            t=datetime.strptime(text, fmt)
            return timedelta(hours=t.hour, minutes=t.minute, seconds=t.second)
        except ValueError:
            pass
    return None

def _resolve_start_time(playback_plan: List[ScheduledSongPlayback], configured: str) -> timedelta:
    parsed=_try_parse_clock(configured)
    if parsed is not None:
        return parsed
    first=next((x.item.play_time for x in playback_plan if x.item.play_time), None)
    if first:
        parsed=_try_parse_clock(first.get("startTime") or first.get("start_time") or "")
        if parsed is not None:
            return parsed
    return timedelta(0)

def _now_bj() -> datetime:
    return datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8)))

def _deep_get(obj: Dict[str, Any], *keys: str) -> Any:
    cur=obj
    for key in keys:
        if isinstance(cur, dict) and key in cur:
            cur=cur[key]
        else:
            return None
    return cur

def _try_get(obj: Dict[str, Any], *keys: str) -> Any:
    cur=obj
    for key in keys:
        if isinstance(cur, dict) and key in cur:
            cur=cur[key]
        else:
            return None
    return cur

def _voicehub_headers(origin: str) -> Dict[str, str]:
    return {
        **HEADERS,
        "Referer": f"{origin}/",
        "Origin": origin,
        "X-Requested-From": "ClassWidgetsPlugin",
    }

def _http_get_text(url: str, session: Optional[requests.Session]=None, headers: Optional[Dict[str, str]]=None) -> str:
    requester=session or requests
    with requester.get(url, headers=headers or HEADERS, timeout=12, proxies={"http":None,"https":None}) as resp:
        resp.raise_for_status()
        return resp.text

def _origin_from_url(api_url: str) -> Optional[str]:
    try:
        parsed=requests.utils.urlparse(api_url)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        pass
    return None

def _json_or_empty(text: str) -> Dict[str, Any]:
    try:
        data=json.loads(text)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, ValueError):
        return {}

class _LyricPayload:
    __slots__=("lrc","translation","yrc","ttml")
    def __init__(self, lrc: Optional[str]=None, translation: Optional[str]=None, yrc: Optional[str]=None, ttml: Optional[str]=None) -> None:
        self.lrc=lrc; self.translation=translation; self.yrc=yrc; self.ttml=ttml
_LYRIC_EMPTY=_LyricPayload()

class _HttpError(Exception):
    pass

class _Cancelled(Exception):
    pass

class _DurationProbe:
    def __init__(self, duration: timedelta, source: str) -> None:
        self.duration=duration; self.source=source
_DURATION_EMPTY=_DurationProbe(timedelta(0), "")

class LyricsResolutionThread(QThread):
    resolution_finished=Signal(list, timedelta, str, str)
    def __init__(self, items: List[ScheduleItem], cache_date: date, api_url: str, use_lyrics: bool, cookie: str, force: bool=False, parent: Optional[QObject]=None) -> None:
        super().__init__(parent)
        self.items=items; self.cache_date=cache_date; self.api_url=api_url; self.use_lyrics=use_lyrics; self.cookie=cookie; self.force=force
        self._session=requests.Session(); self._session.headers.update(HEADERS)
    def cancel(self) -> None:
        self.requestInterruption()
        self._session.close()
    def _check_cancelled(self) -> None:
        if self.isInterruptionRequested():
            raise _Cancelled()
    def run(self) -> None:
        try:
            origin=_origin_from_url(self.api_url)
            signature=_schedule_signature(self.items); fp=_cookie_fingerprint(self.cookie)
            cache=_load_cache(self.cache_date, signature, fp)
            results: List[Dict[str, Any]]=[]
            for item in self.items:
                self._check_cancelled()
                key=_song_cache_key(item)
                entry=cache.entries.get(key) if key else None
                if not self.use_lyrics:
                    entry=None
                elif entry is None or self.force or not entry.is_usable():
                    entry=self._resolve_item(item, origin, cache, key) if key else None
                result={"item":item.to_dict(),"durationMs":int(LAST_RESORT_DURATION.total_seconds()*1000),"durationSource":"fallback","lyricStatus":"no-lyrics","lyrics":[]}
                if entry and self.use_lyrics:
                    if entry.duration_source=="unresolved":
                        result={"item":item.to_dict(),"durationMs":0,"durationSource":"unresolved","lyricStatus":entry.lyric_status,"lyrics":[]}
                    elif entry.duration_ms>0:
                        result={"item":item.to_dict(),"durationMs":int(entry.duration_ms),"durationSource":entry.duration_source,"lyricStatus":entry.lyric_status,"lyrics":[l.to_dict() for l in entry.lyrics]}
                    else:
                        result={"item":item.to_dict(),"durationMs":int(LAST_RESORT_DURATION.total_seconds()*1000),"durationSource":entry.duration_source or "fallback","lyricStatus":entry.lyric_status,"lyrics":[l.to_dict() for l in entry.lyrics]}
                results.append(result)
            self._check_cancelled()
            cache.date=self.cache_date.isoformat()
            _save_cache(self.cache_date, cache); _cleanup_old_caches(self.cache_date)
            self.resolution_finished.emit(results, timedelta(0), "", "")
        except _Cancelled:
            logger.debug("VoiceHub lyric resolution cancelled")
        finally:
            self._session.close()
    def _resolve_item(self, item: ScheduleItem, origin: Optional[str], cache: DailyLyricCache, key: str) -> LyricCacheEntry:
        try:
            self._check_cancelled()
            payload=self._fetch_lyrics(item.song, origin)
            lyrics=_parse_best_lyrics(payload)
            if payload.translation:
                _align_translations(lyrics, _parse_smart_lrc(payload.translation))
            estimated=_estimated_duration_from_lyrics(lyrics)
            official=self._fetch_official_duration(item.song, origin)
            duration, source=_pick_duration(official, estimated, lyrics, item.song, origin, self._session, self._check_cancelled)
            entry=LyricCacheEntry({"cacheKey":key,"title":item.song.title,"artist":item.song.artist,"durationMs":int(duration.total_seconds()*1000),"durationSource":source,"lyricStatus":"ready" if lyrics else "no-lyrics","updatedAt":_now_bj().isoformat(),"lyrics":[l.to_dict() for l in lyrics]})
            cache.entries[key]=entry
            return entry
        except _Cancelled:
            raise
        except Exception as exc:
            logger.debug("resolve song failed for {}: {}", item.song.title, exc)
            entry=LyricCacheEntry({"cacheKey":key,"title":item.song.title,"artist":item.song.artist,"durationMs":0,"durationSource":"unresolved","lyricStatus":"error","updatedAt":_now_bj().isoformat(),"lyrics":[]})
            cache.entries[key]=entry
            return entry
    def _fetch_lyrics(self, song: Song, origin: Optional[str]) -> _LyricPayload:
        self._check_cancelled()
        if not origin:
            return _LYRIC_EMPTY
        platform=_normalize_platform(song.music_platform)
        music_id=song.music_id or str(song.id)
        if not music_id:
            return _LYRIC_EMPTY
        last_error: Optional[Exception]=None
        for attempt in range(1,4):
            self._check_cancelled()
            payload=_LYRIC_EMPTY
            try:
                if platform in ("tencent","qq"):
                    payload=self._fetch_tencent_lyrics(music_id, origin)
                else:
                    payload=self._fetch_netease_lyrics(music_id, origin)
            except _Cancelled:
                raise
            except Exception as exc:
                last_error=exc
            if payload.lrc or payload.yrc or payload.ttml:
                return payload
            # VoiceHub 源失败或无歌词时回退 VKeys
            try:
                payload=self._fetch_vkeys_lyrics("tencent" if platform in ("tencent","qq") else "netease", music_id)
                if payload.lrc or payload.yrc or payload.ttml:
                    return payload
            except _Cancelled:
                raise
            except Exception as exc:
                last_error=exc
            if attempt<3:
                for _ in range(attempt * 3):
                    self._check_cancelled()
                    self.msleep(100)
        if last_error:
            logger.debug("lyrics fetch errors: {}", last_error)
        return _LYRIC_EMPTY
    def _fetch_netease_lyrics(self, music_id: str, origin: str) -> _LyricPayload:
        """并行请求 LRC 与 YRC，任一成功即可。"""
        lrc_url=f"{origin}/api/api-enhanced/netease/lyric?id={music_id}"
        yrc_url=f"{origin}/api/api-enhanced/netease/lyric/new?id={music_id}"
        headers=_voicehub_headers(origin)
        with ThreadPoolExecutor(max_workers=2) as pool:
            lrc_future=pool.submit(_http_get_text, lrc_url, None, headers)
            yrc_future=pool.submit(_http_get_text, yrc_url, None, headers)
            lrc_text=yrc_text=""; lrc_exc=yrc_exc=None
            try:
                lrc_text=lrc_future.result()
            except Exception as exc:
                lrc_exc=exc
            try:
                yrc_text=yrc_future.result()
            except Exception as exc:
                yrc_exc=exc
        self._check_cancelled()
        if lrc_exc and yrc_exc:
            raise lrc_exc
        lrc,trans=self._parse_netease(lrc_text) if lrc_text else ("","")
        yrc=None
        if yrc_text:
            try:
                data=json.loads(yrc_text)
                yrc=_deep_get(data,"yrc","lyric") or None
            except (json.JSONDecodeError, ValueError):
                pass
        return _LyricPayload(lrc,trans,yrc,None)
    def _fetch_vkeys_lyrics(self, platform: str, music_id: str) -> _LyricPayload:
        self._check_cancelled()
        id_key,id_value=_vkeys_id_param(platform, music_id)
        text=_http_get_text(f"https://api.vkeys.cn/v2/music/{platform}/lyric?{id_key}={id_value}", self._session)
        self._check_cancelled()
        data=_json_or_empty(text)
        inner=_try_get(data,"data")
        if not isinstance(inner,dict):
            raise _HttpError("VKeys lyric API failure")
        lrc=_try_get(inner,"lrc") or ""
        trans=_try_get(inner,"trans") or ""
        yrc=_try_get(inner,"yrc") or ""
        ttml=_try_get(inner,"ttml") or ""
        return _LyricPayload(lrc,trans,yrc,ttml)
    def _fetch_tencent_lyrics(self, music_id: str, origin: str) -> _LyricPayload:
        self._check_cancelled()
        id_key,id_value=_tencent_native_param(music_id)
        text=_http_get_text(f"{origin}/api/native-api/lyric/tx?{id_key}={id_value}", self._session, _voicehub_headers(origin))
        self._check_cancelled()
        data=_json_or_empty(text)
        if data.get("success") is False or not data.get("data"):
            raise _HttpError("Tencent lyric API failure")
        inner=data.get("data") or {}
        lrc=(inner.get("lrc") or {}).get("lyric") or inner.get("lrc") or ""
        trans=(inner.get("tlyric") or {}).get("lyric") or inner.get("trans") or ""
        return _LyricPayload(lrc,trans,None,None)
    def _parse_netease(self, text: str) -> Tuple[str, str]:
        data=_json_or_empty(text)
        if data.get("code") not in (None,200,0):
            raise _HttpError(f"Netease lyric code={data.get('code')}")
        return _deep_get(data,"lrc","lyric") or "", _deep_get(data,"tlyric","lyric") or ""
    def _fetch_official_duration(self, song: Song, origin: str) -> _DurationProbe:
        self._check_cancelled()
        platform=_normalize_platform(song.music_platform)
        music_id=song.music_id or str(song.id)
        try:
            return self._fetch_tencent_official_duration(music_id, origin) if platform in ("tencent","qq") else self._fetch_netease_official_duration(music_id, origin)
        except _Cancelled:
            raise
        except Exception as exc:
            logger.debug("official duration error: {}", exc)
            return _DURATION_EMPTY
    def _fetch_netease_official_duration(self, music_id: str, origin: str) -> _DurationProbe:
        self._check_cancelled()
        cookie=self.cookie.strip() if self.cookie else ""
        qs=f"/api/api-enhanced/netease/song/url/v1?id={music_id}&level=exhigh"
        qs+="" if cookie else "&unblock=true"
        qs+=f"&unblock=false&cookie={quote(cookie)}" if cookie else ""
        try:
            probe=self._probe_music_url(f"{origin}{qs}")
            if probe.duration>timedelta(0):
                return probe
        except _Cancelled:
            raise
        except Exception:
            pass
        # URL 接口失败或无效时回退歌曲详情接口
        return self._fetch_netease_detail_duration(music_id, origin)
    def _probe_music_url(self, url: str) -> _DurationProbe:
        self._check_cancelled()
        origin=_origin_from_url(url)
        text=_http_get_text(url, self._session, _voicehub_headers(origin) if origin else None)
        self._check_cancelled()
        data=_json_or_empty(text)
        body=_try_get(data,"data") or data
        if isinstance(body,list) and body:
            body=body[0]
        if isinstance(body,dict):
            dt=_to_float(_try_get(body,"time"))
            if dt>0:
                return _DurationProbe(timedelta(milliseconds=dt), "metadata-url")
            est=_estimate_audio_duration(body, self._session, self._check_cancelled)
            if est>timedelta(0):
                return _DurationProbe(est, "audio-estimated")
        return _DURATION_EMPTY
    def _fetch_netease_detail_duration(self, music_id: str, origin: str) -> _DurationProbe:
        self._check_cancelled()
        text=_http_get_text(f"{origin}/api/api-enhanced/netease/song/detail?ids={music_id}", self._session, _voicehub_headers(origin))
        self._check_cancelled()
        data=_json_or_empty(text)
        songs=_try_get(data,"songs")
        if isinstance(songs,list) and songs:
            dt=_to_float(_try_get(songs[0],"dt")) or _to_float(_try_get(songs[0],"duration"))
            if dt>0:
                return _DurationProbe(timedelta(milliseconds=dt), "metadata")
        return _DURATION_EMPTY
    def _fetch_tencent_official_duration(self, music_id: str, origin: str) -> _DurationProbe:
        self._check_cancelled()
        key,val=_vkeys_id_param("tencent", music_id)
        url=f"https://api.vkeys.cn/v2/music/tencent?{key}={val}"
        text=_http_get_text(url, self._session)
        self._check_cancelled()
        data=_json_or_empty(text)
        inner=_try_get(data,"data")
        if not isinstance(inner,dict):
            return _DURATION_EMPTY
        duration=_to_float(_try_get(inner,"duration")) or _to_float(_try_get(inner,"interval"))
        if duration<=0:
            return _DURATION_EMPTY
        return _DurationProbe(timedelta(milliseconds=duration) if duration>10000 else timedelta(seconds=duration), "metadata")

def _pick_duration(official: _DurationProbe, estimated: timedelta, lyrics: List[LyricLine], song: Song,
                   origin: Optional[str]=None, session: Optional[requests.Session]=None,
                   cancel_check: Optional[Callable[[], None]]=None) -> Tuple[timedelta, str]:
    if official.duration>timedelta(0):
        if _is_duration_trusted(official.duration, estimated):
            return official.duration, official.source
        fallback=_fetch_fallback_audio_duration(song, estimated, origin, session, cancel_check)
        if fallback.duration>timedelta(0):
            return fallback.duration, fallback.source
        return _build_estimated(estimated, lyrics)
    fallback=_fetch_fallback_audio_duration(song, estimated, origin, session, cancel_check)
    if fallback.duration>timedelta(0):
        return fallback.duration, fallback.source
    return _build_estimated(estimated, lyrics)

def _build_estimated(estimated: timedelta, lyrics: List[LyricLine]) -> Tuple[timedelta, str]:
    duration=estimated if estimated>timedelta(0) else LAST_RESORT_DURATION
    return duration, "fallback"

def _is_duration_trusted(official: timedelta, estimated: timedelta) -> bool:
    if official<=timedelta(0):
        return False
    if estimated<=timedelta(0):
        return True
    tolerance=max(8.0, estimated.total_seconds()*0.15)
    upper_tolerance=max(90.0, estimated.total_seconds()*0.35)
    return official.total_seconds()+tolerance>=estimated.total_seconds() and official.total_seconds()<=estimated.total_seconds()+upper_tolerance

def _is_known_invalid_tencent_audio_url(url: str) -> bool:
    normalized=(url or "").strip()
    if normalized.lower().startswith("http://"):
        normalized="https://"+normalized[7:]
    return normalized.split("?",1)[0].split("#",1)[0].lower().endswith(INVALID_TENCENT_AUDIO_URL_SUFFIX.lower())

def _fetch_voicehub_tencent_duration(song: Song, lyric_duration: timedelta, origin: Optional[str],
                                     session: Optional[requests.Session], cancel_check: Optional[Callable[[], None]]) -> _DurationProbe:
    if not origin:
        return _DURATION_EMPTY
    if cancel_check:
        cancel_check()
    requester=session or requests
    music_id=song.music_id or str(song.id)
    payload={"platform":"tencent","musicId":music_id,"playUrl":song.play_url or None,"quality":8}
    with requester.post(f"{origin}/api/music/resolve-url", json=payload, headers=_voicehub_headers(origin), timeout=12,
                        proxies={"http":None,"https":None}) as resp:
        resp.raise_for_status()
        data=resp.json()
    if cancel_check:
        cancel_check()
    if not isinstance(data,dict) or data.get("success") is not True:
        return _DURATION_EMPTY
    audio_url=data.get("url") or ""
    if not audio_url or _is_known_invalid_tencent_audio_url(audio_url):
        return _DURATION_EMPTY
    duration=_probe_duration_from_body({"url":audio_url}, session, cancel_check)
    if lyric_duration>=MIN_VALID_TENCENT_AUDIO_DURATION and timedelta(0)<duration<MIN_VALID_TENCENT_AUDIO_DURATION:
        return _DURATION_EMPTY
    return _DurationProbe(duration, "voicehub-audio") if _is_duration_trusted(duration, lyric_duration) else _DURATION_EMPTY

def _fetch_fallback_audio_duration(song: Song, lyric_duration: timedelta, origin: Optional[str]=None,
                                   session: Optional[requests.Session]=None,
                                   cancel_check: Optional[Callable[[], None]]=None) -> _DurationProbe:
    platform=_normalize_platform(song.music_platform)
    music_id=song.music_id or str(song.id)
    if not music_id:
        return _DURATION_EMPTY
    urls: List[Tuple[str,str]]=[]
    if platform in ("tencent","qq"):
        try:
            resolved=_fetch_voicehub_tencent_duration(song, lyric_duration, origin, session, cancel_check)
            if resolved.duration>timedelta(0):
                return resolved
        except _Cancelled:
            raise
        except Exception as exc:
            logger.debug("VoiceHub Tencent resolve-url duration failed: {}", exc)
        key,val=_vkeys_id_param("tencent", music_id)
        urls.append(("vkeys", f"https://api.vkeys.cn/v2/music/tencent?{key}={val}"))
    else:
        urls.append(("rrvenn", f"https://music.rrvenn.cn/api/song?url={music_id}&level=exhigh"))
        urls.append(("vkeys", f"https://api.vkeys.cn/v2/music/netease?id={music_id}&quality=4"))
        urls.append(("mieta", f"https://api.mieta.cc/meting/?server=netease&type=song&id={music_id}"))
    for source,url in urls:
        try:
            if cancel_check:
                cancel_check()
            text=_http_get_text(url, session)
            if cancel_check:
                cancel_check()
            data=_json_or_empty(text)
            body=_try_get(data,"data") or data
            if isinstance(body,list) and body:
                body=body[0]
            if isinstance(body,dict):
                dur=_probe_duration_from_body(body, session, cancel_check)
                if _is_duration_trusted(dur, lyric_duration):
                    return _DurationProbe(dur, f"{source}-audio")
        except _Cancelled:
            raise
        except Exception:
            continue
    return _DURATION_EMPTY

def _probe_duration_from_body(body: Dict[str, Any], session: Optional[requests.Session]=None,
                              cancel_check: Optional[Callable[[], None]]=None) -> timedelta:
    dt=_to_float(_try_get(body,"duration")) or _to_float(_try_get(body,"interval"))
    if dt>0:
        return timedelta(milliseconds=dt) if dt>10000 else timedelta(seconds=dt)
    url=_try_get(body,"url")
    if not url:
        return timedelta(0)
    try:
        if cancel_check:
            cancel_check()
        requester=session or requests
        with requester.head(url, headers=HEADERS, timeout=8, allow_redirects=True, proxies={"http":None,"https":None}) as head:
            size=head.headers.get("Content-Length")
        if size and int(size)>0:
            if cancel_check:
                cancel_check()
            with requester.get(url, headers=HEADERS, timeout=12, allow_redirects=True, proxies={"http":None,"https":None}, stream=True) as resp:
                return _estimate_duration_from_headers(resp, int(size))
    except _Cancelled:
        raise
    except Exception:
        pass
    return timedelta(0)

def _estimate_audio_duration(body: Dict[str, Any], session: Optional[requests.Session]=None,
                             cancel_check: Optional[Callable[[], None]]=None) -> timedelta:
    """从音频 URL 响应体估算时长：优先 br+size，其次下载音频头读码率。"""
    bitrate=_to_float(_try_get(body,"br"))
    size=_to_float(_try_get(body,"size"))
    if bitrate>0 and size>0:
        return timedelta(seconds=size*8/bitrate)
    url=_try_get(body,"url")
    if not url:
        return timedelta(0)
    try:
        if cancel_check:
            cancel_check()
        requester=session or requests
        with requester.get(url, headers=HEADERS, timeout=12, allow_redirects=True, proxies={"http":None,"https":None}, stream=True) as resp:
            total_h=resp.headers.get("Content-Length")
            total=int(total_h) if total_h and total_h.isdigit() else 0
            if total<=0:
                return timedelta(0)
            return _estimate_duration_from_headers(resp, total)
    except _Cancelled:
        raise
    except Exception:
        return timedelta(0)

def _estimate_duration_from_headers(resp: requests.Response, total_size: int) -> timedelta:
    ct=resp.headers.get("Content-Type","")
    if "audio" not in ct:
        return timedelta(0)
    bitrate_kbps=128
    try:
        raw=resp.raw.read(131072)
        bitrate_kbps=_read_mp3_bitrate(raw) or 128
    except Exception:
        pass
    return timedelta(seconds=max(total_size*8/(bitrate_kbps*1000),0))

def _read_mp3_bitrate(data: bytes) -> Optional[float]:
    offset=_skip_id3(data)
    for i in range(offset, len(data)-4):
        if data[i]!=0xFF or (data[i+1]&0xE0)!=0xE0:
            continue
        ver=(data[i+1]>>3)&0x03
        layer=(data[i+1]>>1)&0x03
        br_idx=(data[i+2]>>4)&0x0F
        sr_idx=(data[i+2]>>2)&0x03
        pad=(data[i+2]>>1)&0x01
        if ver==1 or layer==0 or br_idx in (0,15) or sr_idx==3:
            continue
        kbps=_mp3_bitrate_table(ver,layer,br_idx)
        sample_rate=_mp3_sample_rate(ver,sr_idx)
        if kbps<=0 or sample_rate<=0:
            continue
        frame_len=int(_mp3_frame_length(ver,layer,kbps*1000,sample_rate,pad))
        if frame_len<=0 or i+frame_len+3>=len(data):
            continue
        if data[i+frame_len]==0xFF and (data[i+frame_len+1]&0xE0)==0xE0:
            n_br_idx=(data[i+frame_len+2]>>4)&0x0F
            n_kbps=_mp3_bitrate_table(ver,layer,n_br_idx)
            n_sr_idx=(data[i+frame_len+2]>>2)&0x03
            if abs((n_kbps or 0)-kbps)<0.5 and _mp3_sample_rate(ver,n_sr_idx)==sample_rate:
                return float(kbps)
    return None

def _skip_id3(data: bytes) -> int:
    if len(data)<10 or data[0]!=0x49 or data[1]!=0x44 or data[2]!=0x33:
        return 0
    size=((data[6]&0x7F)<<21)|((data[7]&0x7F)<<14)|((data[8]&0x7F)<<7)|(data[9]&0x7F)
    skip=10+size
    if (data[5]&0x10)!=0:
        skip+=10
    return min(skip, len(data))

def _mp3_sample_rate(version_bits: int, index: int) -> int:
    if version_bits==3:
        return [44100,48000,32000,0][index]
    if version_bits==2:
        return [22050,24000,16000,0][index]
    return [11025,12000,8000,0][index]

def _mp3_bitrate_table(version_bits: int, layer_bits: int, index: int) -> int:
    tables={(3,3):[0,32,64,96,128,160,192,224,256,288,320,352,384,416,448,0],(3,2):[0,32,48,56,64,80,96,112,128,160,192,224,256,320,384,0],(3,1):[0,32,40,48,56,64,80,96,112,128,160,192,224,256,320,0]}
    if version_bits==2 and layer_bits==3:
        return [0,32,32,48,56,64,80,96,112,128,144,160,176,192,224,256][index]
    if version_bits==2 and layer_bits in (1,2):
        return [0,8,16,24,32,40,48,56,64,80,96,112,128,144,160,192][index]
    table=tables.get((version_bits,layer_bits))
    return table[index] if table and 0<=index<len(table) else 0

def _mp3_frame_length(ver: int, layer: int, bitrate: int, sample_rate: int, padding: int) -> float:
    if bitrate<=0 or sample_rate<=0:
        return 0
    if layer==3:
        return ((12*bitrate)/sample_rate+padding)*4
    return (144*bitrate)/sample_rate+padding

class NetworkThread(QThread):
    fetch_done=Signal(dict, str)
    def __init__(self, api_url: str, parent: Optional[QObject]=None) -> None:
        super().__init__(parent)
        self.api_url=api_url; self.max_retries=3
        self._session=requests.Session(); self._session.headers.update(HEADERS)
    def cancel(self) -> None:
        self.requestInterruption()
        self._session.close()
    def run(self) -> None:
        try:
            for attempt in range(self.max_retries):
                if self.isInterruptionRequested():
                    return
                try:
                    with self._session.get(self.api_url, headers=HEADERS, timeout=12, proxies={"http":None,"https":None}) as resp:
                        resp.raise_for_status()
                        raw=resp.text or "[]"
                    if self.isInterruptionRequested():
                        return
                    data=_safe_json(raw)
                    schedules=_extract_schedules(data)
                    for item in schedules:
                        if item.get("song") and isinstance(item["song"],dict):
                            if item.get("requester") and isinstance(item["requester"],dict):
                                item["requester"]=item["requester"].get("name") or item["requester"].get("username") or "未知"
                            elif "requester" not in item:
                                item["requester"]="未知"
                    self.fetch_done.emit({"ok":True,"schedules":schedules}, "")
                    return
                except requests.RequestException as exc:
                    logger.debug("schedule fetch attempt {} failed: {}", attempt+1, exc)
                except Exception as exc:
                    logger.debug("schedule fetch error: {}", exc)
                if attempt<self.max_retries-1:
                    for _ in range(20*(attempt+1)):
                        if self.isInterruptionRequested():
                            return
                        self.msleep(100)
            if not self.isInterruptionRequested():
                self.fetch_done.emit({"error":"network"}, "")
        finally:
            self._session.close()

def _safe_json(raw: str) -> Any:
    try:
        data=json.loads(raw)
        return data
    except (json.JSONDecodeError, ValueError):
        return None

def _extract_schedules(data: Any) -> List[Dict[str, Any]]:
    schedules: List[Dict[str, Any]]=[]
    if isinstance(data,dict) and isinstance(data.get("data"),dict) and isinstance(data["data"].get("schedules"),list):
        schedules=data["data"]["schedules"]
    elif isinstance(data,dict) and isinstance(data.get("songs"),list):
        schedules=data["songs"]
    elif isinstance(data,dict) and isinstance(data.get("playlist"),list):
        schedules=data["playlist"]
    elif isinstance(data,list):
        schedules=data
    return schedules

class Plugin(CW2Plugin):
    contentUpdated = Signal(list, str, str)
    scheduleDataUpdated = Signal(list)
    playbackStateChanged = Signal()
    def __init__(self, api: PluginAPI) -> None:
        super().__init__(api)
        self.api=api; self.config=PluginConfig()
        self.display_date=""; self.status="loading"; self.songs: List[Dict[str, Any]]=[]
        self.playback_plan: List[Dict[str, Any]]=[]
        self._network_worker: Optional[NetworkThread]=None
        self._lyric_thread: Optional[LyricsResolutionThread]=None
        self._network_refresh_pending=False; self._lyric_refresh_pending: Optional[Tuple[List[Dict[str, Any]], bool]]=None
        self._retry_timer=QTimer(); self._retry_timer.setSingleShot(True); self._retry_timer.timeout.connect(self._refresh_schedule)
        self._update_timer=QTimer(); self._update_timer.timeout.connect(self._refresh_schedule)
        self._loading_timer=QTimer(); self._loading_timer.setSingleShot(True); self._loading_timer.timeout.connect(self._on_loading_timeout)
        self._last_failure: Optional[datetime]=None; self._retry_count=0; self._stop_event=threading.Event()
    def on_load(self) -> None:
        super().on_load()
        self.api.config.register_plugin_model(self.meta.get("id"), self.config)
        widget_qml_path=Path(__file__).parent/"widget_voicehub.qml"
        settings_qml_path=Path(__file__).parent/"settings.qml"
        self.api.widgets.register(WIDGET_ID, WIDGET_NAME, widget_qml_path, self)
        self.api.ui.register_settings_page(settings_qml_path, "VoiceHub 设置", "ic_fluent_settings_20_regular")
        self._update_timer.start(60*60*1000)
        logger.info("VoiceHub plugin loaded.")
        QTimer.singleShot(100, self._refresh_schedule)
    def on_unload(self) -> None:
        self._stop_event.set()
        self._retry_timer.stop(); self._update_timer.stop(); self._loading_timer.stop()
        if self._network_worker:
            worker=self._network_worker
            try:
                worker.fetch_done.disconnect(self._handle_network_result)
                worker.finished.disconnect(self._on_network_finished)
            except (RuntimeError, TypeError):
                pass
            worker.cancel()
            if not worker.wait(15000):
                logger.warning("VoiceHub network worker did not stop before unload")
                _retain_running_thread(worker)
            self._network_worker=None
        if self._lyric_thread:
            worker=self._lyric_thread
            try:
                worker.resolution_finished.disconnect(self._apply_lyrics_result)
                worker.finished.disconnect(self._on_lyric_finished)
            except (RuntimeError, TypeError):
                pass
            worker.cancel()
            if not worker.wait(15000):
                logger.warning("VoiceHub lyric worker did not stop before unload")
                _retain_running_thread(worker)
            self._lyric_thread=None
        logger.info("VoiceHub plugin unloaded.")
    @Slot()
    def _refresh_schedule(self) -> None:
        if self._stop_event.is_set():
            return
        if self._network_worker and self._network_worker.isRunning():
            self._network_refresh_pending=True
            self._network_worker.cancel()
            return
        self._retry_timer.stop(); self._update_timer.stop()
        self._loading_timer.start(int(LOADING_TIMEOUT.total_seconds()*1000))
        self.status="loading"; self.contentUpdated.emit([], "", "loading")
        api_url=self.config.api_url or DEFAULT_API_URL
        self._network_worker=NetworkThread(api_url)
        self._network_worker.fetch_done.connect(self._handle_network_result)
        self._network_worker.finished.connect(self._on_network_finished)
        self._network_worker.start()
    def _on_network_finished(self) -> None:
        worker=self.sender()
        if worker is self._network_worker:
            self._network_worker=None
        if self._network_refresh_pending and not self._stop_event.is_set():
            self._network_refresh_pending=False
            QTimer.singleShot(0, self._refresh_schedule)
    def _on_loading_timeout(self) -> None:
        if self.status=="loading":
            if self._network_worker:
                self._network_worker.cancel()
            self._set_state("error", "加载超时，正在重试")
            self._schedule_retry()
    def _handle_network_result(self, result: Dict[str, Any], unused_date: str) -> None:
        if self.sender() is not self._network_worker:
            return
        if self._network_refresh_pending:
            return
        self._loading_timer.stop()
        if self._stop_event.is_set():
            return
        if not result.get("ok"):
            self._set_state("error", "获取排期失败，10分钟后重试")
            self._last_failure=datetime.now(timezone.utc).astimezone(timezone(timedelta(hours=8)))
            self._retry_count+=1
            self._schedule_retry()
            return
        schedules=result.get("schedules", [])
        if not schedules:
            self._set_state("no_schedule", "暂无排期数据")
            self._update_timer.start(60*60*1000)
            return
        todays=_select_display_schedule(schedules, self._resolve_anchor_date())
        if not todays:
            self._set_state("no_schedule", "暂无排期数据")
            self._update_timer.start(60*60*1000)
            return
        self.songs=todays; self.display_date=todays[0].get("playDate","")[:10]
        # 先用兜底时长立即构建播放计划：到点即显示歌名+歌词加载中，解析完成后无缝替换
        self.playback_plan=[{"item":item,"durationMs":int(LAST_RESORT_DURATION.total_seconds()*1000),"durationSource":"fallback","lyricStatus":"loading","lyrics":[]} for item in todays]
        self.playbackStateChanged.emit()
        self.status="success"; self.contentUpdated.emit(self.songs, self.display_date, "success")
        self.scheduleDataUpdated.emit(self.songs)
        self._retry_count=0; self._last_failure=None
        self._update_timer.start(60*60*1000)
        self._start_lyric_resolution(todays)
    def _schedule_retry(self) -> None:
        if self._stop_event.is_set():
            return
        self._update_timer.stop()
        self._retry_timer.start(int(RETRY_DELAY.total_seconds()*1000))
    def _resolve_anchor_date(self) -> date:
        anchor = _now_bj().date()
        if self.config.use_debug_schedule_date:
            try:
                anchor = datetime.strptime(self.config.debug_schedule_date, "%Y-%m-%d").date()
            except ValueError as exc:
                logger.debug("VoiceHub debug date parse failed: {} -> {}"
                + " / value={}", exc, self.config.debug_schedule_date, self.config.debug_schedule_date)
        logger.debug("VoiceHub schedule anchor date: {}"
        + " / use_debug={} / debug_date={}", anchor, self.config.use_debug_schedule_date, self.config.debug_schedule_date)
        return anchor
    def _set_state(self, status: str, message: str) -> None:
        self.status=status
        if status=="success":
            self.contentUpdated.emit(self.songs, self.display_date, status)
        else:
            self.contentUpdated.emit([], "", status)
    def _start_lyric_resolution(self, items: List[Dict[str, Any]], force: bool=False) -> None:
        if not self.config.enable_lyrics:
            self.playback_plan=[{"item":item,"durationMs":int(LAST_RESORT_DURATION.total_seconds()*1000),"durationSource":"fallback","lyricStatus":"no-lyrics","lyrics":[]} for item in items]
            self.contentUpdated.emit(self.songs, self.display_date, "success")
            self.playbackStateChanged.emit()
            return
        schedule_items=[ScheduleItem(item) for item in items]
        if self._lyric_thread and self._lyric_thread.isRunning():
            self._lyric_refresh_pending=(items, force)
            try:
                self._lyric_thread.resolution_finished.disconnect(self._apply_lyrics_result)
            except (RuntimeError, TypeError):
                pass
            self._lyric_thread.cancel()
            return
        try:
            cache_date=datetime.strptime(self.display_date[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            cache_date=self._resolve_anchor_date()
        self._lyric_thread=LyricsResolutionThread(schedule_items, cache_date, self.config.api_url or DEFAULT_API_URL, True, self.config.netease_cookie, force=force)
        self._lyric_thread.resolution_finished.connect(self._apply_lyrics_result)
        self._lyric_thread.finished.connect(self._on_lyric_finished)
        self._lyric_thread.start()
    def _on_lyric_finished(self) -> None:
        worker=self.sender()
        if worker is self._lyric_thread:
            self._lyric_thread=None
        if self._lyric_refresh_pending and not self._stop_event.is_set():
            items, force=self._lyric_refresh_pending
            self._lyric_refresh_pending=None
            QTimer.singleShot(0, lambda: self._start_lyric_resolution(items, force))
    def _apply_lyrics_result(self, results: List[Dict[str, Any]], *_: Any) -> None:
        if self.sender() is not self._lyric_thread:
            return
        if not results or len(results)!=len(self.songs):
            self.contentUpdated.emit(self.songs, self.display_date, "success")
            return
        self.playback_plan=results; self.playbackStateChanged.emit(); self.contentUpdated.emit(self.songs, self.display_date, "success")
    @Slot()
    def init_content(self) -> None:
        logger.info("QML requested content init"); self.contentUpdated.emit(self.songs, self.display_date, self.status)
    @Slot()
    def force_refresh(self) -> None:
        logger.info("Manual refresh requested"); self._retry_count=0; self._last_failure=None; self._refresh_schedule()
    @Slot()
    def force_lyrics_refresh(self) -> None:
        logger.info("Manual lyrics refresh requested")
        if self.songs:
            self._start_lyric_resolution(self.songs, force=True)
    @Slot(str, "QVariant")
    def update_runtime_config(self, key: str, value) -> None:
        """设置页保存后同步运行时配置：Configs.setPlugin 不会更新插件内存模型，须由设置页显式调用"""
        if not hasattr(self.config, key):
            return
        try:
            # QML 数值经 QVariant 传入为 float，整型字段需转 int（避免 pydantic 序列化警告）
            if isinstance(value, float) and value.is_integer():
                value=int(value)
            setattr(self.config, key, value)
            logged_value="[redacted]" if key=="netease_cookie" else value
            logger.debug("VoiceHub runtime config updated: {} = {}", key, logged_value)
            if key in {"api_url", "use_debug_schedule_date", "debug_schedule_date"}:
                self.force_refresh()
            elif key in {"enable_lyrics", "netease_cookie"} and self.songs:
                self._start_lyric_resolution(self.songs, force=True)
            elif key in {"broadcast_start_time", "debug_playback_time"}:
                self.playbackStateChanged.emit()
        except Exception as exc:
            logger.debug("VoiceHub runtime config update failed: {} -> {}", key, exc)
    @Slot()
    def clear_cache(self) -> None:
        try:
            cache_dir=_cache_root()
            for fp in cache_dir.glob("lyrics-cache-*.json"):
                fp.unlink(missing_ok=True)
        except Exception:
            pass
    async def test_connection(self) -> str:
        api_url=(self.config.api_url or DEFAULT_API_URL).strip()
        try:
            resp=requests.get(api_url, headers=HEADERS, timeout=10, proxies={"http":None,"https":None})
            if resp.ok:
                return "ok"
            return f"http_{resp.status_code}"
        except requests.RequestException as exc:
            return str(exc)

    @Slot(result=str)
    def get_playback_state(self) -> str:
        """返回当前播放状态 JSON（QML 每秒轮询）。active=true 表示当前处于某首歌播放窗口。"""
        if not self.config.enable_lyrics:
            return '{"active":false}'
        plan=self.playback_plan
        if not plan or not self.display_date:
            return '{"active":false}'
        start=_try_parse_clock(self.config.broadcast_start_time)
        if start is None:
            first=next((p.get("item") for p in plan if p.get("item")), None)
            play_time=(first or {}).get("playTime") or None
            if play_time:
                start=_try_parse_clock(str(play_time.get("startTime") or play_time.get("start_time") or ""))
        if start is None:
            start=timedelta(0)
        now=_now_bj()
        dbg=_try_parse_debug_time(self.config.debug_playback_time)
        if dbg is not None:
            logger.debug("VoiceHub debug playback time override: {}", dbg.isoformat())
            now=dbg
        try:
            if self.config.use_debug_schedule_date:
                base_date=now.date()
            else:
                base_date=datetime.strptime(self.display_date[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return '{"active":false}'
        tz=timezone(timedelta(hours=8))
        first_song_start=datetime.combine(base_date, datetime.min.time(), tzinfo=tz)+start
        if now<first_song_start:
            return '{"active":false}'
        elapsed=now-first_song_start
        cursor=timedelta(0)
        total=len(plan)
        for idx, entry in enumerate(plan):
            duration=timedelta(milliseconds=_to_float(entry.get("durationMs")))
            if duration<=timedelta(0) or entry.get("durationSource")=="unresolved":
                return '{"active":false}'
            if cursor<=elapsed<cursor+duration:
                return self._build_playback_state(entry, elapsed-cursor, idx+1, total, (cursor+duration)-elapsed)
            cursor+=duration
        return '{"active":false}'

    def _build_playback_state(self, entry: Dict[str, Any], song_position: timedelta, index: int, total: int, remaining: timedelta) -> str:
        item=entry.get("item") or {}
        song=item.get("song") or {}
        seq=int(item.get("sequence",0) or 0)
        artist=song.get("artist") or "未知艺术家"
        title=song.get("title") or "未知歌曲"
        lyrics=entry.get("lyrics") or []
        status=entry.get("lyricStatus") or "no-lyrics"
        source=entry.get("durationSource") or "fallback"
        state={"active":True,"seq":seq,"index":index,"total":total,"remainingMs":int(remaining.total_seconds()*1000),"durationMs":int(_to_float(entry.get("durationMs"))),"artist":artist,"title":title,"lyricStatus":status,"durationSource":source,"songPositionMs":int(song_position.total_seconds()*1000),"lyric":"","translation":"","next":"","cover":song.get("cover") or "","estimated":source=="fallback"}
        if not lyrics:
            state["lyric"]="歌词加载中" if status=="loading" else "暂无歌词"
        else:
            pos_ms=song_position.total_seconds()*1000
            idx=-1
            for i,line in enumerate(lyrics):
                if pos_ms>=_to_float(line.get("startMs")):
                    idx=i
                else:
                    break
            if idx<0:
                state["lyric"]="前奏"
                state["next"]=(lyrics[0].get("text") or "") if lyrics else ""
            else:
                state["lyric"]=lyrics[idx].get("text") or ""
                state["translation"]=lyrics[idx].get("translation") or ""
                state["next"]=(lyrics[idx+1].get("text") or "") if idx+1<len(lyrics) else ""
        return json.dumps(state, ensure_ascii=False)

def _select_display_schedule(schedules: List[Dict[str, Any]], today: date) -> List[Dict[str, Any]]:
    valid=[s for s in schedules if ScheduleItem(s).play_date!=date.min]
    if not valid:
        return []
    todays=[s for s in valid if ScheduleItem(s).play_date==today]
    if todays:
        return sorted(todays, key=lambda s: int(s.get("sequence",0) or 0))
    future=sorted({ScheduleItem(s).play_date for s in valid if ScheduleItem(s).play_date>today})
    if not future:
        return []
    nearest=future[0]
    return sorted([s for s in valid if ScheduleItem(s).play_date==nearest], key=lambda s: int(s.get("sequence",0) or 0))
