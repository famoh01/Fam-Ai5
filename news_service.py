#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared RSS fetching and normalization for local and Vercel deployments."""

from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import html
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET


FEEDS = [
    ('ข่าวสด', 'khaosod', 'https://www.khaosod.co.th/feed', '#e11d2e'),
    ('มติชน', 'matichon', 'https://www.matichon.co.th/feed', '#0369a1'),
    ('ประชาชาติธุรกิจ', 'prachachat', 'https://www.prachachat.net/feed', '#0f766e'),
    ('ข่าวหุ้นธุรกิจ', 'kaohoon', 'https://www.kaohoon.com/feed', '#ea580c'),
]

CACHE_TTL_SECONDS = max(30, int(os.environ.get('NEWS_CACHE_TTL_SECONDS', '300')))
FEED_TIMEOUT_SECONDS = max(1.0, min(6.0, float(os.environ.get('NEWS_FEED_TIMEOUT_SECONDS', '4'))))
MAX_FEED_BYTES = 2_000_000
MAX_ITEMS_PER_FEED = 20
MAX_TOTAL_ITEMS = 80

BASE_TAGS = [
    '#ข่าวสด', '#FamAi', '#ข่าววันนี้', '#BreakingNews', '#ทันทุกข่าว',
    '#ข่าวออนไลน์', '#ประเด็นร้อน', '#อัปเดตล่าสุด', '#เกาะติดสถานการณ์', '#สำนักข่าวFamAi',
]

