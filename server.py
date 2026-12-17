#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Local development server for Fam Ai ข่าวสด.

Run with: python3 server.py
The deployed website uses Vercel's static hosting and api/news.py instead.
"""

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from urllib.parse import parse_qs, urlsplit

from news_service import get_news


PORT = int(os.environ.get('PORT', '8000'))
ROOT = os.path.dirname(os.path.abspath(__file__))


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path in ('/api/news', '/api/refresh'):
            try:
                force = parsed.path == '/api/refresh' or parse_qs(parsed.query).get('refresh') == ['1']
                self.send_json(get_news(force=force))
            except Exception:
                self.send_json({
                    'ok': False,
                    'count': 0,
                    'items': [],
                    'errors': ['news service temporarily unavailable'],
                }, status=500)
            return
        if parsed.path == '/api/health':
            self.send_json({'ok': True, 'service': 'fam-ai-news'})
            return
        super().do_GET()

    def send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print('%s - %s' % (self.address_string(), fmt % args))


if __name__ == '__main__':
    server = ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
    print('Fam Ai ข่าวสด ready at http://0.0.0.0:%d' % PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nStopping Fam Ai ข่าวสด server...')
    finally:
        server.server_close()
