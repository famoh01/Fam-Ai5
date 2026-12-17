#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Vercel serverless endpoint for live RSS headlines at /api/news."""

import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from news_service import CACHE_TTL_SECONDS, get_news


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            query = parse_qs(urlsplit(self.path).query)
            force_refresh = query.get('refresh', ['0'])[-1] == '1'
            payload = get_news(force=force_refresh)
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if force_refresh:
                self.send_header('Cache-Control', 'no-store')
            else:
                max_age = CACHE_TTL_SECONDS if payload.get('ok') else 30
                self.send_header(
                    'Cache-Control',
                    'public, s-maxage=%d, stale-while-revalidate=600' % max_age,
                )
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            body = json.dumps({
                'ok': False,
                'count': 0,
                'items': [],
                'errors': ['news service temporarily unavailable'],
            }, ensure_ascii=False).encode('utf-8')
            self.send_response(500)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, _format, *_args):
        # Keep serverless logs concise; Vercel records the request separately.
        return