_SCRIPT_STYLE_RE = re.compile(r'<(script|style)\b[^>]*>.*?</\1\s*>', re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r'<[^>]+>')
_IMAGE_RE = re.compile(r'<img\b[^>]*?\bsrc\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE)
_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.avif')
_VIDEO_AUDIO_EXTENSIONS = ('.mp4', '.mp3', '.avi', '.mov', '.m4v', '.wav', '.webm')
_USER_AGENT = (
    'Mozilla/5.0 (compatible; FamAiNews/1.0; +https://vercel.com) '
    'AppleWebKit/537.36 Chrome/126.0 Safari/537.36'
)

_CACHE = {'items': [], 'updated': 0.0, 'errors': []}
_CACHE_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()


def strip_html(value):
    text = str(value or '')
    text = _SCRIPT_STYLE_RE.sub(' ', text)
    text = _HTML_TAG_RE.sub(' ', text)
    text = html.unescape(text)
    return re.sub(r'\s+', ' ', text).strip()


def _local_name(tag):
    return str(tag or '').rsplit('}', 1)[-1].split(':')[-1].lower()


def _direct_text(element, names):
    for child in list(element):
        if _local_name(child.tag) in names:
            return ''.join(child.itertext()).strip()
    return ''


def _safe_http_url(value, base_url=None):
    candidate = html.unescape(str(value or '')).strip()
    if not candidate:
        return None
    if candidate.startswith('//'):
        candidate = 'https:' + candidate
    elif base_url:
        candidate = urllib.parse.urljoin(base_url, candidate)
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return None
    return candidate


def _item_link(item, base_url):
    for child in list(item):
        if _local_name(child.tag) != 'link':
            continue
        href = child.attrib.get('href')
        rel = (child.attrib.get('rel') or 'alternate').lower()
        if href and rel in ('alternate', ''):
            link = _safe_http_url(href, base_url)
            if link:
                return link
        text_link = ''.join(child.itertext()).strip()
        link = _safe_http_url(text_link, base_url)
        if link:
            return link
    return None


def _find_image(item, description, content, base_url):
    for node in item.iter():
        name = _local_name(node.tag)
        if name not in ('thumbnail', 'content', 'enclosure'):
            continue
        candidate = node.attrib.get('url') or node.attrib.get('href')
        if not candidate:
            continue
        image_url = _safe_http_url(candidate, base_url)
        if not image_url:
            continue
        media_type = (node.attrib.get('type') or '').lower()
        path = urllib.parse.urlsplit(image_url).path.lower()
        if media_type.startswith(('audio/', 'video/')) or path.endswith(_VIDEO_AUDIO_EXTENSIONS):
            continue
        is_image = media_type.startswith('image/') or path.endswith(_IMAGE_EXTENSIONS)
        if is_image or (name == 'thumbnail' and not media_type):
            return image_url

    for blob in (description, content):
        match = _IMAGE_RE.search(html.unescape(str(blob or '')))
        if match:
            image_url = _safe_http_url(match.group(1), base_url)
            if image_url:
                return image_url
    return None


def _parse_date(value):
    text = str(value or '').strip()
    if not text:
        return datetime.now(timezone.utc)
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except (TypeError, ValueError, OverflowError):
            return datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clip(text, limit):
    text = str(text or '').strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + '…'


def _auto_tags(source, category):
    tags = list(BASE_TAGS)
    tags.append('#' + re.sub(r'\s+', '', source))
    clean_category = re.sub(r'\s+', '', category or '')
    if clean_category and len(clean_category) <= 18 and clean_category != 'ข่าว':
        tags.append('#' + clean_category)
    return tags[:12]


def parse_feed(feed):
    """Fetch and parse one RSS/Atom feed. Return normalized, attributed excerpts."""
    name, key, url, color = feed
    request = urllib.request.Request(url, headers={
        'User-Agent': _USER_AGENT,
        'Accept': 'application/rss+xml, application/atom+xml, application/xml, text/xml, */*',
    })
    with urllib.request.urlopen(request, timeout=FEED_TIMEOUT_SECONDS) as response:
        status = getattr(response, 'status', 200)
        if status < 200 or status >= 300:
            raise urllib.error.HTTPError(url, status, 'RSS request failed', response.headers, None)
        raw = response.read(MAX_FEED_BYTES + 1)
    if len(raw) > MAX_FEED_BYTES:
        raise ValueError('feed exceeds size limit')

    root = ET.fromstring(raw)
    nodes = [node for node in root.iter() if _local_name(node.tag) in ('item', 'entry')]
    normalized = []
    for item in nodes[:MAX_ITEMS_PER_FEED]:
        title = strip_html(_direct_text(item, {'title'}))
        if not title:
            continue
        description = _direct_text(item, {'description', 'summary', 'abstract'})
        content = _direct_text(item, {'encoded', 'content', 'body'})
        link = _item_link(item, url)

        categories = []
        for child in list(item):
            if _local_name(child.tag) == 'category':
                category_text = child.attrib.get('term') or ''.join(child.itertext())
                category_text = strip_html(category_text)
                if category_text:
                    categories.append(category_text)
        category = (categories[0] if categories else 'ข่าว')[:40]

        published = _direct_text(item, {'pubdate', 'published', 'updated', 'date', 'issued'})
        published_at = _parse_date(published)
        excerpt_source = strip_html(description or content)
        excerpt = _clip(excerpt_source, 240)
        # Do not reproduce the complete RSS article body; show only a short attributed excerpt.
        body = _clip(excerpt_source, 420)
        identity = link or title

        normalized.append({
            'id': 'live-' + hashlib.sha1(identity.encode('utf-8')).hexdigest()[:12],
            'title': _clip(title, 240),
            'link': link or '',
            'excerpt': excerpt,
            'body': body,
            'category': category,
            'source': name,
            'sourceColor': color,
            'image': _find_image(item, description, content, url),
            'time': published_at.isoformat(),
            'breaking': False,
            'pinned': False,
            'tags': _auto_tags(name, category),
            'isLive': True,
        })
    return normalized


def _fetch_one(feed):
    try:
        return feed[1], parse_feed(feed), None
    except Exception as error:  # Feed failures are isolated so other sources still appear.
        return feed[1], [], '%s: %s' % (feed[0], type(error).__name__)


def _refresh_cache():
    collected = {}
    errors = []
    with ThreadPoolExecutor(max_workers=len(FEEDS)) as executor:
        futures = {executor.submit(_fetch_one, feed): feed for feed in FEEDS}
        done, pending = wait(futures, timeout=FEED_TIMEOUT_SECONDS + 1.0)
        for future in done:
            key, items, error = future.result()
            collected[key] = items
            if error:
                errors.append(error)
        for future in pending:
            feed = futures[future]
            future.cancel()
            collected[feed[1]] = []
            errors.append('%s: timeout' % feed[0])

    items = []
    for feed in FEEDS:
        items.extend(collected.get(feed[1], []))
    items.sort(key=lambda item: item.get('time') or '', reverse=True)

    now = time.time()
    with _CACHE_LOCK:
        # Preserve the last good feed result during a temporary upstream outage.
        if items or not _CACHE['items']:
            _CACHE['items'] = items[:MAX_TOTAL_ITEMS]
        _CACHE['errors'] = errors
        _CACHE['updated'] = now
        return _payload_locked()


def _payload_locked():
    updated = _CACHE['updated']
    bangkok = timezone(timedelta(hours=7))
    updated_text = datetime.fromtimestamp(updated, timezone.utc).astimezone(bangkok).strftime('%H:%M น.') if updated else ''
    items = list(_CACHE['items'])
    return {
        'ok': bool(items),
        'updated': updated,
        'updatedText': updated_text,
        'count': len(items),
        'errors': list(_CACHE['errors']),
        'sources': [{'name': feed[0], 'key': feed[1], 'color': feed[3]} for feed in FEEDS],
        'items': items,
    }


def get_news(force=False):
    """Return cached news; refresh every five minutes, or immediately when forced."""
    now = time.time()
    with _CACHE_LOCK:
        cached_at = _CACHE['updated']
        is_fresh = bool(cached_at) and (now - cached_at) < CACHE_TTL_SECONDS
        if is_fresh and not force:
            return _payload_locked()

    if force:
        with _REFRESH_LOCK:
            return _refresh_cache()

    if not _REFRESH_LOCK.acquire(blocking=False):
        # Concurrent visitors get a stale result while the first request refreshes.
        with _CACHE_LOCK:
            if _CACHE['updated']:
                return _payload_locked()
        # On a cold start there is no stale copy, so wait for the in-flight fetch.
        with _REFRESH_LOCK:
            with _CACHE_LOCK:
                if _CACHE['updated']:
                    return _payload_locked()
            return _refresh_cache()

    try:
        with _CACHE_LOCK:
            # Another request may have refreshed between the initial check and lock acquisition.
            is_fresh = bool(_CACHE['updated']) and (time.time() - _CACHE['updated']) < CACHE_TTL_SECONDS
            if is_fresh:
                return _payload_locked()
        return _refresh_cache()
    finally:
        _REFRESH_LOCK.release()
