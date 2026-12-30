import json
import signal
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import torrserver_sync as sync


class DeduplicationTest(unittest.TestCase):
    def test_detect_season_range(self):
        self.assertEqual(sync.detect_season_range("ДжоДжо (7 сезон: 1-12)"), (7, 7))
        self.assertEqual(sync.detect_season_range("Атака титанов (1-4 сезоны)"), (1, 4))
        self.assertEqual(sync.detect_season_range("Show Seasons 2-5"), (2, 5))
        self.assertEqual(sync.detect_season_range("Show S01-S03"), (1, 3))
        self.assertEqual(sync.detect_season_range("Show S02 1080p"), (2, 2))
        self.assertIsNone(sync.detect_season_range("Show S02E05 1080p"))

    def test_movies_and_shows_dedup_rules(self):
        entries = [
            {"idx": 0, "hash": "m_old", "ts": 100, "bucket": "movies", "ident": ("tmdb", "1"), "srange": None},
            {"idx": 1, "hash": "m_new", "ts": 200, "bucket": "movies", "ident": ("tmdb", "1"), "srange": None},
            # Разные годы без tmdb — не дубли (ремейк)
            {"idx": 2, "hash": "r_1990", "ts": 100, "bucket": "movies", "ident": ("name", "dune|1984"), "srange": None},
            {"idx": 3, "hash": "r_2021", "ts": 200, "bucket": "movies", "ident": ("name", "dune|2021"), "srange": None},
            # Один и тот же сезон сериала — заменяем старый
            {"idx": 4, "hash": "s7_old", "ts": 100, "bucket": "shows", "ident": ("tmdb", "45"), "srange": (7, 7)},
            {"idx": 5, "hash": "s7_new", "ts": 200, "bucket": "shows", "ident": ("tmdb", "45"), "srange": (7, 7)},
            # Разные сезоны — сохраняем оба
            {"idx": 6, "hash": "f_s1", "ts": 100, "bucket": "shows", "ident": ("name", "fallout|"), "srange": (1, 1)},
            {"idx": 7, "hash": "f_s2", "ts": 200, "bucket": "shows", "ident": ("name", "fallout|"), "srange": (2, 2)},
            # Новый полный пак покрывает старый сезон — старый убираем
            {"idx": 8, "hash": "aot_s4", "ts": 100, "bucket": "shows", "ident": ("tmdb", "1429"), "srange": (4, 4)},
            {"idx": 9, "hash": "aot_all", "ts": 200, "bucket": "shows", "ident": ("tmdb", "1429"), "srange": (1, 4)},
            # Старый полный пак + новый одиночный сезон — пак НЕ удаляем
            {"idx": 10, "hash": "boys_all", "ts": 100, "bucket": "shows", "ident": ("name", "boys|"), "srange": (1, 5)},
            {"idx": 11, "hash": "boys_s1", "ts": 200, "bucket": "shows", "ident": ("name", "boys|"), "srange": (1, 1)},
        ]
        kept, dropped = sync.deduplicate_entries(entries)
        self.assertEqual({e["hash"] for e in dropped}, {"m_old", "s7_old", "aot_s4"})
        self.assertIn("boys_all", {e["hash"] for e in kept})
        self.assertIn("r_1990", {e["hash"] for e in kept})
        self.assertIn("f_s1", {e["hash"] for e in kept})
        self.assertIn("f_s2", {e["hash"] for e in kept})

    def test_sync_once_removes_duplicate_and_skips_broken_newer(self):
        torrents = [
            {
                "hash": "old111",
                "timestamp": 100,
                "category": "movie",
                "title": "[LAMPA] Dune (2026)",
                "data": json.dumps({"movie": {"id": 99, "title": "Dune", "release_date": "2026-01-01"}}),
                "file_stats": [{"id": 1, "path": "Dune.old.mkv", "length": 1_000_000_000}],
            },
            {
                "hash": "new222",
                "timestamp": 200,
                "category": "movie",
                "title": "[LAMPA] Dune (2026)",
                "data": json.dumps({"movie": {"id": 99, "title": "Dune", "release_date": "2026-01-01"}}),
                "file_stats": [{"id": 1, "path": "Dune.new.mkv", "length": 2_000_000_000}],
            },
            # Битая ещё более новая раздача без видеофайлов не должна вытеснить new222
            {
                "hash": "bad333",
                "timestamp": 300,
                "category": "movie",
                "title": "[LAMPA] Dune (2026)",
                "data": json.dumps({"movie": {"id": 99, "title": "Dune", "release_date": "2026-01-01"}}),
                "file_stats": [],
            },
        ]
        calls = []

        def fake_post(payload, timeout=10):
            calls.append(payload)
            return torrents if payload.get("action") == "list" else None

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with (
                mock.patch.object(sync, "OUT_DIR", out),
                mock.patch.object(sync, "CACHE_FILE", out / ".torrserver_cache.json"),
                mock.patch.object(sync, "DEDUP_MODE", "torrserver"),
                mock.patch.object(sync, "ts_post", side_effect=fake_post),
                mock.patch.object(sync, "fetch_m3u_files", return_value=[]),
            ):
                changed, n_torr, n_strm = sync.sync_once()
                self.assertTrue(changed)
                self.assertEqual(n_torr, 3)
                self.assertEqual(n_strm, 1)
                strms = list(out.rglob("*.strm"))
                self.assertEqual(len(strms), 1)
                self.assertEqual(strms[0].name, "Dune.new.strm")
                self.assertIn({"action": "rem", "hash": "old111"}, calls)
                self.assertNotIn({"action": "rem", "hash": "new222"}, calls)

    def test_main_exits_cleanly_on_sigterm(self):
        handlers = {}

        def fake_signal(sig, handler):
            handlers[sig] = handler

        def fake_sync():
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            return False, 0, 0

        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(sync, "OUT_DIR", Path(tmp)),
                mock.patch.object(sync, "INTERVAL", 60),
                mock.patch.object(sync, "sync_once", side_effect=fake_sync),
                mock.patch.object(sync.signal, "signal", side_effect=fake_signal),
                mock.patch.object(sync.sys, "argv", ["torrserver_sync.py"]),
            ):
                sync.main()
        self.assertIn(signal.SIGTERM, handlers)
        self.assertIn(signal.SIGINT, handlers)


if __name__ == "__main__":
    unittest.main()
