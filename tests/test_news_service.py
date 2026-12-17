import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from unittest.mock import patch

import api.news
import news_service


RSS_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
  <channel>
    <item>
      <title>ข่าวทดสอบ &amp; อัปเดต</title>
      <link>https://example.com/news/1</link>
      <description><![CDATA[<p>คำโปรยข่าว <script>alert(1)</script> พร้อมภาพ <img src="//cdn.example.com/story.jpg"></p>]]></description>
      <pubDate>Thu, 17 Dec 2026 09:00:00 +0000</pubDate>
      <category>สังคม</category>
      <media:thumbnail url="https://cdn.example.com/story.jpg" />
    </item>
  </channel>
</rss>'''.encode('utf-8')


ATOM_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>ข่าว Atom</title>
    <link rel="alternate" href="https://example.com/atom/1" />
    <summary>สรุปข่าว Atom</summary>
    <updated>2026-12-17T10:00:00Z</updated>
  </entry>
</feed>'''.encode('utf-8')


class FakeResponse(io.BytesIO):
    status = 200


class NewsServiceTests(unittest.TestCase):
    def test_parses_rss_and_sanitizes_excerpt(self):
        with patch('news_service.urllib.request.urlopen', return_value=FakeResponse(RSS_XML)):
            items = news_service.parse_feed(news_service.FEEDS[0])

        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item['title'], 'ข่าวทดสอบ & อัปเดต')
        self.assertEqual(item['link'], 'https://example.com/news/1')
        self.assertEqual(item['image'], 'https://cdn.example.com/story.jpg')
        self.assertNotIn('alert', item['body'])
        self.assertEqual(item['excerpt'], 'คำโปรยข่าว พร้อมภาพ')
        self.assertEqual(item['source'], 'ข่าวสด')
        self.assertTrue(item['time'].endswith('+00:00'))
        self.assertLessEqual(len(item['body']), 420)

    def test_parses_atom_links_and_dates(self):
        with patch('news_service.urllib.request.urlopen', return_value=FakeResponse(ATOM_XML)):
            items = news_service.parse_feed(news_service.FEEDS[1])

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['title'], 'ข่าว Atom')
        self.assertEqual(items[0]['link'], 'https://example.com/atom/1')
        self.assertEqual(items[0]['excerpt'], 'สรุปข่าว Atom')
        self.assertEqual(items[0]['time'], '2026-12-17T10:00:00+00:00')

    def test_rejects_non_http_links_and_images(self):
        xml = '''<rss><channel><item>
          <title>ลิงก์ไม่ปลอดภัย</title>
          <link>javascript:alert(1)</link>
          <description><![CDATA[<img src="data:image/png;base64,AAAA">]]></description>
        </item></channel></rss>'''.encode('utf-8')
        with patch('news_service.urllib.request.urlopen', return_value=FakeResponse(xml)):
            items = news_service.parse_feed(news_service.FEEDS[0])

        self.assertEqual(items[0]['link'], '')
        self.assertIsNone(items[0]['image'])

    def test_strip_html_decodes_entities(self):
        self.assertEqual(news_service.strip_html('<p>ข่าว &amp; ข้อมูล</p>'), 'ข่าว & ข้อมูล')

    def test_vercel_handler_serves_json_and_bypasses_cache_on_refresh(self):
        payload = {'ok': True, 'count': 1, 'items': [{'title': 'ทดสอบ'}]}
        with patch('api.news.get_news', return_value=payload) as get_news:
            server = ThreadingHTTPServer(('127.0.0.1', 0), api.news.handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base_url = 'http://127.0.0.1:%d/api/news' % server.server_address[1]
                with urlopen(base_url) as response:
                    result = json.loads(response.read().decode('utf-8'))
                    self.assertEqual(response.headers.get('Content-Type'), 'application/json; charset=utf-8')
                    self.assertIn('s-maxage=', response.headers.get('Cache-Control', ''))
                self.assertEqual(result['items'][0]['title'], 'ทดสอบ')
                get_news.assert_called_once_with(force=False)

                get_news.reset_mock()
                with urlopen(base_url + '?refresh=1&_=123') as response:
                    self.assertEqual(response.headers.get('Cache-Control'), 'no-store')
                get_news.assert_called_once_with(force=True)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
