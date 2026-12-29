import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from scraper import (
    GVNRWScraper,
    LeagueGroupTable,
    TeamStanding,
    MatchdayDetail,
    MatchdayTeamResult,
    PlayerScore,
    create_golf_icon_png,
    generate_pwa_icons,
    generate_pwa_manifest,
    generate_pwa_service_worker,
    generate_pwa_files,
    generate_app_js,
    deploy_to_github,
    compute_data_hash,
    extract_dataset_from_html,
    extract_dataset_hash_from_html,
    parse_args,
    main,
    load_env,
    sanitize_field,
    sanitize_text,
    sanitize_numeric,
    sanitize_url,
    validate_dataset_plausibility,
    safe_request_get,
    safe_request_post,
)


class TestGVNRWScraper(unittest.TestCase):
    def setUp(self):
        self.scraper = GVNRWScraper()

    def test_parse_html_table(self):
        sample_html = """
        <html>
            <body>
                <table class="responstable">
                    <thead>
                        <tr>
                            <th>Platz</th>
                            <th>Club</th>
                            <th>1. Spieltag</th>
                            <th>Punkte</th>
                            <th>Gesamt-Punkte</th>
                            <th>Schläge über CR-Wert</th>
                            <th>Ø über CR</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr>
                            <td>1</td>
                            <td>Bochumer GC</td>
                            <td>43</td>
                            <td>4</td>
                            <td>14</td>
                            <td>105.0</td>
                            <td>26.3</td>
                        </tr>
                        <tr>
                            <td>2</td>
                            <td>Hösel</td>
                            <td>50</td>
                            <td>3</td>
                            <td>12</td>
                            <td>134.0</td>
                            <td>33.5</td>
                        </tr>
                    </tbody>
                </table>
            </body>
        </html>
        """
        table = self.scraper.parse_html_table(
            sample_html,
            table_selector="table.responstable",
            group_name="Liga 1.A",
            year="2026",
        )

        self.assertEqual(table.league_name, "NRW-MM Herren AK 50")
        self.assertEqual(table.group_name, "Liga 1.A")
        self.assertEqual(table.year, "2026")
        self.assertEqual(len(table.teams), 2)

        team1 = table.teams[0]
        self.assertEqual(team1.rank, "1")
        self.assertEqual(team1.club, "Bochumer GC")
        self.assertEqual(team1.points, "14")
        self.assertEqual(team1.cr_score, "105.0")
        self.assertEqual(team1.avg_cr, "26.3")

    def test_empty_table(self):
        empty_html = "<div>Keine Tabelle vorhanden</div>"
        table = self.scraper.parse_html_table(empty_html)
        self.assertEqual(len(table.teams), 0)
        self.assertEqual(len(table.headers), 0)

    def test_build_matchday_details_and_streichergebnis(self):
        headers = [
            "Platz", "Club",
            "1. Spieltag", "Punkte",
            "Gesamt-Punkte", "Schläge über CR-Wert", "Ø über CR"
        ]
        teams = [
            TeamStanding(
                rank="1",
                club="Hubbelrath 1",
                points="6",
                raw_data=["1", "Hubbelrath 1", "50.5", "6", "6", "50.5", "50.5"],
            ),
            TeamStanding(
                rank="2",
                club="Mülheim an der Ruhr 1",
                points="5",
                raw_data=["2", "Mülheim an der Ruhr 1", "70.5 **", "5", "5", "70.5", "70.5"],
            ),
        ]
        table = LeagueGroupTable(
            league_name="NRW-MM Herren AK 50",
            group_name="Liga 2.A",
            year="2026",
            headers=headers,
            teams=teams,
            matchday_dates={"1. Spieltag": "2026-04-25"},
        )

        # Mock player data for Mülheim (6 players)
        mock_player_days = [
            {
                "name": "1. Spieltag",
                "date": "2026-04-25 00:00:00",
                "clubname": "im GC Mülheim",
                "tee": "Par: 72",
                "players": [
                    {"name": "P1", "familyname": "A", "hcp": "2.0", "playinhcp": "2", "erg_brutto": "76", "plusCR": "4.1"},
                    {"name": "P2", "familyname": "B", "hcp": "3.0", "playinhcp": "3", "erg_brutto": "78", "plusCR": "6.1"},
                    {"name": "P3", "familyname": "C", "hcp": "4.0", "playinhcp": "4", "erg_brutto": "79", "plusCR": "7.1"},
                    {"name": "P4", "familyname": "D", "hcp": "5.0", "playinhcp": "5", "erg_brutto": "80", "plusCR": "8.1"},
                    {"name": "P5", "familyname": "E", "hcp": "6.0", "playinhcp": "6", "erg_brutto": "81", "plusCR": "9.1"},
                    {"name": "P6", "familyname": "F", "hcp": "7.0", "playinhcp": "7", "erg_brutto": "90", "plusCR": "18.1"},  # Streichergebnis!
                ],
            }
        ]

        with patch.object(self.scraper, "fetch_team_player_results", return_value=mock_player_days):
            details = self.scraper.build_matchday_details(table, target_team_id=17503)

        self.assertIn("1. Spieltag", details)
        d1 = details["1. Spieltag"]
        self.assertEqual(d1.date, "2026-04-25")
        self.assertEqual(d1.venue, "im GC Mülheim")
        self.assertEqual(len(d1.team_results), 2)

        # Ranking check
        self.assertEqual(d1.team_results[0].team_name, "Hubbelrath 1")
        self.assertEqual(d1.team_results[0].points, "6")
        self.assertEqual(d1.team_results[1].team_name, "Mülheim an der Ruhr 1")
        self.assertEqual(d1.team_results[1].points, "5")
        self.assertTrue(d1.team_results[1].is_home)

        # Player check: 6 players, P6 must be marked as Streichergebnis
        self.assertEqual(len(d1.players), 6)
        self.assertFalse(d1.players[0].is_streichergebnis)
        self.assertTrue(d1.players[5].is_streichergebnis)
        self.assertEqual(d1.players[5].familyname, "F")

    def test_canceled_and_rescheduled_detection(self):
        headers = [
            "Platz", "Club",
            "1. Spieltag", "Punkte",
            "2. Spieltag", "Punkte",
            "3. Spieltag", "Punkte",
            "5. Spieltag", "Punkte",
            "4. Spieltag", "Punkte",
        ]
        # 2. Spieltag has no scores, 4. Spieltag is played after 5. Spieltag
        teams = [
            TeamStanding(
                rank="1",
                club="Team A",
                points="15",
                raw_data=["1", "Team A", "80", "5", "", "", "85", "5", "90", "5", "95", "5"],
            )
        ]
        table = LeagueGroupTable(
            league_name="NRW-MM Herren AK 50",
            group_name="Liga 6.H",
            year="2026",
            headers=headers,
            teams=teams,
            matchday_dates={
                "1. Spieltag": "2026-04-25",
                "2. Spieltag": "2026-05-02",
                "3. Spieltag": "2026-06-20",
                "5. Spieltag": "2026-08-15",
                "4. Spieltag": "2026-09-19",
            },
        )
        details = self.scraper.build_matchday_details(table)
        self.assertFalse(details["1. Spieltag"].is_canceled)
        self.assertTrue(details["2. Spieltag"].is_canceled)
        self.assertEqual(details["2. Spieltag"].status_note, "Ausgefallen / Nicht ausgetragen")
        self.assertTrue(details["4. Spieltag"].is_rescheduled)
        self.assertEqual(details["2. Spieltag"].linked_rescheduled_day, "4. Spieltag")
        self.assertEqual(details["4. Spieltag"].linked_canceled_day, "2. Spieltag")

        # Future season test (e.g. 2027: no days played yet)
        empty_teams = [
            TeamStanding(
                rank="1",
                club="Team B",
                points="",
                raw_data=["1", "Team B", "", "", "", "", "", "", "", "", "", ""],
            )
        ]
        future_table = LeagueGroupTable(
            league_name="NRW-MM Herren AK 50",
            group_name="Liga 2.A",
            year="2027",
            headers=headers,
            teams=empty_teams,
            matchday_dates={"1. Spieltag": "2027-04-24", "2. Spieltag": "2027-05-08"},
        )
        future_details = self.scraper.build_matchday_details(future_table)
        for d in future_details.values():
            self.assertFalse(d.is_canceled, "Future matchdays must not be marked as canceled")
            self.assertFalse(d.is_rescheduled)

    def test_multi_team_player_results(self):
        headers = [
            "Platz", "Club",
            "1. Spieltag", "Punkte",
        ]
        teams = [
            TeamStanding(
                rank="1",
                club="Hubbelrath 1",
                points="6",
                team_id="17494",
                raw_data=["1", "Hubbelrath 1", "50.5", "6"],
            ),
            TeamStanding(
                rank="2",
                club="Mülheim an der Ruhr 1",
                points="5",
                team_id="17503",
                raw_data=["2", "Mülheim an der Ruhr 1", "70.5", "5"],
            ),
        ]
        table = LeagueGroupTable(
            league_name="NRW-MM Herren AK 50",
            group_name="Liga 2.A",
            year="2026",
            headers=headers,
            teams=teams,
            matchday_dates={"1. Spieltag": "2026-04-25"},
        )

        def mock_fetch(team_id):
            if str(team_id) == "17494":
                return [{
                    "name": "1. Spieltag",
                    "players": [
                        {"name": "Hubbel", "familyname": "Player", "hcp": "1.0", "playinhcp": "1", "erg_brutto": "75", "plusCR": "3.0"}
                    ]
                }]
            else:
                return [{
                    "name": "1. Spieltag",
                    "players": [
                        {"name": "Mülheim", "familyname": "Player", "hcp": "2.0", "playinhcp": "2", "erg_brutto": "77", "plusCR": "5.0"}
                    ]
                }]

        with patch.object(self.scraper, "fetch_team_player_results", side_effect=mock_fetch):
            details = self.scraper.build_matchday_details(table)

        d1 = details["1. Spieltag"]
        # players (backward compatibility) should be Mülheim
        self.assertEqual(len(d1.players), 1)
        self.assertEqual(d1.players[0].name, "Mülheim")

        # players_by_team must contain both teams
        self.assertIn("Hubbelrath 1", d1.players_by_team)
        self.assertIn("Mülheim an der Ruhr 1", d1.players_by_team)
        self.assertEqual(d1.players_by_team["Hubbelrath 1"][0].name, "Hubbel")
        self.assertEqual(d1.players_by_team["Mülheim an der Ruhr 1"][0].name, "Mülheim")

        # team_results entries must have their respective players and team_id
        tr_hub = next(tr for tr in d1.team_results if tr.team_name == "Hubbelrath 1")
        tr_mul = next(tr for tr in d1.team_results if tr.team_name == "Mülheim an der Ruhr 1")
        self.assertEqual(tr_hub.team_id, "17494")
        self.assertEqual(len(tr_hub.players), 1)
        self.assertEqual(tr_hub.players[0].name, "Hubbel")
        self.assertEqual(tr_mul.team_id, "17503")
        self.assertEqual(len(tr_mul.players), 1)
        self.assertEqual(tr_mul.players[0].name, "Mülheim")

    def test_interactive_mobile_html_generation(self):
        dataset = {
            "2026": {
                "1": {
                    "league_name": "NRW-MM Herren AK 50",
                    "group_name": "Liga 2.A",
                    "year": "2026",
                    "headers": ["Platz", "Club", "1. Spieltag", "Punkte"],
                    "teams": [
                        {
                            "rank": "1",
                            "club": "Mülheim an der Ruhr 1",
                            "points": "22",
                            "avg_cr": "62.8",
                        }
                    ],
                    "matchdays_details": {
                        "1. Spieltag": {
                            "day_name": "1. Spieltag",
                            "date": "2026-04-25",
                            "venue": "im GC Mülheim",
                            "team_results": [
                                {
                                    "team_name": "Mülheim an der Ruhr 1",
                                    "score": "70.5",
                                    "points": "3",
                                    "is_home": True,
                                    "rank": 3,
                                }
                            ],
                            "players": [
                                {
                                    "name": "Frank",
                                    "familyname": "Bielert",
                                    "hcp": "1.4",
                                    "playinhcp": "2",
                                    "erg_brutto": "77",
                                    "plus_cr": "5.1",
                                    "is_streichergebnis": False,
                                    "pars": [4, 3, 4, 5, 4, 3, 5, 3, 5, 36, 4, 3, 5, 4, 4, 5, 4, 3, 4, 36, 72],
                                    "scores": [4, 2, 5, 5, 5, 4, 5, 4, 5, 39, 5, 3, 6, 4, 4, 5, 4, 3, 4, 38, 77],
                                }
                            ],
                        }
                    },
                }
            }
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / "ergebnisse.html"
            custom_time = "14.11.2026, 18:30 Uhr"
            self.scraper.generate_interactive_mobile_html(
                dataset, filepath=out_file, timestamp=custom_time
            )
            self.assertTrue(out_file.exists())
            html = out_file.read_text(encoding="utf-8")
            self.assertIn('<link rel="stylesheet" href="styles.css">', html)
            self.assertNotIn("cdn.tailwindcss.com", html)
            self.assertNotIn("unsafe-inline", html)
            self.assertIn("Letztes Update:", html)
            self.assertIn(custom_time, html)

            # CSP & External Script Checks
            self.assertIn("Content-Security-Policy", html)
            self.assertIn('<meta name="robots" content="noindex, nofollow">', html)
            self.assertIn("script-src 'self' https://cloud.umami.is;", html)
            self.assertIn("style-src 'self';", html)
            self.assertIn("https://cloud.umami.is/script.js", html)
            self.assertIn('data-website-id="6613eab4-a2b8-456c-9894-f7b86d040628"', html)
            self.assertIn('data-domains="dirkono.github.io"', html)
            self.assertIn("connect-src 'self' https://cloud.umami.is", html)
            self.assertIn("form-action 'self'", html)
            self.assertIn("default-src 'self'", html)
            self.assertIn("object-src 'none'", html)
            self.assertIn("base-uri 'self'", html)
            self.assertIn('<script src="app.js" defer></script>', html)
            self.assertIn('<script id="golf-data" type="application/json">', html)
            self.assertIn('id="modalRankGapBanner"', html)
            self.assertIn('id="mainTabMvp"', html)
            self.assertIn('id="mvpViewSection"', html)
            self.assertIn('id="mvpMinAppsCheckbox"', html)
            self.assertIn('id="mainTabCalc"', html)
            self.assertIn('id="calcViewSection"', html)
            self.assertIn('id="calcResetBtn"', html)
            self.assertIn('id="calcClinchSummary"', html)
            self.assertIn('id="opponentScoutingSection"', html)
            self.assertIn('id="nextMatchdayBanner"', html)
            self.assertNotIn("onclick=", html)
            self.assertNotIn("onchange=", html)
            self.assertIn("Frank", html)
            self.assertIn("Bielert", html)

            # app.js Checks
            app_js_file = out_file.parent / "app.js"
            self.assertTrue(app_js_file.exists())
            app_js = app_js_file.read_text(encoding="utf-8")
            self.assertIn("GVNRW_DATA", app_js)
            self.assertIn("setYear", app_js)
            self.assertIn("setTeam", app_js)
            self.assertIn("openMatchdayModal", app_js)
            self.assertIn("computeClinchAnalysis", app_js)
            self.assertIn("buildOpponentScoutingList", app_js)
            self.assertIn("umami.disabled", app_js)
            self.assertIn("formatHole", app_js)
            self.assertIn("navigator.serviceWorker.register('./sw.js')", app_js)

            # PWA & Mobile Web App Meta-Tags prüfen
            self.assertIn('<link rel="manifest" href="manifest.json">', html)
            self.assertIn('<meta name="theme-color" content="#006eb7">', html)
            self.assertIn('<meta name="apple-mobile-web-app-capable" content="yes">', html)
            self.assertIn('<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">', html)
            self.assertIn('<meta name="apple-mobile-web-app-title" content="AK 50 Golf">', html)
            self.assertIn('<link rel="apple-touch-icon" href="icon-192.png">', html)
            self.assertIn('<link rel="icon" type="image/png" href="icon-192.png">', html)

    def test_pwa_icons_generation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            icons = generate_pwa_icons(output_dir=tmpdir, force=True)
            p192 = icons["icon-192"]
            p512 = icons["icon-512"]
            self.assertTrue(p192.exists())
            self.assertTrue(p512.exists())

            b192 = p192.read_bytes()
            b512 = p512.read_bytes()
            self.assertTrue(b192.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertTrue(b512.startswith(b"\x89PNG\r\n\x1a\n"))

            w192, h192 = struct.unpack(">II", b192[16:24])
            w512, h512 = struct.unpack(">II", b512[16:24])
            self.assertEqual((w192, h192), (192, 192))
            self.assertEqual((w512, h512), (512, 512))

    def test_pwa_manifest_generation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest_path = generate_pwa_manifest(output_dir=tmpdir)
            self.assertTrue(manifest_path.exists())
            data = json.loads(manifest_path.read_text(encoding="utf-8"))

            self.assertEqual(data.get("name"), "GC Mülheim AK 50")
            self.assertEqual(data.get("short_name"), "AK 50 Golf")
            self.assertEqual(data.get("display"), "standalone")
            self.assertEqual(data.get("background_color"), "#ffffff")
            self.assertEqual(data.get("theme_color"), "#006eb7")
            self.assertEqual(data.get("start_url"), "./index.html")

            icons = data.get("icons", [])
            icon_srcs = [i.get("src") for i in icons]
            self.assertIn("icon-192.png", icon_srcs)
            self.assertIn("icon-512.png", icon_srcs)

    def test_pwa_service_worker_generation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sw_path = generate_pwa_service_worker(output_dir=tmpdir)
            self.assertTrue(sw_path.exists())
            sw_code = sw_path.read_text(encoding="utf-8")

            # Network-First Strategie & Same-Origin-Schutz
            self.assertIn("fetch(event.request)", sw_code)
            self.assertIn("caches.match(event.request)", sw_code)
            self.assertIn("reqUrl.origin !== self.location.origin", sw_code)
            self.assertIn("networkResponse.type === 'basic'", sw_code)
            self.assertIn("caches.open", sw_code)
            self.assertIn("app.js", sw_code)
            self.assertIn("styles.css", sw_code)
            self.assertIn("manifest.json", sw_code)
            self.assertIn("icon-192.png", sw_code)
            self.assertIn("icon-512.png", sw_code)

    def test_generate_app_js(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            app_js_path = generate_app_js(output_dir=tmpdir)
            self.assertTrue(app_js_path.exists())
            code = app_js_path.read_text(encoding="utf-8")
            self.assertIn("window.tailwind.config", code)
            self.assertIn("#006eb7", code)
            self.assertIn("GVNRW_DATA", code)
            self.assertIn("addEventListener", code)
            self.assertIn("openShareModal", code)
            self.assertIn("openMatchdayModal", code)
            self.assertIn("getStreicherIndex", code)
            self.assertIn("computeMatchdayRankGap", code)
            self.assertIn("parseScoreOverCr", code)
            self.assertIn("isNonCountingStatus", code)
            self.assertIn("computeTeamMvpStats", code)
            self.assertIn("renderMvpView", code)
            self.assertIn("switchMainTab", code)
            self.assertIn("buildCalculatorContext", code)
            self.assertIn("applyCalcRankChange", code)
            self.assertIn("computeProjectedStandings", code)
            self.assertIn("renderCalcView", code)
            self.assertIn("getNextUpcomingMatchday", code)
            self.assertIn("buildSeasonIcs", code)
            self.assertIn("downloadSeasonCalendar", code)
            self.assertIn("function trackEvent", code)
            self.assertIn("sanitizeYearParam", code)
            self.assertIn("sanitizeTeamParam", code)
            self.assertIn("noopener,noreferrer", code)
            self.assertIn("tab-wechsel", code)
            self.assertIn("team-wechsel", code)
            self.assertIn("saison-wechsel", code)

    def test_compute_data_hash(self):
        data_a = {"2026": {"1": {"rank": "1", "points": "10"}}}
        data_b = {"2026": {"1": {"points": "10", "rank": "1"}}}  # Key order different
        data_c = {"2026": {"1": {"rank": "2", "points": "8"}}}

        hash_a = compute_data_hash(data_a)
        hash_b = compute_data_hash(data_b)
        hash_c = compute_data_hash(data_c)

        self.assertEqual(hash_a, hash_b, "Hash must be stable regardless of key insertion order")
        self.assertNotEqual(hash_a, hash_c, "Hash must change when data values change")

    def test_parse_args_flags(self):
        args_default = parse_args([])
        self.assertEqual(args_default.year, "2026")
        self.assertEqual(args_default.team, "1")
        self.assertFalse(args_default.force)
        self.assertFalse(args_default.local)

        args_custom = parse_args(["--year", "2025", "--team", "2", "--force", "--local", "--skip-unchanged"])
        self.assertEqual(args_custom.year, "2025")
        self.assertEqual(args_custom.team, "2")
        self.assertTrue(args_custom.force)
        self.assertTrue(args_custom.local)
        self.assertTrue(args_custom.skip_unchanged)

    def test_extract_dataset_hash_from_html_and_skip_unchanged(self):
        import os

        sample_dataset = {
            "2026": {
                "1": {
                    "group_name": "Liga 2.A",
                    "teams": [{"rank": "1", "club": "Mülheim an der Ruhr 1", "points": "6", "avg_cr": "50.0"}],
                    "matchdays_details": {
                        "1. Spieltag": {
                            "day_name": "1. Spieltag",
                            "date": "2026-04-25",
                            "venue": "im GC Mülheim",
                            "team_results": [],
                            "players": [],
                        }
                    },
                }
            }
        }
        expected_hash = compute_data_hash(sample_dataset)

        with tempfile.TemporaryDirectory() as tmpdir:
            html_file = Path(tmpdir) / "index.html"
            self.scraper.generate_interactive_mobile_html(
                sample_dataset, filepath=html_file, timestamp="01.05.2026, 12:00 Uhr"
            )
            self.assertEqual(extract_dataset_hash_from_html(html_file), expected_hash)
            self.assertIsNone(extract_dataset_hash_from_html(Path(tmpdir) / "missing.html"))

            orig_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                # 1. --local --skip-unchanged mit unveränderten Daten darf index.html nicht überschreiben
                before_content = html_file.read_text(encoding="utf-8")
                with patch("sys.argv", ["scraper.py", "--local", "--skip-unchanged"]), \
                     patch.object(GVNRWScraper, "fetch_complete_muelheim_dataset", return_value=sample_dataset):
                    main()
                self.assertEqual(html_file.read_text(encoding="utf-8"), before_content)

                # 2. --local --force schreibt index.html, ergebnisse.html und mobile_view.html neu
                with patch("sys.argv", ["scraper.py", "--local", "--force"]), \
                     patch.object(GVNRWScraper, "fetch_complete_muelheim_dataset", return_value=sample_dataset):
                    main()
                self.assertTrue((Path(tmpdir) / "index.html").exists())
                self.assertTrue((Path(tmpdir) / "ergebnisse.html").exists())
                self.assertTrue((Path(tmpdir) / "mobile_view.html").exists())
                self.assertEqual(
                    (Path(tmpdir) / "index.html").read_bytes(),
                    (Path(tmpdir) / "ergebnisse.html").read_bytes(),
                )

                # 3. --scrape-years 2027 ohne data_muelheim.json muss 2026 aus index.html erhalten
                data_json = Path(tmpdir) / "data_muelheim.json"
                if data_json.exists():
                    data_json.unlink()
                scraped_2027 = {
                    "2027": {
                        "1": {
                            "group_name": "Liga 2.A",
                            "teams": [{"rank": "1", "club": "Mülheim an der Ruhr 1", "points": "5", "avg_cr": "55.0"}],
                            "matchdays_details": {
                                "1. Spieltag": {
                                    "day_name": "1. Spieltag",
                                    "date": "2027-04-24",
                                    "venue": "im Royal St. Barbara's",
                                    "team_results": [],
                                    "players": [],
                                }
                            },
                        }
                    }
                }
                with patch("sys.argv", ["scraper.py", "--local", "--skip-unchanged", "--scrape-years", "2027"]), \
                     patch.object(GVNRWScraper, "fetch_complete_muelheim_dataset", return_value=scraped_2027):
                    main()
                merged = extract_dataset_from_html(Path(tmpdir) / "index.html")
                self.assertIsNotNone(merged)
                self.assertIn("2026", merged)
                self.assertIn("2027", merged)
            finally:
                os.chdir(orig_cwd)

    @patch("scraper.requests.put")
    @patch("scraper.requests.get")
    def test_deploy_to_github_success(self, mock_get, mock_put):
        # Mock GET: all files are new (404)
        mock_get_res = MagicMock()
        mock_get_res.status_code = 404
        mock_get.return_value = mock_get_res

        # Mock PUT: successful creation (201)
        mock_put_res = MagicMock()
        mock_put_res.status_code = 201
        mock_put_res.json.return_value = {
            "commit": {"sha": "abc1234567890"},
            "content": {"sha": "blobsha12345"},
        }
        mock_put.return_value = mock_put_res

        with tempfile.TemporaryDirectory() as tmpdir:
            test_html = Path(tmpdir) / "ergebnisse.html"
            test_html.write_text("<html><body>Test GitHub Pages</body></html>", encoding="utf-8")

            res = deploy_to_github(
                html_path=test_html,
                token="test_gh_token",
                user="testuser",
                repo="testrepo",
                branch="main",
            )
            self.assertIsNotNone(res)
            self.assertEqual(res.get("url"), "https://testuser.github.io/testrepo/")

            # 6 files: index.html, app.js, manifest.json, sw.js, icon-192.png, icon-512.png
            self.assertEqual(mock_get.call_count, 6)
            self.assertEqual(mock_put.call_count, 6)

            # Check that PUT calls targeted main branch and contained base64
            for call in mock_put.call_args_list:
                args, kwargs = call
                self.assertIn("https://api.github.com/repos/testuser/testrepo/contents/", args[0])
                payload = kwargs["json"]
                self.assertEqual(payload["branch"], "main")
                self.assertIn("content", payload)
                self.assertIn("message", payload)

    @patch("scraper.requests.put")
    @patch("scraper.requests.get")
    def test_deploy_to_github_skips_unchanged_files(self, mock_get, mock_put):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_html = Path(tmpdir) / "ergebnisse.html"
            test_html.write_text("<html>Identical Content</html>", encoding="utf-8")

            # Calculate git blob sha of test_html
            content_bytes = test_html.read_bytes()
            import hashlib
            exact_sha = hashlib.sha1(f"blob {len(content_bytes)}\0".encode("ascii") + content_bytes).hexdigest()

            # Mock GET: returns exact sha for index.html, 404 for others
            def custom_get(url, headers=None, timeout=None, **kwargs):
                res = MagicMock()
                res.headers = {}
                res.iter_content.return_value = []
                if "contents/index.html" in url:
                    res.status_code = 200
                    res.json.return_value = {"sha": exact_sha}
                else:
                    res.status_code = 404
                return res

            mock_get.side_effect = custom_get

            mock_put_res = MagicMock()
            mock_put_res.status_code = 201
            mock_put_res.json.return_value = {"commit": {"sha": "def456"}, "content": {"sha": "s"}}
            mock_put.return_value = mock_put_res

            res = deploy_to_github(
                html_path=test_html,
                token="test_gh_token",
                user="testuser",
                repo="testrepo",
            )
            self.assertIsNotNone(res)
            # index.html was skipped because sha matched!
            self.assertEqual(mock_put.call_count, 5)
            # Verify index.html was not PUT
            put_urls = [call[0][0] for call in mock_put.call_args_list]
            self.assertFalse(any("contents/index.html" in u for u in put_urls))

    def test_deploy_to_github_missing_token(self):
        res = deploy_to_github(token="", user="", repo="")
        self.assertIsNone(res)

    def test_load_env(self):
        import os
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / "secrets.env"
            env_file.write_text(
                "# Kommentar\n\nTEST_ENV_VAR='sample_token_abc'\nTEST_ENV_QUOTED=\"xyz123\"\n",
                encoding="utf-8",
            )
            with patch("scraper.os.path.abspath", return_value=str(Path(tmpdir) / "dummy.py")), \
                 patch("scraper.os.path.dirname", return_value=tmpdir):
                load_env()
                self.assertEqual(os.environ.get("TEST_ENV_VAR"), "sample_token_abc")
                self.assertEqual(os.environ.get("TEST_ENV_QUOTED"), "xyz123")

    def test_sanitize_field(self):
        # Strips <, >, {, } without HTML double-escaping & (frontend uses textContent)
        raw = "<script>alert('xss')</script> Golf&more {test}"
        sanitized = sanitize_field(raw)
        self.assertNotIn("<", sanitized)
        self.assertNotIn(">", sanitized)
        self.assertNotIn("{", sanitized)
        self.assertNotIn("}", sanitized)
        self.assertIn("Golf&more", sanitized)
        self.assertNotIn("&amp;", sanitized)

        # Truncates to max length
        long_str = "A" * 120
        self.assertEqual(len(sanitize_field(long_str, max_length=80)), 80)

    def test_wired_sanitizers_in_parsers(self):
        # Verify _map_row_to_standing sanitizes club/rank/points
        standing = self.scraper._map_row_to_standing(
            ["1", "<img src=x>Golf&more {1}", "14"],
            ["Platz", "Club", "Gesamt-Punkte"],
        )
        self.assertNotIn("<", standing.club)
        self.assertNotIn(">", standing.club)
        self.assertNotIn("{", standing.club)
        self.assertNotIn("}", standing.club)
        self.assertIn("Golf&more", standing.club)

        # Verify _process_player_scores sanitizes player names and numeric pars/scores
        players = self.scraper._process_player_scores([
            {
                "name": "<b>Max</b>",
                "familyname": "{Mustermann}",
                "hcp": "5.4",
                "playinhcp": "6",
                "erg_brutto": "78",
                "plusCR": "6.1",
                "pars": ["4", "bad", "5"],
                "scores": ["4", "5", "invalid"],
            }
        ])
        self.assertEqual(len(players), 1)
        self.assertEqual(players[0].name, "bMax/b")
        self.assertEqual(players[0].familyname, "Mustermann")
        self.assertEqual(players[0].pars, [4, 5])
        self.assertEqual(players[0].scores, [4, 5])

    def test_sanitize_text(self):
        # Strips <, >, {, } and escapes quotes/ampersand
        raw = "<script>alert('xss')</script> & {test}"
        sanitized = sanitize_text(raw)
        self.assertNotIn("<", sanitized)
        self.assertNotIn(">", sanitized)
        self.assertNotIn("{", sanitized)
        self.assertNotIn("}", sanitized)
        self.assertIn("&amp;", sanitized)

        # Truncates to max length
        long_str = "A" * 120
        self.assertEqual(len(sanitize_text(long_str, max_length=80)), 80)

    def test_sanitize_numeric(self):
        # Integers
        self.assertEqual(sanitize_numeric("42"), 42)
        self.assertEqual(sanitize_numeric(" 10 "), 10)
        self.assertEqual(sanitize_numeric("invalid", default=0), 0)

        # Floats & German comma
        self.assertEqual(sanitize_numeric("127,5", is_float=True), 127.5)
        self.assertEqual(sanitize_numeric("54.7", is_float=True), 54.7)
        self.assertEqual(sanitize_numeric("bad_float", is_float=True, default=0.0), 0.0)

    def test_sanitize_url(self):
        self.assertEqual(sanitize_url("https://gvnrw.liga.golf/123"), "https://gvnrw.liga.golf/123")
        self.assertEqual(sanitize_url("http://insecure.site"), "")
        self.assertEqual(sanitize_url("javascript:alert(1)"), "")
        self.assertEqual(sanitize_url("data:text/html,..."), "")

    def test_validate_dataset_plausibility(self):
        # Valid dataset
        valid_data = {
            "2026": {
                "1": {
                    "teams": [{"club": "GC Mülheim an der Ruhr 1", "rank": "1"}],
                    "matchdays_details": {"1. Spieltag": {"day_name": "1. Spieltag"}},
                }
            }
        }
        ok, msg = validate_dataset_plausibility(valid_data)
        self.assertTrue(ok)
        self.assertEqual(msg, "")

        # Missing Mülheim
        no_muelheim = {
            "2026": {
                "1": {
                    "teams": [{"club": "GC Hösel 1", "rank": "1"}],
                    "matchdays_details": {"1. Spieltag": {"day_name": "1. Spieltag"}},
                }
            }
        }
        ok, msg = validate_dataset_plausibility(no_muelheim)
        self.assertFalse(ok)
        self.assertIn("Mülheim", msg)

        # Zero matchdays
        zero_days = {
            "2026": {
                "1": {
                    "teams": [{"club": "GC Mülheim an der Ruhr 1", "rank": "1"}],
                    "matchdays_details": {},
                }
            }
        }
        ok, msg = validate_dataset_plausibility(zero_days)
        self.assertFalse(ok)
        self.assertIn("Spieltage", msg)

        # Empty data
        ok, msg = validate_dataset_plausibility({})
        self.assertFalse(ok)

    @patch("scraper.requests.get")
    def test_safe_request_get_size_limit(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Length": str(10 * 1024 * 1024)}  # 10 MB
        mock_get.return_value = mock_resp

        with self.assertRaises(ValueError) as ctx:
            safe_request_get("https://example.com/huge", max_size=5 * 1024 * 1024)
        self.assertIn("Download-Limit", str(ctx.exception))

    @patch("scraper.time.sleep")
    @patch("scraper.requests.get")
    def test_safe_request_get_success_first_attempt(self, mock_get, mock_sleep):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Length": "2"}
        mock_resp.iter_content.return_value = [b"OK"]
        mock_get.return_value = mock_resp

        resp = safe_request_get("https://example.com/ok")
        self.assertIs(resp, mock_resp)
        self.assertEqual(resp._content, b"OK")
        self.assertEqual(mock_get.call_count, 1)
        mock_get.assert_called_once_with(
            "https://example.com/ok", headers=None, timeout=15, stream=True
        )
        mock_sleep.assert_not_called()

    @patch("scraper.time.sleep")
    @patch("scraper.requests.post")
    def test_safe_request_post_success_first_attempt(self, mock_post, mock_sleep):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {}
        mock_resp.iter_content.return_value = [b'{"data": {}}']
        mock_post.return_value = mock_resp

        payload = {"query": "{ ping }"}
        resp = safe_request_post("https://example.com/graphql", json_data=payload, timeout=10)
        self.assertIs(resp, mock_resp)
        self.assertEqual(resp._content, b'{"data": {}}')
        mock_post.assert_called_once_with(
            "https://example.com/graphql",
            headers=None,
            json=payload,
            timeout=10,
            stream=True,
        )
        mock_sleep.assert_not_called()

    @patch("scraper.time.sleep")
    @patch("scraper.requests.get")
    def test_safe_request_get_retry_on_timeout_then_success(self, mock_get, mock_sleep):
        import requests as req

        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.headers = {}
        ok_resp.iter_content.return_value = [b"recovered"]
        mock_get.side_effect = [req.Timeout("read timed out"), ok_resp]

        resp = safe_request_get("https://example.com/flaky", max_retries=3, backoff_seconds=0.1)
        self.assertIs(resp, ok_resp)
        self.assertEqual(mock_get.call_count, 2)
        mock_sleep.assert_called_once_with(0.1)

    @patch("scraper.time.sleep")
    @patch("scraper.requests.post")
    def test_safe_request_post_retry_on_http_503_and_429_then_success(self, mock_post, mock_sleep):
        resp_503 = MagicMock()
        resp_503.status_code = 503
        resp_429 = MagicMock()
        resp_429.status_code = 429
        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.headers = {}
        resp_200.iter_content.return_value = [b'{"ok": true}']
        mock_post.side_effect = [resp_503, resp_429, resp_200]

        resp = safe_request_post(
            "https://example.com/graphql",
            json_data={"query": "{ test }"},
            max_retries=3,
            backoff_seconds=0.2,
        )
        self.assertIs(resp, resp_200)
        self.assertEqual(mock_post.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    @patch("scraper.time.sleep")
    @patch("scraper.requests.get")
    def test_safe_request_get_exhausted_retries_raises_timeout(self, mock_get, mock_sleep):
        import requests as req

        mock_get.side_effect = req.Timeout("persistent timeout")

        with self.assertRaises(req.Timeout):
            safe_request_get("https://example.com/down", max_retries=3, backoff_seconds=0.1)

        self.assertEqual(mock_get.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    @patch("scraper.time.sleep")
    @patch("scraper.requests.post")
    def test_safe_request_post_exhausted_retries_raises_http_error(self, mock_post, mock_sleep):
        import requests as req

        resp_503 = MagicMock()
        resp_503.status_code = 503
        resp_503.raise_for_status.side_effect = req.HTTPError("503 Service Unavailable")
        mock_post.return_value = resp_503

        with self.assertRaises(req.HTTPError):
            safe_request_post("https://example.com/down", json_data={}, max_retries=3, backoff_seconds=0.1)

        self.assertEqual(mock_post.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    @patch("scraper.time.sleep")
    @patch("scraper.requests.get")
    def test_safe_request_get_no_retry_on_client_404(self, mock_get, mock_sleep):
        import requests as req

        resp_404 = MagicMock()
        resp_404.status_code = 404
        resp_404.raise_for_status.side_effect = req.HTTPError("404 Not Found")
        mock_get.return_value = resp_404

        with self.assertRaises(req.HTTPError):
            safe_request_get("https://example.com/missing", max_retries=3, backoff_seconds=0.1)

        self.assertEqual(mock_get.call_count, 1)
        mock_sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
