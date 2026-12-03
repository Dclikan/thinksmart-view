#!/usr/bin/env python3
"""汽水音乐后端替换与双模式（qishui-api + H5 兜底）单元测试。"""
import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

QQ_DIR = Path(__file__).resolve().parent.parent / 'qqmusic'
if str(QQ_DIR) not in sys.path:
    sys.path.insert(0, str(QQ_DIR))

import qishui_provider as qp


class TestQishuiProvider(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._cfg = {
            'quality_level': 'lossless',
            'qishui_api_base': '',
            'qishui_sessionid': '',
            'cookies_str': '',
            'user_profile': None,
        }
        qp.configure_hooks(
            load_config_fn=lambda: dict(self._cfg),
            save_config_fn=lambda c: self._cfg.update(c),
            favs_path=Path(self._tmp.name) / 'favs.json',
        )
        with qp._CACHE_LOCK:
            qp._DISCOVER_CACHE.update(ts=0.0, playlists=[])
            qp._TOPLIST_CACHE.clear()
            qp._USER_PL_CACHE.update(ts=0.0, key='', playlists=[])
            qp._SMARTBOX_CACHE.clear()

    def tearDown(self):
        self._tmp.cleanup()

    def test_decrypt_spade_a_passthrough_hex(self):
        hex_k = '00112233445566778899aabbccddeeff'
        self.assertEqual(qp.decrypt_spade_a(hex_k.upper()), hex_k)
        self.assertEqual(qp.decrypt_spade_a(''), '')

    def test_extract_ids(self):
        self.assertEqual(qp.extract_track_id('https://music.douyin.com/qishui/share/track?track_id=7079108541549643812'), '7079108541549643812')
        self.assertEqual(qp.extract_playlist_id('https://music.douyin.com/qishui/share/playlist?playlist_id=7096700219496368135'), '7096700219496368135')
        self.assertEqual(qp.extract_track_id('7079108541549643812'), '7079108541549643812')

    def test_local_favs_roundtrip(self):
        self.assertFalse(qp.qishui_fav_state('7079108541549643812'))
        res = qp.qishui_fav_set('7079108541549643812', True, {'title': '测试曲目', 'artist': '测试歌手', 'cover': 'https://p3-luna.byteimg.com/a.jpg'})
        self.assertTrue(res['ok'])
        self.assertTrue(res['liked'])
        self.assertTrue(qp.qishui_fav_state('7079108541549643812'))
        tracks = qp.qishui_playlist_tracks('local_fav')
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]['title'], '测试曲目')
        res2 = qp.qishui_fav_set('7079108541549643812', False)
        self.assertFalse(res2['liked'])
        self.assertFalse(qp.qishui_fav_state('7079108541549643812'))

    def test_api_mode_search_and_stream_and_lyric(self):
        self._cfg['qishui_api_base'] = 'http://127.0.0.1:3300'

        def fake_http(url, method='GET', params=None, json_body=None, form_body=None, headers=None, timeout=10.0):
            if url.endswith('/search/mixed'):
                payload = {
                    'code': 0,
                    'data': {
                        'tracks': [{
                            'id': '7079108541549643812',
                            'name': '晴天',
                            'duration': 269000,
                            'artists': [{'name': '周杰伦'}],
                            'album': {'name': '叶惠美', 'cover_url': 'https://p3-luna.byteimg.com/cover.jpg'},
                        }]
                    },
                }
                return 200, {}, json.dumps(payload).encode('utf-8')
            if url.endswith('/download/url'):
                payload = {
                    'code': 0,
                    'data': {
                        'audio_url': 'https://v3-luna.douyinvod.com/track.m4a',
                        'hex_key': '00112233445566778899aabbccddeeff',
                    },
                }
                return 200, {}, json.dumps(payload).encode('utf-8')
            if url.endswith('/lyric'):
                payload = {'code': 0, 'data': {'lrc': '[00:01.50]故事的小黄花\n[00:05.00]从出生那年就飘着'}}
                return 200, {}, json.dumps(payload).encode('utf-8')
            return 404, {}, b'{}'

        with mock.patch.object(qp, '_http_request', side_effect=fake_http):
            tracks = qp.qishui_search('晴天', limit=10)
            self.assertEqual(len(tracks), 1)
            self.assertEqual(tracks[0]['mid'], '7079108541549643812')
            self.assertEqual(tracks[0]['duration'], 269)
            self.assertEqual(tracks[0]['source'], '汽水音乐')

            stream = qp.resolve_qishui_stream('7079108541549643812')
            self.assertEqual(stream['url'], 'https://v3-luna.douyinvod.com/track.m4a')
            self.assertEqual(stream['decryption_key'], '00112233445566778899aabbccddeeff')

            lrc = qp.qishui_lyric('7079108541549643812')
            self.assertEqual(len(lrc), 2)
            self.assertEqual(lrc[0], (1.5, '故事的小黄花'))

    def test_h5_fallback_stream(self):
        # 未配置外部 API 时自动走 H5 SEO 兜底
        def fake_http(url, method='GET', params=None, json_body=None, form_body=None, headers=None, timeout=10.0):
            if '/luna/h5/seo_track' in url:
                vm = json.dumps({'video_list': [{'main_url': 'https://v3-luna.douyinvod.com/h5.m4a'}]})
                body = {
                    'seo_track': {'track': {'id': '7079108541549643812', 'name': '稻香'}},
                    'track_player': {'video_model': vm},
                    'lyric': {'content': '[00:02.00]对这个世界如果你有太多的抱怨'},
                }
                return 200, {}, json.dumps(body).encode('utf-8')
            return 404, {}, b'{}'

        with mock.patch.object(qp, '_http_request', side_effect=fake_http):
            stream = qp.resolve_qishui_stream('7079108541549643812')
            self.assertEqual(stream['url'], 'https://v3-luna.douyinvod.com/h5.m4a')
            lrc = qp.qishui_lyric('7079108541549643812')
            self.assertEqual(lrc[0], (2.0, '对这个世界如果你有太多的抱怨'))

    def test_qr_login_flow(self):
        self._cfg['qishui_api_base'] = 'http://127.0.0.1:3300'

        def fake_http(url, method='GET', params=None, json_body=None, form_body=None, headers=None, timeout=10.0):
            if url.endswith('/auth/qrcode'):
                return 200, {}, json.dumps({
                    'code': 0,
                    'data': {'token': 'tok123', 'qrcode': 'iVBORw0KGgoAAAANSUhEUg==', 'copywriting': '请用抖音扫码'},
                }).encode('utf-8')
            if url.endswith('/auth/qrcode/status'):
                return 200, {}, json.dumps({
                    'code': 0,
                    'data': {'status': 'confirmed', 'auth': {'sessionid': 'abcdef1234567890abcdef'}},
                }).encode('utf-8')
            if url.endswith('/auth/me'):
                return 200, {}, json.dumps({
                    'code': 0,
                    'data': {'profile': {'id': '998877', 'nickname': '汽水测试员', 'is_vip': True}},
                }).encode('utf-8')
            return 404, {}, b'{}'

        with mock.patch.object(qp, '_http_request', side_effect=fake_http):
            qr = qp.qishui_qr_create()
            self.assertTrue(qr['ok'])
            self.assertEqual(qr['qrsig'], 'tok123')
            self.assertTrue(qr['qr_img'].startswith('data:image/png;base64,'))
            chk = qp.qishui_qr_check('tok123')
            self.assertTrue(chk['ok'])
            self.assertEqual(chk['code'], 0)
            self.assertEqual(self._cfg['qishui_sessionid'], 'abcdef1234567890abcdef')
            self.assertEqual(self._cfg['user_profile']['nickname'], '汽水测试员')


if __name__ == '__main__':
    unittest.main()
