"""
Golfverband NRW (GV NRW) - AK 50 Herren Scraper & Interactive Mobile Viewer
---------------------------------------------------------------------------
Scraper und mobil-optimierte Web-App für die AK 50 Herren des GV NRW.

Funktionen:
- Download & HTML-Tabellen-Parsing mit BeautifulSoup
- Offizielle GV NRW Liga-Portal-Anbindung (gvnrw.liga.golf)
- Wechsel zwischen Saisons (2024, 2025, 2026, 2027)
- Wechsel zwischen GC Mülheim 1 und GC Mülheim 2
- Klickbare Spieltage mit:
    * Gesamtergebnisse & Punkteverteilung aller Mannschaften
    * Einzelspieler-Ergebnisse (Brutto, über CR, HCP, Streichergebnis, Loch-für-Loch)
    * Spielort, Platzdaten, Par und Course Rating
- Modernes Tailwind CSS Design mit sauberem Tabellenlayout (alternierende Zeilen)
- Zeitstempel 'Letztes Update: [Datum, Uhrzeit]'
- Speichert 'ergebnisse.html'
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime
import hashlib
import html
import json
import logging
import math
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
import struct
import sys
import time
from typing import Any
import zlib

from bs4 import BeautifulSoup
import requests


def load_env() -> None:
    """
    Lädt Umgebungsvariablen aus einer lokalen secrets.env-Datei im selben Verzeichnis
    wie dieses Skript, ohne externe Bibliotheken (Termux-kompatibel).
    """
    base_dir = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.path.abspath(".")
    env_path = os.path.join(base_dir, "secrets.env")
    if not os.path.exists(env_path):
        return

    try:
        with open(env_path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, val = line.split("=", 1)
                    os.environ.setdefault(
                        key.strip(), val.strip().strip('"').strip("'")
                    )
    except Exception as e:
        logging.getLogger(__name__).warning(f"Konnte .env nicht laden: {e}")


# Umgebungsvariablen beim Start laden
load_env()

# GitHub Pages Deployment Konfiguration
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_USER = os.environ.get("GITHUB_USER", "dirkono")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "ak50-muelheim")

# Konfiguration
GVNRW_LIGA_PORTAL = "https://gvnrw.liga.golf"
GVNRW_BACKEND_URL = "https://gvnrw-backend.liga.golf"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT = 15

# Vordefiniertes Mapping für schnelle Abfragen von GC Mülheim 1 und 2
KNOWN_MUELHEIM_GROUPS = {
    "2024": {
        "1": {"league_id": "3325", "group_name": "Liga 3.C", "team_id": 14699},
        "2": {"league_id": "3359", "group_name": "Liga 6.I", "team_id": 14915},
    },
    "2025": {
        "1": {"league_id": "3582", "group_name": "Liga 2.A", "team_id": 16505},
        "2": {"league_id": "3619", "group_name": "Liga 6.H", "team_id": 16699},
    },
    "2026": {
        "1": {"league_id": "3845", "group_name": "Liga 2.A", "team_id": 17503},
        "2": {"league_id": "3882", "group_name": "Liga 6.H", "team_id": 17713},
    },
    "2027": {
        "1": {"league_id": "4110", "group_name": "Liga 2.A", "team_id": 18622},
        "2": {"league_id": "4150", "group_name": "Liga 6.K", "team_id": 18832},
    },
}

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


# =============================================================================
# Sicherheits- & Validierungsfunktionen (Prioritäten 2, 3 & 4)
# =============================================================================

MAX_STRING_LENGTH = 80
MAX_RESPONSE_SIZE = 5 * 1024 * 1024  # 5 MB Download-Limit
REQUEST_TIMEOUT = 15
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_SECONDS = 0.5
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def sanitize_field(val: Any, max_length: int = MAX_STRING_LENGTH) -> str:
    """
    Bereinigt Rohfelder für die JSON-Speicherung (Priorität 3):
    Entfernt potenziell gefährliche Steuer-/Markup-Zeichen (<, >, {, })
    und begrenzt Strings auf max_length Zeichen (ohne HTML-Doppel-Escaping,
    da das Frontend ausschließlich textContent verwendet).
    """
    if val is None:
        return ""
    s = str(val).strip()
    for char in ("<", ">", "{", "}"):
        s = s.replace(char, "")
    return s[:max_length]


def sanitize_text(val: Any, max_length: int = MAX_STRING_LENGTH) -> str:
    """
    Strikte Validierung und Bereinigung von Texten (Priorität 3):
    - Entfernt/verwirft gefährliche Zeichen (<, >, {, })
    - Begrenzt auf max_length Zeichen (Standard: 80 Zeichen)
    - Wendet html.escape(..., quote=True) an (Priorität 2)
    """
    if val is None:
        return ""
    return html.escape(sanitize_field(val, max_length=max_length), quote=True)


def sanitize_numeric(val: Any, is_float: bool = False, default: Any = "") -> int | float | str:
    """
    Strikte Validierung von Zahlenwerten (Priorität 3):
    Wandelt Werte strikt in int oder float um. Ungültige Eingaben werden abgefangen.
    """
    if val is None or val == "":
        return default
    try:
        clean_str = str(val).strip().replace(",", ".")
        if is_float:
            return float(clean_str)
        return int(float(clean_str))
    except (ValueError, TypeError):
        return default


def sanitize_url(url: Any) -> str:
    """
    Allowlisting für URLs (Priorität 3):
    Erlaubt ausschließlich Links, die strikt mit https:// beginnen.
    """
    if not url:
        return ""
    s = str(url).strip()
    if s.startswith("https://"):
        return s
    return ""


def _is_retryable_status(status_code: Any) -> bool:
    """Prüft, ob ein HTTP-Statuscode vorübergehend ist (429 oder 5xx)."""
    return isinstance(status_code, int) and (
        status_code in RETRYABLE_STATUS_CODES or 500 <= status_code < 600
    )


def _read_bounded_response(resp: requests.Response, max_size: int) -> requests.Response:
    """Prüft Content-Length und liest den Response-Body mit striktem Größenlimit."""
    cl = resp.headers.get("Content-Length")
    if cl is not None:
        try:
            if int(cl) > max_size:
                raise ValueError(
                    f"Download-Limit überschritten: Content-Length {cl} > {max_size} Bytes"
                )
        except ValueError as e:
            if "Download-Limit" in str(e):
                raise
        except TypeError:
            pass

    content = bytearray()
    for chunk in resp.iter_content(chunk_size=65536):
        content.extend(chunk)
        if len(content) > max_size:
            raise ValueError(
                f"Download-Limit überschritten: Antwortgröße > {max_size} Bytes"
            )

    resp._content = bytes(content)
    return resp


def _safe_request(
    method: str,
    url: str,
    *,
    json_data: dict | None = None,
    headers: dict | None = None,
    timeout: int | float = REQUEST_TIMEOUT,
    max_size: int = MAX_RESPONSE_SIZE,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    session: requests.Session | None = None,
    raise_for_status: bool = True,
) -> requests.Response:
    """
    Zentrale interne HTTP-Hilfsfunktion mit Timeout, Download-Limit (5 MB)
    und automatischer Retry-Logik mit Backoff bei vorübergehenden Fehlern
    (Timeout, ConnectionError, HTTP 429 und 5xx).
    """
    method_upper = method.upper()
    attempts = max(1, int(max_retries))
    client = session if session is not None else requests
    http_call = client.get if method_upper == "GET" else client.post

    req_kwargs: dict[str, Any] = {
        "headers": headers,
        "timeout": timeout,
        "stream": True,
    }
    if method_upper == "POST":
        req_kwargs["json"] = json_data

    for attempt in range(1, attempts + 1):
        try:
            resp = http_call(url, **req_kwargs)
            status_code = getattr(resp, "status_code", None)

            if _is_retryable_status(status_code):
                if attempt < attempts:
                    wait = backoff_seconds * attempt
                    logger.warning(
                        f"Vorübergehender HTTP-Status {status_code} bei {method_upper} {url} "
                        f"(Versuch {attempt}/{attempts}) – neuer Versuch in {wait:.1f}s..."
                    )
                    try:
                        resp.close()
                    except Exception:
                        pass
                    time.sleep(wait)
                    continue

                logger.error(
                    f"HTTP-Fehler {status_code} bei {method_upper} {url} "
                    f"nach {attempts} Versuchen fehlgeschlagen."
                )
                if raise_for_status:
                    resp.raise_for_status()
                    raise requests.HTTPError(
                        f"HTTP {status_code} bei {method_upper} {url}", response=resp
                    )
                return _read_bounded_response(resp, max_size)

            if raise_for_status:
                resp.raise_for_status()

            return _read_bounded_response(resp, max_size)

        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt < attempts:
                wait = backoff_seconds * attempt
                logger.warning(
                    f"Netzwerkfehler bei {method_upper} {url} "
                    f"(Versuch {attempt}/{attempts}): {exc} – neuer Versuch in {wait:.1f}s..."
                )
                time.sleep(wait)
                continue
            logger.error(
                f"HTTP-Anfrage {method_upper} {url} nach {attempts} Versuchen "
                f"endgültig fehlgeschlagen: {exc}"
            )
            raise
        except requests.HTTPError as exc:
            logger.error(f"HTTP-Fehler bei {method_upper} {url}: {exc}")
            raise

    raise requests.RequestException(
        f"HTTP-Anfrage {method_upper} {url} nach {attempts} Versuchen fehlgeschlagen."
    )


def safe_request_get(
    url: str,
    headers: dict | None = None,
    timeout: int | float = REQUEST_TIMEOUT,
    max_size: int = MAX_RESPONSE_SIZE,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    session: requests.Session | None = None,
    raise_for_status: bool = True,
) -> requests.Response:
    """
    Zentraler GET-Helper mit Timeout, 5-MB-Download-Limit und Retry-Logik.
    """
    return _safe_request(
        "GET",
        url,
        headers=headers,
        timeout=timeout,
        max_size=max_size,
        max_retries=max_retries,
        backoff_seconds=backoff_seconds,
        session=session,
        raise_for_status=raise_for_status,
    )


def safe_request_post(
    url: str,
    json_data: dict | None = None,
    headers: dict | None = None,
    timeout: int | float = REQUEST_TIMEOUT,
    max_size: int = MAX_RESPONSE_SIZE,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    session: requests.Session | None = None,
    raise_for_status: bool = True,
) -> requests.Response:
    """
    Zentraler POST-Helper mit Timeout, 5-MB-Download-Limit und Retry-Logik.
    """
    return _safe_request(
        "POST",
        url,
        json_data=json_data,
        headers=headers,
        timeout=timeout,
        max_size=max_size,
        max_retries=max_retries,
        backoff_seconds=backoff_seconds,
        session=session,
        raise_for_status=raise_for_status,
    )


def validate_dataset_plausibility(dataset: dict[str, Any]) -> tuple[bool, str]:
    """
    Not-Aus Plausibilitätsprüfung (Priorität 4):
    Prüft, ob mindestens 'Mülheim' im Team-Datensatz und >= 1 Spieltag vorhanden sind.
    """
    if not dataset or not isinstance(dataset, dict):
        return False, "Not-Aus: Datensatz ist leer oder ungültig."

    muelheim_found = False
    total_matchdays = 0

    for year, teams_by_key in dataset.items():
        if not isinstance(teams_by_key, dict):
            continue
        for team_key, table_data in teams_by_key.items():
            if not isinstance(table_data, dict):
                continue
            for t in table_data.get("teams", []):
                club = t.get("club", "")
                if "mülheim" in club.lower():
                    muelheim_found = True

            md_details = table_data.get("matchdays_details", {})
            if isinstance(md_details, dict):
                total_matchdays += len(md_details)

    if not muelheim_found:
        return False, "Not-Aus: Kein Team mit 'Mülheim' im Datensatz gefunden (mögliche fehlerhafte oder manipulierte Seite)."

    if total_matchdays < 1:
        return False, "Not-Aus: Keine Spieltage im Datensatz gefunden (mindestens 1 Spieltag erforderlich)."

    return True, ""


# =============================================================================
# Datenmodelle
# =============================================================================

@dataclass
class PlayerScore:
    """Repräsentiert die Leistung eines einzelnen Spielers an einem Spieltag."""
    name: str
    familyname: str
    hcp: str = ""
    playinhcp: str = ""
    erg_brutto: str = ""
    plus_cr: str = ""
    is_streichergebnis: bool = False
    pars: list[int] = field(default_factory=list)
    scores: list[int] = field(default_factory=list)


@dataclass
class MatchdayTeamResult:
    """Ergebnis einer Mannschaft an einem Spieltag (Schlagzahl & Punkte)."""
    team_name: str
    score: str
    points: str
    is_home: bool = False
    rank: int = 0
    team_id: str = ""
    players: list[PlayerScore] = field(default_factory=list)


@dataclass
class MatchdayDetail:
    """Detaillierte Informationen zu einem Spieltag."""
    day_name: str
    date: str = ""
    venue: str = ""
    tee_info: str = ""
    team_results: list[MatchdayTeamResult] = field(default_factory=list)
    players: list[PlayerScore] = field(default_factory=list)
    players_by_team: dict[str, list[PlayerScore]] = field(default_factory=dict)
    is_canceled: bool = False
    is_rescheduled: bool = False
    status_note: str = ""
    linked_rescheduled_day: str = ""
    linked_canceled_day: str = ""


@dataclass
class TeamStanding:
    """Platzierung einer Mannschaft in der Ligatabelle."""
    rank: str
    club: str
    points: str
    team_id: str = ""
    matchdays: dict[str, str] = field(default_factory=dict)
    cr_score: str = ""
    avg_cr: str = ""
    raw_data: list[str] = field(default_factory=list)


@dataclass
class LeagueGroupTable:
    """Komplette Ligatabelle inklusive Spieltagsdetails."""
    league_name: str
    group_name: str
    year: str
    headers: list[str]
    teams: list[TeamStanding] = field(default_factory=list)
    matchday_dates: dict[str, str] = field(default_factory=dict)
    matchday_venues: dict[str, str] = field(default_factory=dict)
    matchdays_details: dict[str, MatchdayDetail] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# =============================================================================
# Club- & Platznamen-Mapping für offizielle Austragungsorte
# =============================================================================

KNOWN_CLUB_FULL_NAMES = {
    "Royal St. Barbara´s 1": "im Royal St. Barbara's Dortmund Golf Club e.V.",
    "Royal St. Barbara´s": "im Royal St. Barbara's Dortmund Golf Club e.V.",
    "Lippstadt 1": "im Golfclub Lippstadt e.V.",
    "Lippstadt": "im Golfclub Lippstadt e.V.",
    "Münster-Wilkinghege 1": "im Golfclub Münster-Wilkinghege e.V.",
    "Münster-Wilkinghege": "im Golfclub Münster-Wilkinghege e.V.",
    "Mülheim an der Ruhr 1": "im Golfclub Mülheim an der Ruhr e.V.",
    "Mülheim an der Ruhr 2": "im Golfclub Mülheim an der Ruhr e.V.",
    "Mülheim an der Ruhr": "im Golfclub Mülheim an der Ruhr e.V.",
    "Hösel 1": "im Golfclub Hösel e.V.",
    "Hösel 2": "im Golfclub Hösel e.V.",
    "Hösel": "im Golfclub Hösel e.V.",
    "Gelsenkirchen Haus Leythe": "im Gelsenkirchener Golfclub Haus Leythe e.V.",
    "SRS Enterprise 2 (vormals MH-Raffelberg)": "im Golfclub Mülheim-Raffelberg e.V. (SRS Enterprise)",
    "SRS Enterprise 2": "im Golfclub Mülheim-Raffelberg e.V. (SRS Enterprise)",
    "Essen-Heidhausen 2": "im Golfclub Essen-Heidhausen e.V.",
    "Essen-Heidhausen 3": "im Golfclub Essen-Heidhausen e.V.",
    "Essen-Heidhausen": "im Golfclub Essen-Heidhausen e.V.",
    "Duvenhof 2": "im Golf Sport Duvenhof e.V.",
    "Duvenhof": "im Golf Sport Duvenhof e.V.",
    "Niederrh. GC Duisburg": "im Niederrheinischen Golfclub Duisburg e.V.",
    "Golf&more Huckingen": "im Golf & more Duisburg-Huckingen",
    "Velbert Gut Kuhlendahl 3": "im Golfclub Velbert Gut Kuhlendahl e.V.",
    "Bergisch Land 2": "im Golf-Club Bergisch Land Wuppertal e.V.",
    "Westf. GC Gütersloh 1": "im Westfälischer Golf-Club Gütersloh e.V.",
    "Hubbelrath 1": "im Golf Club Hubbelrath e.V.",
    "Bochumer GC 1": "im Bochumer Golfclub e.V.",
    "Kölner GC 1": "im Kölner Golfclub",
    "Krefelder GC 1": "im Krefelder Golf Club e.V.",
    "GSV Düsseldorf 1": "im GSV Golf-Sport-Verein Düsseldorf e.V.",
}


def format_venue_name(raw_host: str) -> str:
    """Formatiert einen Roh-Vereinsnamen in einen sauberen Austragungsort-Text."""
    if not raw_host:
        return ""
    clean = raw_host.strip()
    if clean in KNOWN_CLUB_FULL_NAMES:
        return KNOWN_CLUB_FULL_NAMES[clean]
    if clean.startswith("im "):
        return clean
    # Ohne Ziffer am Ende versuchen
    import re
    no_num = re.sub(r"\s+\d+$", "", clean)
    if no_num in KNOWN_CLUB_FULL_NAMES:
        return KNOWN_CLUB_FULL_NAMES[no_num]
    return f"im {clean}"


# =============================================================================
# Scraper-Klasse
# =============================================================================

class GVNRWScraper:
    """Scraper für GV NRW Golfliga-Ergebnisse mit requests und BeautifulSoup."""

    def __init__(self, user_agent: str = DEFAULT_USER_AGENT):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "text/html,application/json,*/*",
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        })

    # -------------------------------------------------------------------------
    # 1. Download & HTML-Tabellen-Parsing mit BeautifulSoup
    # -------------------------------------------------------------------------

    def fetch_html(self, url: str) -> str:
        """Lädt den HTML-Inhalt einer URL herunter."""
        logger.info(f"Lade HTML von: {url}")
        try:
            response = safe_request_get(
                url, timeout=REQUEST_TIMEOUT, session=self.session
            )
            response.encoding = response.apparent_encoding or "utf-8"
            return response.text
        except requests.RequestException as e:
            logger.error(f"Fehler beim Laden von {url}: {e}")
            raise

    def parse_html_table(
        self,
        html_content: str,
        table_selector: str = "table",
        group_name: str = "AK 50 Herren",
        year: str = "2026",
    ) -> LeagueGroupTable:
        """Parst eine HTML-Tabelle mit BeautifulSoup."""
        soup = BeautifulSoup(html_content, "html.parser")
        table = soup.select_one(table_selector)

        if not table:
            logger.warning(f"Keine Tabelle mit Selektor '{table_selector}' gefunden.")
            return LeagueGroupTable(
                league_name="NRW-MM Herren AK 50",
                group_name=group_name,
                year=year,
                headers=[],
                teams=[],
            )

        headers: list[str] = []
        header_row = table.find("tr")
        if header_row:
            header_cells = header_row.find_all(["th", "td"])
            headers = [
                self._clean_cell_text(c.get_text())
                for c in header_cells
                if self._clean_cell_text(c.get_text())
            ]

        teams: list[TeamStanding] = []
        rows = table.find_all("tr")[1:]

        for row in rows:
            cells = row.find_all(["td", "th"])
            if not cells:
                continue
            row_values = [self._clean_cell_text(c.get_text()) for c in cells]
            if not any(row_values):
                continue
            standing = self._map_row_to_standing(row_values, headers)
            teams.append(standing)

        return LeagueGroupTable(
            league_name="NRW-MM Herren AK 50",
            group_name=group_name,
            year=year,
            headers=headers,
            teams=teams,
        )

    def _clean_cell_text(self, text: str) -> str:
        return " ".join(text.replace("\xa0", " ").split()).strip()

    def _map_row_to_standing(
        self, values: list[str], headers: list[str], team_id: str = ""
    ) -> TeamStanding:
        rank = values[0] if len(values) > 0 else ""
        club = values[1] if len(values) > 1 else ""

        matchdays: dict[str, str] = {}
        points = ""
        cr_score = ""
        avg_cr = ""

        idx = 2
        while idx < len(values):
            col_name = headers[idx] if idx < len(headers) else f"Spalte_{idx}"
            col_lower = col_name.lower()
            val = values[idx]

            if "spieltag" in col_lower:
                next_val = values[idx + 1] if idx + 1 < len(values) else ""
                next_header = headers[idx + 1].lower() if idx + 1 < len(headers) else ""
                if "punkt" in next_header and next_val:
                    if val and next_val:
                        matchdays[col_name] = f"{val} ({next_val} Pkt)"
                    elif next_val:
                        matchdays[col_name] = f"{next_val} Pkt"
                    else:
                        matchdays[col_name] = val
                    idx += 2
                    continue
                else:
                    matchdays[col_name] = val
            elif "gesamt" in col_lower and "punkte" in col_lower:
                points = val
            elif "punkte" in col_lower and not points:
                points = val
            elif "über cr" in col_lower or "schläge" in col_lower:
                if not cr_score:
                    cr_score = val
                else:
                    avg_cr = val
            elif "ø" in col_lower:
                avg_cr = val

            idx += 1

        if not points and len(values) >= 3:
            points = values[-3] if len(values) >= 3 else values[-1]

        return TeamStanding(
            rank=sanitize_field(rank, max_length=16),
            club=sanitize_field(club),
            points=sanitize_field(points, max_length=16),
            team_id=sanitize_field(team_id, max_length=24),
            matchdays={
                sanitize_field(k, max_length=32): sanitize_field(v, max_length=40)
                for k, v in matchdays.items()
            },
            cr_score=sanitize_field(cr_score, max_length=16),
            avg_cr=sanitize_field(avg_cr, max_length=16),
            raw_data=[sanitize_field(v, max_length=80) for v in values],
        )

    # -------------------------------------------------------------------------
    # 2. GV NRW GraphQL API Abfragen
    # -------------------------------------------------------------------------

    def fetch_live_group_table(
        self,
        sub_league_id: str,
        sub_league_name: str,
        year: str = "2026",
    ) -> LeagueGroupTable:
        """Ruft die Live-Tabelle einer Gruppe über das Backend ab."""
        query = """
        query findLeagueResult($leagueId: String!, $subLeagues: [SubLeagueInput]!, $useVisibilty: Boolean) {
          findLeagueResult(input: {
            leagueId: $leagueId, subLeagues: $subLeagues, useVisibilty: $useVisibilty
          }) {
            result {
              name
              spieltage {
                name
                date
                isverified
              }
              teams {
                teamId
                goes_up_down
                data {
                  value
                  homeTeam
                  ltId
                }
              }
            }
          }
        }
        """
        payload = {
            "query": query,
            "variables": {
                "leagueId": str(sub_league_id),
                "subLeagues": [{"leagueId": str(sub_league_id), "name": sub_league_name}],
                "useVisibilty": False,
            },
        }

        res = safe_request_post(
            GVNRW_BACKEND_URL,
            json_data=payload,
            timeout=REQUEST_TIMEOUT,
            session=self.session,
        )
        data = res.json()
        results = data.get("data", {}).get("findLeagueResult", {}).get("result", [])

        if not results:
            return LeagueGroupTable(
                league_name="NRW-MM Herren AK 50",
                group_name=sub_league_name,
                year=year,
                headers=[],
                teams=[],
            )

        res_group = results[0]
        headers = [col.get("name", "") for col in res_group.get("spieltage", [])]
        matchday_dates = {
            col.get("name", ""): str(col.get("date", "")).split()[0]
            for col in res_group.get("spieltage", [])
            if col.get("date")
        }

        matchday_venues: dict[str, str] = {}
        for col_idx, col in enumerate(res_group.get("spieltage", [])):
            col_name = col.get("name", "")
            if "spieltag" in col_name.lower():
                for team_entry in res_group.get("teams", []):
                    t_data = team_entry.get("data", [])
                    if col_idx < len(t_data):
                        d_item = t_data[col_idx]
                        val_str = str(d_item.get("value", ""))
                        if d_item.get("homeTeam") is True or "**" in val_str or "*" in val_str:
                            club_val = t_data[1].get("value", "") if len(t_data) > 1 else ""
                            if club_val:
                                matchday_venues[col_name] = format_venue_name(club_val)
                            break

        teams: list[TeamStanding] = []
        for team_entry in res_group.get("teams", []):
            raw_values = [d.get("value", "") for d in team_entry.get("data", [])]
            t_id = team_entry.get("teamId", "")
            standing = self._map_row_to_standing(raw_values, headers, team_id=t_id)
            teams.append(standing)

        table = LeagueGroupTable(
            league_name="NRW-MM Herren AK 50",
            group_name=sub_league_name,
            year=year,
            headers=headers,
            teams=teams,
            matchday_dates=matchday_dates,
            matchday_venues=matchday_venues,
        )

        return table

    def fetch_team_player_results(self, team_id: int | str) -> list[dict[str, Any]]:
        """
        Ruft die Spieler-Einzelergebnisse und Platzdaten aller Spieltage
        für ein Team über 'findTeamResult' ab.
        """
        query = """
        query findTeamResult($teamId: Int!) {
          findTeamResult(input: { teamId: $teamId }) {
            spieltage {
              name
              date
              clubname
              tee
              players {
                name
                familyname
                hcp
                playinhcp
                erg_brutto
                plusCR
                pars
                scores
              }
            }
          }
        }
        """
        try:
            res = safe_request_post(
                GVNRW_BACKEND_URL,
                json_data={"query": query, "variables": {"teamId": int(team_id)}},
                timeout=REQUEST_TIMEOUT,
                session=self.session,
            )
            data = res.json()
            return data.get("data", {}).get("findTeamResult", {}).get("spieltage", [])
        except Exception as e:
            logger.warning(f"Konnte Spieler für teamId {team_id} nicht laden: {e}")
            return []

    def _process_player_scores(
        self, raw_players: list[dict[str, Any]]
    ) -> list[PlayerScore]:
        """
        Verarbeitet Roh-Spielerdaten eines Teams, bereinigt Zeichenketten
        und markiert das Streichergebnis.
        """
        players_list: list[PlayerScore] = []
        max_plus_cr = -999.0
        worst_player_idx = -1
        has_explicit_streich = False

        for p_idx, p in enumerate(raw_players):
            raw_plus_cr = str(p.get("plusCR") or p.get("plus_cr") or "")
            raw_brutto = str(p.get("erg_brutto") or p.get("brutto") or "")
            is_streich = "(" in raw_plus_cr or "(" in raw_brutto or bool(p.get("is_streichergebnis"))
            if is_streich:
                has_explicit_streich = True

            clean_plus_cr = raw_plus_cr.replace("(", "").replace(")", "").replace("+", "").strip()
            clean_brutto = raw_brutto.replace("(", "").replace(")", "").strip()

            try:
                p_cr_float = float(clean_plus_cr)
                if p_cr_float > max_plus_cr:
                    max_plus_cr = p_cr_float
                    worst_player_idx = p_idx
            except (ValueError, TypeError):
                pass

            raw_pars = p.get("pars") or []
            raw_scores = p.get("scores") or []
            clean_pars = [
                v for v in (sanitize_numeric(x, default=None) for x in raw_pars)
                if isinstance(v, int)
            ]
            clean_scores = [
                v for v in (sanitize_numeric(x, default=None) for x in raw_scores)
                if isinstance(v, int)
            ]

            players_list.append(
                PlayerScore(
                    name=sanitize_field(p.get("name")),
                    familyname=sanitize_field(p.get("familyname")),
                    hcp=sanitize_field(p.get("hcp"), max_length=16),
                    playinhcp=sanitize_field(p.get("playinhcp"), max_length=16),
                    erg_brutto=sanitize_field(clean_brutto, max_length=16),
                    plus_cr=sanitize_field(clean_plus_cr, max_length=16),
                    is_streichergebnis=is_streich,
                    pars=clean_pars,
                    scores=clean_scores,
                )
            )

        if not has_explicit_streich and len(players_list) >= 6 and worst_player_idx >= 0:
            players_list[worst_player_idx].is_streichergebnis = True

        return players_list

    def build_matchday_details(
        self,
        table: LeagueGroupTable,
        target_team_id: int | str | None = None,
    ) -> dict[str, MatchdayDetail]:
        """Baut für jeden Spieltag die vollständige Detailansicht aller Teams auf."""
        details: dict[str, MatchdayDetail] = {}

        # 1. Sicherstellen, dass target_team_id (Mülheim) dem richtigen Team zugeordnet ist
        muelheim_club_name = ""
        for t in table.teams:
            if "mülheim" in t.club.lower():
                muelheim_club_name = t.club
                if not t.team_id and target_team_id:
                    t.team_id = str(target_team_id)
                break
        if not muelheim_club_name and table.teams:
            muelheim_club_name = table.teams[0].club
            if not table.teams[0].team_id and target_team_id:
                table.teams[0].team_id = str(target_team_id)

        # 2. Spielerdaten für alle Mannschaften der Gruppe abrufen (mit Rate-Limiting)
        team_days_map: dict[str, dict[str, Any]] = {}
        teams_to_fetch = [t for t in table.teams if t.team_id]
        total_fetch = len(teams_to_fetch)

        for idx, t in enumerate(teams_to_fetch, 1):
            logger.info(
                f"  [{idx}/{total_fetch}] Lade Einzelspieler für {t.club} (teamId {t.team_id})..."
            )
            raw_days = self.fetch_team_player_results(t.team_id)
            team_days_map[t.club] = {
                d.get("name", "").strip(): d for d in raw_days if d.get("name")
            }
            if idx < total_fetch:
                time.sleep(0.2)

        # Fallback für Unittests: Falls target_team_id übergeben wurde und noch nicht geladen ist
        if target_team_id and muelheim_club_name not in team_days_map:
            raw_days = self.fetch_team_player_results(target_team_id)
            team_days_map[muelheim_club_name] = {
                d.get("name", "").strip(): d for d in raw_days if d.get("name")
            }

        spieltage_names = [h for h in table.headers if "spieltag" in h.lower()]

        # Prüfen, welche Spieltage in dieser Gruppe bereits Ergebnisse haben
        day_has_scores: dict[str, bool] = {}
        for day_name in spieltage_names:
            col_idx = table.headers.index(day_name)
            has_sc = any(
                bool(t.raw_data[col_idx].strip())
                for t in table.teams
                if col_idx < len(t.raw_data)
            )
            day_has_scores[day_name] = has_sc

        played_days = [d for d, has_sc in day_has_scores.items() if has_sc]
        canceled_days: list[str] = []
        rescheduled_days: list[str] = []

        for day_name in spieltage_names:
            col_idx = table.headers.index(day_name)
            points_idx = col_idx + 1 if col_idx + 1 < len(table.headers) else None

            team_res_list: list[MatchdayTeamResult] = []
            players_by_team: dict[str, list[PlayerScore]] = {}

            for t in table.teams:
                if col_idx < len(t.raw_data):
                    raw_score = t.raw_data[col_idx]
                    raw_pts = t.raw_data[points_idx] if points_idx and points_idx < len(t.raw_data) else ""
                    is_home = "**" in raw_score or "*" in raw_score
                    clean_score = raw_score.replace("**", "").replace("*", "").strip()

                    t_day_data = team_days_map.get(t.club, {}).get(day_name, {})
                    raw_players = t_day_data.get("players") or []
                    t_players = self._process_player_scores(raw_players)
                    players_by_team[t.club] = t_players

                    team_res_list.append(
                        MatchdayTeamResult(
                            team_name=t.club,
                            score=clean_score,
                            points=raw_pts,
                            is_home=is_home,
                            team_id=t.team_id,
                            players=t_players,
                        )
                    )

            def sort_key(item: MatchdayTeamResult):
                try:
                    pts = float(item.points) if item.points else -1.0
                except ValueError:
                    pts = -1.0
                return -pts

            team_res_list.sort(key=sort_key)
            for r_idx, item in enumerate(team_res_list, 1):
                item.rank = r_idx

            # Platzdaten & Austragungsort ermitteln
            target_day_data = team_days_map.get(muelheim_club_name, {}).get(day_name, {})
            if not target_day_data:
                for td_map in team_days_map.values():
                    if day_name in td_map and (td_map[day_name].get("clubname") or td_map[day_name].get("tee")):
                        target_day_data = td_map[day_name]
                        break

            venue = (target_day_data.get("clubname") or "").strip()
            if not venue:
                venue = table.matchday_venues.get(day_name, "")
            if not venue and "spieltag" in day_name.lower():
                if len(table.teams) == 5 and day_name == "1. Spieltag":
                    venue = "Spielfrei (keine Spielansetzung)"

            tee = (target_day_data.get("tee") or "").strip()
            date_val = table.matchday_dates.get(day_name, "")
            if not date_val and target_day_data.get("date"):
                date_val = str(target_day_data.get("date", "")).split()[0]

            muelheim_players = players_by_team.get(muelheim_club_name) or []

            # Dynamische Prüfung auf Ausfall / Nachholtermin / Geplant
            has_sc = day_has_scores.get(day_name, False) or len(muelheim_players) > 0
            is_canceled = False
            is_rescheduled = False
            status_note = ""

            if not played_days:
                # Saison hat noch nicht begonnen (z. B. 2027)
                status_note = "Ausstehend (Saison noch nicht gestartet)"
            elif not has_sc:
                # Wurde bereits ein späterer Spieltag gespielt oder liegt das Datum vor dem letzten gespielten Tag?
                later_played = any(
                    day_has_scores.get(later_name, False)
                    for later_name in spieltage_names[spieltage_names.index(day_name) + 1:]
                )
                day_date = date_val or table.matchday_dates.get(day_name, "")
                latest_played_date = max((table.matchday_dates.get(p, "") for p in played_days), default="")
                is_past = bool(day_date and latest_played_date and day_date < latest_played_date)

                if later_played or is_past:
                    is_canceled = True
                    status_note = "Ausgefallen / Nicht ausgetragen"
                    canceled_days.append(day_name)
                else:
                    status_note = "Ausstehend"
            else:
                try:
                    current_day_num = int("".join(filter(str.isdigit, day_name)))
                    for prev_day_name in spieltage_names[:spieltage_names.index(day_name)]:
                        if day_has_scores.get(prev_day_name, False):
                            prev_num = int("".join(filter(str.isdigit, prev_day_name)))
                            if prev_num > current_day_num:
                                is_rescheduled = True
                                status_note = f"Nachholtermin (ausgetragen nach {prev_num}. Spieltag)"
                                rescheduled_days.append(day_name)
                                break
                except (ValueError, TypeError):
                    pass

            details[day_name] = MatchdayDetail(
                day_name=sanitize_field(day_name, max_length=40),
                date=sanitize_field(date_val, max_length=24),
                venue=sanitize_field(venue, max_length=120),
                tee_info=sanitize_field(tee, max_length=100),
                team_results=team_res_list,
                players=muelheim_players,
                players_by_team=players_by_team,
                is_canceled=is_canceled,
                is_rescheduled=is_rescheduled,
                status_note=sanitize_field(status_note, max_length=100),
            )

        # Verknüpfung zwischen ausgefallenen und nachgeholten Spieltagen herstellen
        for c_day, r_day in zip(canceled_days, rescheduled_days):
            if c_day in details and r_day in details:
                details[c_day].linked_rescheduled_day = r_day
                details[r_day].linked_canceled_day = c_day

                # Ergebnisse und Spieler des Nachholspieltags auf den ausgefallenen Tag übertragen,
                # damit der Spieltag nicht leer bleibt, sondern die nachgeholten Daten zeigt:
                r_det = details[r_day]
                if not details[c_day].venue:
                    details[c_day].venue = f"{r_det.venue} (Nachholtermin am {r_det.date})"
                if not details[c_day].tee_info:
                    details[c_day].tee_info = r_det.tee_info
                if not details[c_day].team_results or all(not tr.score for tr in details[c_day].team_results):
                    details[c_day].team_results = r_det.team_results
                if not details[c_day].players:
                    details[c_day].players = r_det.players
                if not details[c_day].players_by_team:
                    details[c_day].players_by_team = r_det.players_by_team

                # Auch in team.matchdays des Spieltags eintragen
                for t in table.teams:
                    if not t.matchdays.get(c_day) and t.matchdays.get(r_day):
                        t.matchdays[c_day] = f"{t.matchdays[r_day]} [Nachholer]"

        return details

    # -------------------------------------------------------------------------
    # 3. Kompletter Datensatz für Mülheim 1 & 2 (Mehrjahres-Daten)
    # -------------------------------------------------------------------------

    def fetch_complete_muelheim_dataset(
        self,
        years: list[str] | None = None,
    ) -> dict[str, Any]:
        """Lädt Daten für GC Mülheim 1 und 2 für die angegebenen Jahre."""
        if years is None:
            years = ["2024", "2025", "2026", "2027"]

        dataset: dict[str, Any] = {}

        for year in years:
            dataset[year] = {}
            mapping_for_year = KNOWN_MUELHEIM_GROUPS.get(year, {})

            for team_key in ["1", "2"]:
                team_name = f"GC Mülheim {team_key}"
                group_info = mapping_for_year.get(team_key)

                if not group_info:
                    continue

                logger.info(
                    f"Lade Saison {year} für {team_name} ({group_info['group_name']})..."
                )

                table = self.fetch_live_group_table(
                    sub_league_id=group_info["league_id"],
                    sub_league_name=group_info["group_name"],
                    year=year,
                )

                team_id = group_info.get("team_id")
                details = self.build_matchday_details(table, target_team_id=team_id)
                table.matchdays_details = details

                dataset[year][team_key] = table.to_dict()

        return dataset

    # -------------------------------------------------------------------------
    # 4. Generierung von 'ergebnisse.html' mit Tailwind CSS via CDN
    # -------------------------------------------------------------------------

    def generate_interactive_mobile_html(
        self,
        dataset: dict[str, Any],
        filepath: str | Path = "ergebnisse.html",
        timestamp: str | None = None,
    ) -> None:
        """
        Erstellt eine moderne, mobil-optimierte HTML-Datei mit Tailwind CSS
        via CDN, strikter Content Security Policy (CSP), sauberem Tabellenlayout
        und ausgelagerter Anwendungslogik in 'app.js'.
        """
        path = Path(filepath)
        path.parent.mkdir(parents=True, exist_ok=True)

        if not timestamp:
            timestamp = datetime.now().strftime("%d.%m.%Y, %H:%M Uhr")

        logo_path = Path("GCMH_Logo_rund_freigestellt.png")
        if not logo_path.exists():
            candidate = Path(__file__).parent / "GCMH_Logo_rund_freigestellt.png"
            if candidate.exists():
                logo_path = candidate

        if logo_path.exists():
            import base64
            logo_b64 = base64.b64encode(logo_path.read_bytes()).decode("utf-8")
            logo_data_uri = f"data:image/png;base64,{logo_b64}"
        else:
            logo_data_uri = "GCMH_Logo_rund_freigestellt.png"

        json_data_str = json.dumps(dataset, ensure_ascii=False)
        escaped_json_str = json_data_str.replace("</", "<\\/")

        html_content = f"""<!DOCTYPE html>
<html lang="de" class="h-full">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <meta name="robots" content="noindex, nofollow">
    <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' https://cloud.umami.is; style-src 'self'; img-src 'self' data: https:; connect-src 'self' https://cloud.umami.is https://gateway.umami.is https://api-gateway.umami.dev https://api-gateway-eu.umami.dev; form-action 'self'; object-src 'none'; base-uri 'self';">
    <!-- PWA & Mobile Web App Meta-Tags -->
    <meta name="theme-color" content="#006eb7">
    <meta name="msapplication-navbutton-color" content="#006eb7">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
    <meta name="apple-mobile-web-app-title" content="AK 50 Golf">
    <link rel="manifest" href="manifest.json">
    <link rel="apple-touch-icon" href="icon-192.png">
    <link rel="icon" type="image/png" href="icon-192.png">
    <title>GV NRW - AK 50 Herren | GC Mülheim an der Ruhr</title>
    <!-- Statisch vorkompiliertes Tailwind CSS (lokal gebündelt, 100% offline-fähig) -->
    <link rel="stylesheet" href="styles.css">
    <!-- Externe Anwendungslogik & Event-Handler (ohne inline-scripts für strikte CSP) -->
    <script src="app.js" defer></script>
    <!-- Umami Analytics (cookie-frei, async+defer, nur auf dirkono.github.io & blocker-sicher) -->
    <script async defer src="https://cloud.umami.is/script.js" data-website-id="6613eab4-a2b8-456c-9894-f7b86d040628" data-domains="dirkono.github.io"></script>
</head>
<body class="bg-slate-100 dark:bg-slate-950 text-slate-900 dark:text-slate-100 min-h-full font-sans antialiased pb-10">

    <div class="max-w-xl mx-auto px-3 py-3 sm:px-4">

        <!-- Top Timestamp Banner -->
        <div class="flex items-center justify-between text-[11px] text-slate-600 dark:text-slate-300 bg-white/90 dark:bg-slate-800/90 backdrop-blur-md px-3 py-1.5 rounded-lg border border-slate-200 dark:border-slate-700 mb-2.5 shadow-2xs">
            <div class="flex items-center gap-1.5">
                <span class="relative flex h-2 w-2">
                    <span class="animate-ping absolute inline-flex h-full w-full rounded-full bg-sky-400 opacity-75"></span>
                    <span class="relative inline-flex rounded-full h-2 w-2 bg-sky-500"></span>
                </span>
                <span>Letztes Update: <strong class="text-slate-900 dark:text-white font-semibold">{timestamp}</strong></span>
            </div>
            <span class="px-2 py-0.2 rounded-full text-[10px] font-semibold bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 border border-blue-200/80 dark:border-blue-800/60">
                GV NRW
            </span>
        </div>

        <!-- Header with GC Mülheim Logo (Modern Editorial Blue-White Style) -->
        <header class="bg-white dark:bg-slate-800 rounded-xl px-3.5 py-3 sm:px-4 sm:py-3.5 mb-2.5 shadow-2xs border border-slate-200 dark:border-slate-700">
            <div class="flex justify-between items-center gap-3">
                <div class="flex items-center gap-3 min-w-0">
                    <div class="w-12 h-12 sm:w-14 sm:h-14 shrink-0 flex items-center justify-center">
                        <img src="{logo_data_uri}" alt="GC Mülheim Logo" class="w-full h-full object-contain filter drop-shadow-2xs" />
                    </div>
                    <div class="min-w-0">
                        <div class="text-[10px] font-semibold uppercase tracking-[0.14em] text-blue-700 dark:text-sky-400 leading-none truncate">GC Mülheim an der Ruhr</div>
                        <h1 class="text-base sm:text-lg font-bold tracking-tight text-blue-700 dark:text-sky-400 leading-tight mt-0.5 truncate">AK 50 Herren</h1>
                        <p id="subHeaderDesc" class="text-xs text-slate-500 dark:text-slate-400 mt-0.5 font-medium truncate">1. Mannschaft &middot; Saison 2026</p>
                    </div>
                </div>
                <div class="flex items-center shrink-0">
                    <button id="openShareBtn" title="Seite oder Ansicht teilen" class="bg-blue-50 hover:bg-blue-100 dark:bg-slate-700/80 dark:hover:bg-slate-700 active:scale-95 text-blue-700 dark:text-sky-300 text-xs px-3 py-1.5 rounded-lg font-semibold border border-blue-200/80 dark:border-slate-600 inline-flex items-center gap-1.5 transition-all shadow-2xs cursor-pointer">
                        <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                            <circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"/><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"/>
                        </svg>
                        <span>Teilen</span>
                    </button>
                </div>
            </div>
        </header>

        <!-- Controls: Season Year & Team Selector -->
        <div class="bg-white dark:bg-slate-800 rounded-xl p-2.5 border border-slate-200 dark:border-slate-700 mb-2.5 shadow-2xs space-y-2">
            <div>
                <span class="block text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-1">Saison / Jahr</span>
                <div class="grid grid-cols-4 gap-1 bg-slate-100 dark:bg-slate-900/60 p-0.5 rounded-lg" id="yearSelector">
                    <button class="py-1.5 text-xs font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white" data-year="2024">2024</button>
                    <button class="py-1.5 text-xs font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white" data-year="2025">2025</button>
                    <button class="py-1.5 text-xs font-semibold rounded-md bg-white dark:bg-slate-800 text-blue-700 dark:text-sky-400 shadow-2xs font-bold transition-all text-center" data-year="2026">2026</button>
                    <button class="py-1.5 text-xs font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white" data-year="2027">2027</button>
                </div>
            </div>
            <div>
                <span class="block text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-1">Mannschaft</span>
                <div class="grid grid-cols-2 gap-1.5 bg-slate-100 dark:bg-slate-900/60 p-0.5 rounded-lg" id="teamSelector">
                    <button class="py-1.5 px-2.5 text-xs rounded-md bg-white dark:bg-slate-800 text-blue-700 dark:text-sky-400 shadow-2xs font-bold transition-all flex items-center justify-center gap-1.5 cursor-pointer" data-team="1"><svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><line x1="4" y1="22" x2="4" y2="15"/></svg><span>GC Mülheim 1</span></button>
                    <button class="py-1.5 px-2.5 text-xs rounded-md text-slate-600 dark:text-slate-300 font-semibold transition-all flex items-center justify-center gap-1.5 hover:text-slate-900 dark:hover:text-white cursor-pointer" data-team="2"><svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><line x1="4" y1="22" x2="4" y2="15"/></svg><span>GC Mülheim 2</span></button>
                </div>
            </div>
        </div>

        <!-- Main Navigation Tabs: Liga & Spieltage vs. Spieler-Ranking vs. Rechner -->
        <div class="grid grid-cols-3 gap-1 p-1 bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 mb-2.5 shadow-2xs" id="mainTabBar">
            <button id="mainTabLiga" type="button" class="py-2 px-1.5 text-[11px] sm:text-xs font-bold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5 cursor-pointer truncate">
                <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>
                <span class="truncate">Liga &amp; Spieltage</span>
            </button>
            <button id="mainTabMvp" type="button" class="py-2 px-1.5 text-[11px] sm:text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-all inline-flex items-center justify-center gap-1.5 cursor-pointer truncate">
                <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>
                <span class="truncate">Spieler-Ranking</span>
            </button>
            <button id="mainTabCalc" type="button" class="py-2 px-1.5 text-[11px] sm:text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-all inline-flex items-center justify-center gap-1.5 cursor-pointer truncate">
                <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="2" width="16" height="20" rx="2"/><line x1="8" y1="6" x2="16" y2="6"/><line x1="8" y1="10" x2="8.01" y2="10"/><line x1="12" y1="10" x2="12.01" y2="10"/><line x1="16" y1="10" x2="16.01" y2="10"/><line x1="8" y1="14" x2="8.01" y2="14"/><line x1="12" y1="14" x2="12.01" y2="14"/><line x1="16" y1="14" x2="16.01" y2="14"/><line x1="8" y1="18" x2="12" y2="18"/><line x1="16" y1="18" x2="16.01" y2="18"/></svg>
                <span class="truncate">Rechner</span>
            </button>
        </div>

        <!-- View 1: Liga & Spieltage -->
        <div id="ligaViewSection">
        <!-- Upcoming Matchday Countdown & .ics Calendar Export (nur bei anstehenden Spieltagen sichtbar) -->
        <div id="nextMatchdayBanner" class="hidden mb-2.5"></div>

        <!-- Active League Title & Rank Badge -->
        <div class="flex items-center justify-between bg-white dark:bg-slate-800 p-2.5 sm:p-3 rounded-xl border border-slate-200 dark:border-slate-700 mb-2.5 shadow-2xs">
            <div>
                <h2 id="leagueGroupTitle" class="text-sm sm:text-base font-bold text-slate-900 dark:text-white">Liga 2.A (2026)</h2>
                <span id="leagueSubtitle" class="text-[11px] text-slate-500 dark:text-slate-400">NRW-Mannschaftsmeisterschaft Herren AK 50</span>
            </div>
            <span id="myRankBadge" class="bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 px-2.5 py-0.5 rounded-full text-xs font-bold border border-blue-200/80 dark:border-blue-800/60">
                Rang #3
            </span>
        </div>

        <!-- Standings Table (Clean Layout with Alternating Rows) -->
        <div class="bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden mb-3.5 shadow-2xs">
            <div class="px-3 py-2 bg-slate-50 dark:bg-slate-800/80 border-b border-slate-200 dark:border-slate-700 flex justify-between items-center">
                <div class="flex items-center gap-2">
                    <span class="text-[11px] font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200">Aktuelle Ligatabelle</span>
                    <span id="seasonPointsTag" class="text-xs font-bold text-blue-700 dark:text-sky-400"></span>
                </div>
                <button id="toggleAllBtn" class="text-[10px] font-semibold text-blue-700 dark:text-sky-400 hover:text-blue-800 dark:hover:text-sky-300 flex items-center gap-1 bg-white dark:bg-slate-700 px-2 py-0.5 rounded border border-slate-200 dark:border-slate-600 shadow-2xs transition-colors">
                    <span>Spieltage</span> <span>▾</span>
                </button>
            </div>
            <div class="overflow-x-auto">
                <table class="w-full text-left text-xs">
                    <thead class="bg-slate-100 dark:bg-slate-900/60 text-slate-500 dark:text-slate-400 uppercase text-[10px] font-semibold border-b border-slate-200 dark:border-slate-700">
                        <tr>
                            <th class="py-1.5 px-2 text-center w-9">#</th>
                            <th class="py-1.5 px-2.5">Club</th>
                            <th class="py-1.5 px-2.5 text-right">Punkte</th>
                            <th class="py-1.5 px-2.5 text-right">Ø über CR</th>
                        </tr>
                    </thead>
                    <tbody id="standingsTableBody" class="divide-y divide-slate-100 dark:divide-slate-700/60">
                        <!-- Dynamisch generiert -->
                    </tbody>
                </table>
            </div>
            <div id="tableNoticeContainer"></div>
        </div>

        <!-- Opponent Scouting Section (Historische Daten 2024–2026 für aktuelle Ligagegner) -->
        <div id="opponentScoutingSection" class="hidden mb-3.5"></div>

        <!-- Matchdays Grid Section -->
        <div class="flex items-center justify-between mb-2 px-1">
            <h3 class="text-xs font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200">Spieltage &amp; Ergebnisse</h3>
            <span class="text-[11px] text-slate-500 dark:text-slate-400 inline-flex items-center gap-1"><span>Tippen für Spielerdetails</span><svg class="w-3 h-3 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg></span>
        </div>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2" id="matchdaysGrid">
            <!-- Dynamisch generiert -->
        </div>
        </div>

        <!-- View 2: Spieler-Ranking (Konstanz-Auswertung) -->
        <div id="mvpViewSection" class="hidden space-y-2.5">
            <!-- Ranking Header & Zeitraum / Fairness Controls -->
            <div class="bg-white dark:bg-slate-800 rounded-xl p-3 border border-slate-200 dark:border-slate-700 shadow-2xs space-y-2.5">
                <div class="flex items-start justify-between gap-2">
                    <div>
                        <h2 id="mvpTitle" class="text-sm sm:text-base font-bold text-slate-900 dark:text-white inline-flex items-center gap-1.5"><svg class="w-4 h-4 text-blue-700 dark:text-sky-400 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg><span>Spieler-Ranking</span></h2>
                        <p id="mvpSubtitle" class="text-[11px] text-slate-500 dark:text-slate-400">GC Mülheim 1 • Saison 2026</p>
                    </div>
                    <span id="mvpMatchdaysBadge" class="shrink-0 bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 px-2.5 py-0.5 rounded-full text-[11px] font-bold border border-blue-200/80 dark:border-blue-800/60">
                        0 Spieltage
                    </span>
                </div>

                <!-- Zeitraum-Auswahl (Saisons + All-Time) -->
                <div>
                    <span class="block text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-1">Zeitraum</span>
                    <div class="grid grid-cols-5 gap-1 bg-slate-100 dark:bg-slate-900/60 p-0.5 rounded-lg" id="mvpScopeSelector">
                        <button type="button" class="py-1.5 text-[11px] font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white cursor-pointer" data-scope="2024">2024</button>
                        <button type="button" class="py-1.5 text-[11px] font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white cursor-pointer" data-scope="2025">2025</button>
                        <button type="button" class="py-1.5 text-[11px] font-semibold rounded-md bg-white dark:bg-slate-800 text-blue-700 dark:text-sky-400 shadow-2xs font-bold transition-all text-center cursor-pointer" data-scope="2026">2026</button>
                        <button type="button" class="py-1.5 text-[11px] font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white cursor-pointer" data-scope="2027">2027</button>
                        <button type="button" class="py-1.5 text-[11px] font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white cursor-pointer" data-scope="all">All-Time</button>
                    </div>
                </div>

                <!-- Fairness-Filter -->
                <div class="flex items-center justify-between gap-2 pt-1 border-t border-slate-100 dark:border-slate-700/60">
                    <label for="mvpMinAppsCheckbox" class="inline-flex items-center gap-2 text-xs font-medium text-slate-700 dark:text-slate-200 cursor-pointer select-none">
                        <input id="mvpMinAppsCheckbox" type="checkbox" checked class="w-3.5 h-3.5 rounded border-slate-300 text-blue-700 focus:ring-blue-600 cursor-pointer" />
                        <span>Min. 2 Einsätze</span>
                    </label>
                    <span id="mvpFilterHint" class="text-[11px] text-slate-500 dark:text-slate-400 text-right"></span>
                </div>
            </div>

            <!-- MVP Tabelle / Empty State -->
            <div class="bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden shadow-2xs">
                <div id="mvpTableWrapper" class="overflow-x-auto">
                    <table class="w-full text-left text-xs">
                        <thead class="bg-slate-100 dark:bg-slate-900/60 text-slate-500 dark:text-slate-400 uppercase text-[10px] font-semibold border-b border-slate-200 dark:border-slate-700">
                            <tr>
                                <th class="py-2 px-2 text-center w-9">#</th>
                                <th class="py-2 px-2">Spieler</th>
                                <th class="py-2 px-1.5 text-center" title="Einsätze mit gültigem Score">Eins.</th>
                                <th class="py-2 px-2 text-right" title="Durchschnittlicher Score über Course Rating">Ø &gt; CR</th>
                                <th class="py-2 px-2 text-right" title="Bester Einzel-Score über CR">Best</th>
                                <th class="py-2 px-2 text-right" title="Gewertete Runden (ohne Streicher)">Wertung</th>
                            </tr>
                        </thead>
                        <tbody id="mvpTableBody" class="divide-y divide-slate-100 dark:divide-slate-700/60">
                            <!-- Dynamisch generiert -->
                        </tbody>
                    </table>
                </div>
                <div id="mvpEmptyState" class="hidden p-6 text-center"></div>
                <div class="px-3 py-2 bg-slate-50 dark:bg-slate-900/40 border-t border-slate-100 dark:border-slate-700/60 text-[10px] text-slate-500 dark:text-slate-400">
                    Sortiert nach Ø &gt; CR (niedrigster Wert = Platz 1). Wertung: Top 5 pro Spieltag (ab 6 Startern wird 1 Streicher abgezogen); DNS/DQ/NR werden ausgeschlossen.
                </div>
            </div>
        </div>

        <!-- View 3: Tabellen-Rechner (Was-wäre-wenn Simulator) -->
        <div id="calcViewSection" class="hidden space-y-2.5">
            <!-- Rechner Header & Reset -->
            <div class="bg-white dark:bg-slate-800 rounded-xl p-3 border border-slate-200 dark:border-slate-700 shadow-2xs space-y-2">
                <div class="flex items-start justify-between gap-2">
                    <div class="min-w-0">
                        <h2 id="calcTitle" class="text-sm sm:text-base font-bold text-slate-900 dark:text-white inline-flex items-center gap-1.5"><svg class="w-4 h-4 text-blue-700 dark:text-sky-400 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="2" width="16" height="20" rx="2"/><line x1="8" y1="6" x2="16" y2="6"/><line x1="8" y1="10" x2="8.01" y2="10"/><line x1="12" y1="10" x2="12.01" y2="10"/><line x1="16" y1="10" x2="16.01" y2="10"/><line x1="8" y1="14" x2="8.01" y2="14"/><line x1="12" y1="14" x2="12.01" y2="14"/><line x1="16" y1="14" x2="16.01" y2="14"/><line x1="8" y1="18" x2="12" y2="18"/><line x1="16" y1="18" x2="16.01" y2="18"/></svg><span>Tabellen-Rechner</span></h2>
                        <p id="calcSubtitle" class="text-[11px] text-slate-500 dark:text-slate-400 truncate">GC Mülheim 1 • Saison 2026</p>
                    </div>
                    <button id="calcResetBtn" type="button" class="shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-slate-700 dark:hover:bg-slate-600 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-600 active:scale-95 transition-all cursor-pointer">
                        <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/></svg>
                        <span>Zurücksetzen</span>
                    </button>
                </div>
                <div id="calcModeNotice" class="hidden"></div>
                <div id="calcClinchSummary" class="hidden"></div>
            </div>

            <!-- Projizierte Endtabelle (Live-Vorschau) -->
            <div class="bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden shadow-2xs">
                <div class="px-3 py-2 bg-slate-50 dark:bg-slate-800/80 border-b border-slate-200 dark:border-slate-700 flex justify-between items-center gap-2">
                    <span class="text-[11px] font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200">Projizierte Endtabelle</span>
                    <span id="calcPointsRuleBadge" class="text-[10px] font-semibold text-blue-700 dark:text-sky-400">6–1 Punkte</span>
                </div>
                <div id="calcTableWrapper" class="overflow-x-auto">
                    <table class="w-full text-left text-xs">
                        <thead class="bg-slate-100 dark:bg-slate-900/60 text-slate-500 dark:text-slate-400 uppercase text-[10px] font-semibold border-b border-slate-200 dark:border-slate-700">
                            <tr>
                                <th class="py-2 px-1.5 text-center w-12">Rang</th>
                                <th class="py-2 px-1.5">Club</th>
                                <th class="py-2 px-1.5 text-right">Ist</th>
                                <th class="py-2 px-1.5 text-right">+Sim</th>
                                <th class="py-2 px-1.5 text-right">Ges.</th>
                                <th class="py-2 px-1.5 text-right" title="Maximal noch erreichbare Punkte">Max</th>
                            </tr>
                        </thead>
                        <tbody id="calcTableBody" class="divide-y divide-slate-100 dark:divide-slate-700/60">
                            <!-- Dynamisch generiert -->
                        </tbody>
                    </table>
                </div>
                <div id="calcEmptyState" class="hidden p-6 text-center"></div>
                <div class="px-3 py-2 bg-slate-50 dark:bg-slate-900/40 border-t border-slate-100 dark:border-slate-700/60 text-[10px] text-slate-500 dark:text-slate-400">
                    Tie-Breaker: Bei Punktgleichheit entscheidet der niedrigere Ø &gt; CR. Max = maximal erreichbare Punkte; Status-Badges markieren rein rechnerisch abgesicherte Plätze.
                </div>
            </div>

            <!-- Spieltags-Eingaben (Auto-Tausch Dropdowns) -->
            <div id="calcMatchdaysContainer" class="space-y-2.5">
                <!-- Dynamisch generiert -->
            </div>
        </div>

        <!-- Modal Dialog for Matchday Details -->
        <div class="fixed inset-0 z-50 hidden items-end sm:items-center justify-center p-0 sm:p-4 bg-black/60 backdrop-blur-xs" id="detailModal">
            <div class="bg-white dark:bg-slate-800 w-full max-w-xl rounded-t-3xl sm:rounded-2xl max-h-[90vh] overflow-y-auto p-4 sm:p-6 shadow-2xl transition-all">
                <div class="flex justify-between items-start pb-3 border-b border-slate-200 dark:border-slate-700 mb-3">
                    <div>
                        <h3 id="modalDayTitle" class="text-lg font-extrabold text-slate-900 dark:text-white">1. Spieltag</h3>
                        <p id="modalDayDate" class="text-xs text-slate-500 dark:text-slate-400 mt-0.5">Datum: 25.04.2026</p>
                    </div>
                    <button id="closeDetailModalBtn" class="bg-slate-100 dark:bg-slate-700 text-slate-500 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white rounded-full w-8 h-8 flex items-center justify-center font-bold text-sm">✕</button>
                </div>

                <div id="modalBannerContainer"></div>

                <div class="bg-slate-50 dark:bg-slate-900/60 p-3 rounded-xl text-xs text-slate-600 dark:text-slate-300 border border-slate-200 dark:border-slate-700 mb-3 space-y-1" id="modalVenueBox">
                    <div>Austragungsort: <strong id="modalVenueText" class="text-slate-900 dark:text-white">-</strong></div>
                    <div id="modalTeeRow">Platzdaten: <strong id="modalTeeText" class="text-slate-900 dark:text-white">-</strong></div>
                </div>

                <!-- Modal Navigation Tabs -->
                <div class="grid grid-cols-2 gap-1.5 p-1 bg-slate-100 dark:bg-slate-900/60 rounded-xl mb-3.5">
                    <button class="py-2 px-2 text-xs font-semibold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5" id="tabBtnTeams">
                        <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>
                        <span>Mannschaftswertung</span>
                    </button>
                    <button class="py-2 px-2 text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 transition-all inline-flex items-center justify-center gap-1.5 truncate" id="tabBtnPlayers">
                        <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
                        <span class="truncate">Einzelspieler</span>
                    </button>
                </div>

                <!-- Tab Content 1: Team Results -->
                <div id="tabContentTeams">
                    <div id="modalRankGapBanner" class="hidden mb-2.5"></div>
                    <div class="overflow-hidden rounded-xl border border-slate-200 dark:border-slate-700">
                        <table class="w-full text-left text-xs divide-y divide-slate-200 dark:divide-slate-700">
                            <thead class="bg-slate-100 dark:bg-slate-900/60 text-slate-500 dark:text-slate-400 uppercase text-[10px] font-semibold">
                                <tr>
                                    <th class="py-2 px-2.5 text-center w-8">Rang</th>
                                    <th class="py-2 px-2.5">Mannschaft</th>
                                    <th class="py-2 px-2.5 text-right">Schläge &gt; CR</th>
                                    <th class="py-2 px-2.5 text-right">Punkte</th>
                                    <th class="py-2 px-1 text-center w-7"></th>
                                </tr>
                            </thead>
                            <tbody id="modalTeamResultsBody" class="divide-y divide-slate-100 dark:divide-slate-700/60">
                                <!-- Dynamisch generiert -->
                            </tbody>
                        </table>
                    </div>
                    <p class="text-[11px] text-slate-400 dark:text-slate-500 text-center mt-2 flex items-center justify-center gap-1">
                        <span>Tippe auf eine Mannschaft, um deren Einzelspieler zu sehen</span>
                        <svg class="w-3 h-3 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg>
                    </p>
                </div>

                <!-- Tab Content 2: Player Results -->
                <div id="tabContentPlayers" class="hidden space-y-2">
                    <div id="modalPlayerTeamBar" class="flex items-center gap-1.5 overflow-x-auto pb-1 mb-2 scrollbar-none">
                        <!-- Dynamisch generiert (Team-Chips) -->
                    </div>
                    <!-- Umschalter für direkten Vergleich (wird nur angezeigt, wenn Gegner gewählt ist) -->
                    <div id="modalCompareToggleBar" class="hidden grid grid-cols-2 gap-1 p-1 bg-slate-100 dark:bg-slate-900/60 rounded-xl mb-2.5">
                        <button id="btnViewSolo" class="py-1.5 px-2 text-xs font-semibold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5">
                            <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
                            <span>Nur Gegner</span>
                        </button>
                        <button id="btnViewCompare" class="py-1.5 px-2 text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 transition-all inline-flex items-center justify-center gap-1.5 hover:text-slate-900 dark:hover:text-white">
                            <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m16 3 4 4-4 4"/><path d="M20 7H4"/><path d="m8 21-4-4 4-4"/><path d="M4 17h16"/></svg>
                            <span>Vergleich mit Mülheim</span>
                        </button>
                    </div>
                    <div id="modalPlayersList" class="space-y-2">
                        <!-- Dynamisch generiert -->
                    </div>
                    <div id="modalCompareContainer" class="hidden space-y-3">
                        <!-- Dynamisch generiert (VS-Header, Splits, Positions-Duelle) -->
                    </div>
                </div>
            </div>
        </div>

        <!-- Share Modal Dialog -->
        <div class="fixed inset-0 z-50 hidden items-end sm:items-center justify-center p-0 sm:p-4 bg-black/60 backdrop-blur-xs" id="shareModal">
            <div class="bg-white dark:bg-slate-800 w-full max-w-sm rounded-t-2xl sm:rounded-xl max-h-[90vh] overflow-y-auto p-4 shadow-2xl transition-all">
                <div class="flex justify-between items-start pb-2 border-b border-slate-200 dark:border-slate-700 mb-3">
                    <div>
                        <h3 class="text-sm font-extrabold text-slate-900 dark:text-white flex items-center gap-1.5">
                            <svg class="w-4 h-4 text-blue-700 dark:text-sky-400 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>
                            <span>Ansicht teilen</span>
                        </h3>
                        <p id="shareModalSubtitle" class="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">GC Mülheim 1 • Saison 2026</p>
                    </div>
                    <button id="closeShareModalBtn" class="bg-slate-100 dark:bg-slate-700 text-slate-500 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white rounded-full w-6 h-6 flex items-center justify-center font-bold text-xs">✕</button>
                </div>

                <div class="space-y-2.5">
                    <!-- Share URL input & copy button -->
                    <div>
                        <label class="block text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400 mb-1">Link zum Teilen</label>
                        <div class="flex items-center gap-1.5">
                            <input type="text" id="shareUrlInput" readonly class="w-full text-xs bg-slate-50 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700 rounded-lg px-2.5 py-1.5 text-slate-800 dark:text-slate-200 font-mono select-all focus:outline-none" />
                            <button id="copyShareBtn" class="shrink-0 bg-blue-700 hover:bg-blue-800 active:scale-95 text-white text-xs font-bold px-3 py-1.5 rounded-lg transition-all flex items-center gap-1">
                                <span>Kopieren</span>
                            </button>
                        </div>
                    </div>

                    <!-- Direct Sharing Channels -->
                    <div class="pt-1 space-y-1.5">
                        <span class="block text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400">Direkt senden</span>
                        <div class="grid grid-cols-2 gap-2">
                            <button id="shareWhatsAppBtn" class="w-full bg-blue-700 hover:bg-blue-800 active:scale-95 text-white text-xs font-bold py-2 px-3 rounded-lg flex items-center justify-center gap-1.5 transition-all shadow-2xs">
                                <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>
                                <span>WhatsApp</span>
                            </button>
                            <button id="shareEmailBtn" class="w-full bg-white dark:bg-slate-700 hover:bg-blue-50 dark:hover:bg-slate-600 active:scale-95 text-blue-700 dark:text-sky-300 border border-blue-200 dark:border-slate-600 text-xs font-bold py-2 px-3 rounded-lg flex items-center justify-center gap-1.5 transition-all shadow-2xs">
                                <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>
                                <span>E-Mail</span>
                            </button>
                        </div>
                        <button id="systemShareBtn" class="w-full bg-slate-100 dark:bg-slate-700/80 hover:bg-slate-200 dark:hover:bg-slate-700 active:scale-95 text-slate-700 dark:text-slate-200 text-xs font-semibold py-1.5 px-3 rounded-lg flex items-center justify-center gap-1.5 transition-all">
                            <svg class="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8"/><polyline points="16 6 12 2 8 6"/><line x1="12" y1="2" x2="12" y2="15"/></svg>
                            <span>System-Teilen</span>
                        </button>
                    </div>
                </div>
            </div>
        </div>

        <footer class="text-center text-xs text-slate-400 dark:text-slate-500 mt-6 pt-4 border-t border-slate-200/60 dark:border-slate-800">
            Datenquelle: Golfverband NRW (GV NRW) &bull; Mobil-optimierte Ansicht
        </footer>

    </div>

    <!-- Toast Notification for Share / Clipboard -->
    <div id="toastNotification" class="fixed bottom-6 left-1/2 transform -translate-x-1/2 z-50 pointer-events-none transition-all duration-300 opacity-0 translate-y-3">
        <div class="bg-slate-900/90 dark:bg-blue-950/90 text-white text-xs font-semibold px-4 py-2 rounded-full shadow-lg backdrop-blur-md border border-slate-700 dark:border-blue-700/60 flex items-center gap-2">
            <span id="toastIcon" class="inline-flex items-center shrink-0"></span>
            <span id="toastMessage">Link in die Zwischenablage kopiert!</span>
        </div>
    </div>

    <!-- Embedded Scraped Data (JSON) -->
    <script id="golf-data" type="application/json">
{escaped_json_str}
    </script>
</body>
</html>
"""
        with open(path, "w", encoding="utf-8") as f:
            f.write(html_content)
        logger.info(f"Moderne Web-App erfolgreich generiert: {path}")

        # Generiere auch die zugehörige app.js im selben Verzeichnis
        base_dir = path.parent if path.parent.is_dir() else Path(".")
        generate_app_js(base_dir)


def generate_app_js(output_dir: Path | str = ".") -> Path:
    """
    Erzeugt die externe JavaScript-Datei 'app.js' für ergebnisse.html.
    Enthält die gesamte Anwendungslogik mit sicherem DOM-Rendering (textContent,
    document.createElement, Priorität 2), Event-Listenern (keine inline-onclick)
    sowie die Tailwind-CSS-Farbkonfiguration für strikte CSP-Konformität.
    """
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    app_file = out_path / "app.js"

    app_code = """// =============================================================================
// GV NRW AK 50 Herren - Web-App Logik (app.js)
// Strikte CSP- & DOM-Sicherheit: textContent, createElement, sicheres DOM-Rendering
// =============================================================================

// 1. Tailwind CSS Konfiguration (GC Mülheim Vereinsblau #006eb7)
window.tailwind = window.tailwind || {};
window.tailwind.config = {
    darkMode: 'media',
    theme: {
        extend: {
            colors: {
                blue: {
                    50: '#f0f7fc',
                    100: '#e0eff9',
                    200: '#c2d0ed',
                    300: '#8fc1e8',
                    400: '#4fa3dc',
                    500: '#1b88ce',
                    600: '#006eb7',
                    700: '#006eb7',
                    800: '#00558f',
                    900: '#003e69',
                    950: '#00223b',
                    DEFAULT: '#006eb7',
                },
                gcmh: {
                    50: '#f0f7fc',
                    100: '#e0eff9',
                    200: '#c2d0ed',
                    300: '#8fc1e8',
                    400: '#4fa3dc',
                    500: '#1b88ce',
                    600: '#006eb7',
                    700: '#006eb7',
                    800: '#00558f',
                    900: '#003e69',
                    950: '#00223b',
                    DEFAULT: '#006eb7',
                },
                sky: {
                    50: '#f0f7fc',
                    100: '#e0eff9',
                    200: '#c2d0ed',
                    300: '#8fc1e8',
                    400: '#4fa3dc',
                    500: '#1b88ce',
                    600: '#006eb7',
                    700: '#006eb7',
                    800: '#00558f',
                    900: '#003e69',
                    950: '#00223b',
                    DEFAULT: '#006eb7',
                }
            }
        }
    }
};

// 2. DOM-Hilfsfunktion für sicheres Erstellen von Elementen (XSS-frei)
function el(tag, classes = '', text = null) {
    const elem = document.createElement(tag);
    if (classes) elem.className = classes;
    if (text !== null && text !== undefined) elem.textContent = text;
    return elem;
}

// 2a. Einheitliches Lucide-Line-Icon-Set (100% Inline-SVG via currentColor, XSS- & CSP-sicher)
const SVG_NS = 'http://www.w3.org/2000/svg';
const LUCIDE_ICONS = {
    trophy: [
        ['path', { d: 'M6 9H4.5a2.5 2.5 0 0 1 0-5H6' }],
        ['path', { d: 'M18 9h1.5a2.5 2.5 0 0 0 0-5H18' }],
        ['path', { d: 'M4 22h16' }],
        ['path', { d: 'M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22' }],
        ['path', { d: 'M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22' }],
        ['path', { d: 'M18 2H6v7a6 6 0 0 0 12 0V2Z' }],
    ],
    star: [
        ['polygon', { points: '12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2' }],
    ],
    calculator: [
        ['rect', { x: '4', y: '2', width: '16', height: '20', rx: '2' }],
        ['line', { x1: '8', y1: '6', x2: '16', y2: '6' }],
        ['line', { x1: '8', y1: '10', x2: '8.01', y2: '10' }],
        ['line', { x1: '12', y1: '10', x2: '12.01', y2: '10' }],
        ['line', { x1: '16', y1: '10', x2: '16.01', y2: '10' }],
        ['line', { x1: '8', y1: '14', x2: '8.01', y2: '14' }],
        ['line', { x1: '12', y1: '14', x2: '12.01', y2: '14' }],
        ['line', { x1: '16', y1: '14', x2: '16.01', y2: '14' }],
        ['line', { x1: '8', y1: '18', x2: '12', y2: '18' }],
        ['line', { x1: '16', y1: '18', x2: '16.01', y2: '18' }],
    ],
    flag: [
        ['path', { d: 'M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z' }],
        ['line', { x1: '4', y1: '22', x2: '4', y2: '15' }],
    ],
    target: [
        ['circle', { cx: '12', cy: '12', r: '10' }],
        ['circle', { cx: '12', cy: '12', r: '6' }],
        ['circle', { cx: '12', cy: '12', r: '2' }],
    ],
    calendar: [
        ['rect', { x: '3', y: '4', width: '18', height: '18', rx: '2' }],
        ['line', { x1: '16', y1: '2', x2: '16', y2: '6' }],
        ['line', { x1: '8', y1: '2', x2: '8', y2: '6' }],
        ['line', { x1: '3', y1: '10', x2: '21', y2: '10' }],
    ],
    home: [
        ['path', { d: 'M3 10.5 12 3l9 7.5' }],
        ['path', { d: 'M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5' }],
    ],
    lock: [
        ['rect', { x: '3', y: '11', width: '18', height: '11', rx: '2' }],
        ['path', { d: 'M7 11V7a5 5 0 0 1 10 0v4' }],
    ],
    shield: [
        ['path', { d: 'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z' }],
        ['path', { d: 'm9 12 2 2 4-4' }],
    ],
    arrowDown: [
        ['circle', { cx: '12', cy: '12', r: '10' }],
        ['path', { d: 'M12 8v8' }],
        ['path', { d: 'm8 12 4 4 4-4' }],
    ],
    info: [
        ['circle', { cx: '12', cy: '12', r: '10' }],
        ['line', { x1: '12', y1: '16', x2: '12', y2: '12' }],
        ['line', { x1: '12', y1: '8', x2: '12.01', y2: '8' }],
    ],
    chart: [
        ['line', { x1: '18', y1: '20', x2: '18', y2: '10' }],
        ['line', { x1: '12', y1: '20', x2: '12', y2: '4' }],
        ['line', { x1: '6', y1: '20', x2: '6', y2: '14' }],
    ],
    user: [
        ['path', { d: 'M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2' }],
        ['circle', { cx: '12', cy: '7', r: '4' }],
    ],
    compare: [
        ['path', { d: 'm16 3 4 4-4 4' }],
        ['path', { d: 'M20 7H4' }],
        ['path', { d: 'm8 21-4-4 4-4' }],
        ['path', { d: 'M4 17h16' }],
    ],
    refresh: [
        ['path', { d: 'M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8' }],
        ['path', { d: 'M21 3v5h-5' }],
        ['path', { d: 'M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16' }],
        ['path', { d: 'M3 21v-5h5' }],
    ],
    link: [
        ['path', { d: 'M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71' }],
        ['path', { d: 'M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71' }],
    ],
    check: [
        ['polyline', { points: '20 6 9 17 4 12' }],
    ],
    alert: [
        ['circle', { cx: '12', cy: '12', r: '10' }],
        ['line', { x1: '12', y1: '8', x2: '12', y2: '12' }],
        ['line', { x1: '12', y1: '16', x2: '12.01', y2: '16' }],
    ],
    chevronRight: [
        ['polyline', { points: '9 18 15 12 9 6' }],
    ],
};

function svgIcon(name, classes = 'w-3.5 h-3.5 shrink-0') {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.85');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('class', classes);
    const shapes = LUCIDE_ICONS[name] || LUCIDE_ICONS.info;
    shapes.forEach(([tag, attrs]) => {
        const node = document.createElementNS(SVG_NS, tag);
        Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
        svg.appendChild(node);
    });
    return svg;
}

// 2b. Blocker- & Offline-sicheres Umami Event-Tracking (ohne personenbezogene Daten)
// Trackt ausschließlich auf dirkono.github.io und respektiert umami.disabled im localStorage
const ALLOWED_TRACKING_HOST = 'dirkono.github.io';
let pendingNoTrackToast = null;

function handleNoTrackParam(params) {
    try {
        const raw = params.get('notrack');
        if (raw === null) return;
        const val = String(raw).trim().toLowerCase();
        if (val === '1' || val === 'true') {
            localStorage.setItem('umami.disabled', '1');
            pendingNoTrackToast = 'Umami-Tracking für dieses Gerät deaktiviert';
        } else if (val === '0' || val === 'false') {
            localStorage.removeItem('umami.disabled');
            pendingNoTrackToast = 'Umami-Tracking für dieses Gerät aktiviert';
        }
        if (window.history && typeof window.history.replaceState === 'function') {
            const cleanUrl = new URL(window.location.href);
            cleanUrl.searchParams.delete('notrack');
            window.history.replaceState({}, '', cleanUrl.pathname + cleanUrl.search + cleanUrl.hash);
        }
    } catch (e) {
        // Stilles Ignorieren bei gesperrtem localStorage / file://
    }
}

function trackEvent(eventName, data) {
    try {
        if (window.location?.hostname !== ALLOWED_TRACKING_HOST) return;
        if (localStorage.getItem('umami.disabled') === '1') return;
        if (window.umami && typeof window.umami.track === 'function') {
            data ? window.umami.track(eventName, data) : window.umami.track(eventName);
        }
    } catch (e) {
        // Stilles Ignorieren, falls Blocker oder Offline-Modus aktiv
    }
}

// 3. Daten & Initialer Zustand
let GVNRW_DATA = {};
try {
    const dataEl = document.getElementById('golf-data');
    if (dataEl && dataEl.textContent) {
        GVNRW_DATA = JSON.parse(dataEl.textContent);
    }
} catch (err) {
    console.error('[App] Fehler beim Parsen von #golf-data:', err);
}

const ALLOWED_YEARS = ['2024', '2025', '2026', '2027'];
const ALLOWED_TEAMS = ['1', '2'];
const ALLOWED_MVP_SCOPES = [...ALLOWED_YEARS, 'all'];

function sanitizeYearParam(val, fallback = '2026') {
    const s = val == null ? '' : String(val).trim();
    return ALLOWED_YEARS.includes(s) ? s : fallback;
}

function sanitizeTeamParam(val, fallback = '1') {
    const s = val == null ? '' : String(val).trim();
    return ALLOWED_TEAMS.includes(s) ? s : fallback;
}

function sanitizeMvpScope(val, fallback = '2026') {
    const s = val == null ? '' : String(val).trim();
    return ALLOWED_MVP_SCOPES.includes(s) ? s : fallback;
}

const urlParams = new URLSearchParams(window.location.search);
handleNoTrackParam(urlParams);
let currentYear = sanitizeYearParam(urlParams.get('year') || localStorage.getItem('gvnrw_year'), '2026');
let currentTeam = sanitizeTeamParam(urlParams.get('team') || localStorage.getItem('gvnrw_team'), '1');
let currentMainTab = 'liga';
let currentMvpScope = currentYear;
let mvpMinAppsPref = true;
const calcSimState = {};
const scoutingExpandedState = {};
let currentModalTab = 'teams';
let currentModalDayKey = null;
let currentModalTeamName = null;
let currentModalViewMode = 'solo';
let allTableExpanded = false;

function getShortTeamName(name) {
    if (!name) return 'Team';
    return name
        .replace(/^(Golfclub|im Golfclub|Golf Club|Golf-Club|GC|im)\\s+/i, '')
        .replace(/\\s+e\\.V\\.?/i, '')
        .trim();
}

function parseScoreOverCr(val) {
    if (val === null || val === undefined) return null;
    const cleaned = String(val).replace(/[()]/g, '').trim().replace(',', '.');
    if (!cleaned || !/^[+-]?\\d+(\\.\\d+)?$/.test(cleaned)) return null;
    const num = Number(cleaned);
    return Number.isFinite(num) ? num : null;
}

function formatStrokeDiff(diff) {
    const absVal = Math.abs(diff);
    const rounded = Math.round(absVal * 10) / 10;
    const numStr = rounded.toFixed(1).replace('.', ',');
    return `${numStr} ${rounded === 1 ? 'Schlag' : 'Schläge'}`;
}

function formatSignedCr(val) {
    if (val === null || val === undefined || !Number.isFinite(val)) return '-';
    const rounded = Math.round(val * 10) / 10;
    const absStr = Math.abs(rounded).toFixed(1).replace('.', ',');
    if (rounded > 0) return `+${absStr}`;
    if (rounded < 0) return `-${absStr}`;
    return '0,0';
}

function isNonCountingStatus(p) {
    if (!p) return true;
    const rawCr = (p.plus_cr !== undefined && p.plus_cr !== null && p.plus_cr !== '') ? p.plus_cr : p.cr_diff;
    const rawBrutto = (p.erg_brutto !== undefined && p.erg_brutto !== null && p.erg_brutto !== '') ? p.erg_brutto : p.brutto;
    const statusPattern = /^(dns|dq|nr|wd|disq\\.?|n\\.?a\\.?|-|—)$/i;
    if (rawCr !== undefined && rawCr !== null && statusPattern.test(String(rawCr).trim())) return true;
    if (rawBrutto !== undefined && rawBrutto !== null && statusPattern.test(String(rawBrutto).trim())) return true;
    return parseScoreOverCr(rawCr) === null;
}

function getStreicherIndex(players) {
    if (!Array.isArray(players) || players.length <= 5) return -1;

    const invalidIndices = [];
    let maxVal = -Infinity;
    let maxIndices = [];

    players.forEach((p, idx) => {
        const rawCr = (p && p.plus_cr !== undefined && p.plus_cr !== null && p.plus_cr !== '') ? p.plus_cr : p?.cr_diff;
        const val = isNonCountingStatus(p) ? null : parseScoreOverCr(rawCr);
        if (val === null) {
            invalidIndices.push(idx);
        } else if (val > maxVal) {
            maxVal = val;
            maxIndices = [idx];
        } else if (val === maxVal) {
            maxIndices.push(idx);
        }
    });

    // Ungültige Werte (DNS/DQ/NR) zählen als schlechtestes Ergebnis; genau einen als Streicher markieren
    const candidates = invalidIndices.length > 0 ? invalidIndices : maxIndices;
    if (candidates.length === 0) return -1;
    if (candidates.length === 1) return candidates[0];

    const flagged = candidates.filter(idx => !!(players[idx]?.is_streichergebnis || players[idx]?.is_cutoff));
    if (flagged.length > 0) return flagged[flagged.length - 1];
    return candidates[candidates.length - 1];
}

function computeMatchdayRankGap(d) {
    if (!d || !Array.isArray(d.team_results) || d.team_results.length < 2) return null;
    if (d.is_canceled && !d.linked_rescheduled_day) return null;

    const scored = d.team_results
        .map((r, idx) => {
            const scoreVal = parseScoreOverCr(r?.score);
            const rankNum = parseInt(r?.rank, 10);
            return {
                team_name: r?.team_name || '',
                scoreVal,
                rank: Number.isFinite(rankNum) && rankNum > 0 ? rankNum : null,
                origIdx: idx,
            };
        })
        .filter(item => item.scoreVal !== null);

    if (scored.length < 2) return null;

    scored.sort((a, b) => {
        if (a.rank !== null && b.rank !== null && a.rank !== b.rank) return a.rank - b.rank;
        if (a.scoreVal !== b.scoreVal) return a.scoreVal - b.scoreVal;
        return a.origIdx - b.origIdx;
    });

    const myIdx = scored.findIndex(item => item.team_name.toLowerCase().includes('mülheim'));
    if (myIdx === -1) return null;

    const myEntry = scored[myIdx];

    if (myIdx === 0) {
        const second = scored[1];
        const diff = second.scoreVal - myEntry.scoreVal;
        const oppShort = getShortTeamName(second.team_name);
        if (Math.abs(diff) < 0.05) {
            return {
                isLeader: true,
                isTied: true,
                text: `Tagesführung (Schlaggleich mit ${oppShort})`,
            };
        }
        return {
            isLeader: true,
            isTied: false,
            text: `Tagesführung (+${formatStrokeDiff(diff)} vor ${oppShort})`,
        };
    }

    const ahead = scored[myIdx - 1];
    const aheadRank = ahead.rank !== null ? ahead.rank : myIdx;
    const aheadShort = getShortTeamName(ahead.team_name);
    const diff = myEntry.scoreVal - ahead.scoreVal;

    if (Math.abs(diff) < 0.05) {
        return {
            isLeader: false,
            isTied: true,
            text: `▲ Schlaggleich mit Platz ${aheadRank} (${aheadShort})`,
        };
    }

    return {
        isLeader: false,
        isTied: false,
        text: `▲ ${formatStrokeDiff(diff)} bis Platz ${aheadRank} (${aheadShort})`,
    };
}

// 4. UI-Hilfsfunktionen & Sharing
function showToast(message, iconName = 'check') {
    const toast = document.getElementById('toastNotification');
    const msgEl = document.getElementById('toastMessage');
    const iconEl = document.getElementById('toastIcon');
    if (!toast) return;
    if (msgEl) msgEl.textContent = message;
    if (iconEl) {
        iconEl.replaceChildren();
        iconEl.appendChild(svgIcon(LUCIDE_ICONS[iconName] ? iconName : 'check', 'w-3.5 h-3.5 text-sky-300 shrink-0'));
    }
    toast.classList.remove('opacity-0', 'translate-y-3');
    toast.classList.add('opacity-100', 'translate-y-0');
    setTimeout(() => {
        toast.classList.remove('opacity-100', 'translate-y-0');
        toast.classList.add('opacity-0', 'translate-y-3');
    }, 2500);
}

function getShareUrl() {
    if (window.location.protocol.startsWith('http')) {
        const u = new URL(window.location.href);
        u.searchParams.set('year', currentYear);
        u.searchParams.set('team', currentTeam);
        return u.toString();
    }
    const officialLinks = {
        '2024': { '1': 'https://gvnrw.liga.golf/3324/3325?year=2024', '2': 'https://gvnrw.liga.golf/3324/3359?year=2024' },
        '2025': { '1': 'https://gvnrw.liga.golf/3581/3582?year=2025', '2': 'https://gvnrw.liga.golf/3581/3619?year=2025' },
        '2026': { '1': 'https://gvnrw.liga.golf/3844/3845?year=2026', '2': 'https://gvnrw.liga.golf/3844/3882?year=2026' },
        '2027': { '1': 'https://gvnrw.liga.golf/4009/4110?year=2027', '2': 'https://gvnrw.liga.golf/4009/4150?year=2027' },
    };
    if (officialLinks[currentYear] && officialLinks[currentYear][currentTeam]) {
        return officialLinks[currentYear][currentTeam];
    }
    return 'https://gvnrw.liga.golf/';
}

function openShareModal() {
    const modal = document.getElementById('shareModal');
    const subTitle = document.getElementById('shareModalSubtitle');
    const input = document.getElementById('shareUrlInput');
    const url = getShareUrl();
    if (subTitle) subTitle.textContent = `GC Mülheim ${currentTeam} • Saison ${currentYear}`;
    if (input) input.value = url;

    const copyBtn = document.getElementById('copyShareBtn');
    if (copyBtn) copyBtn.textContent = 'Kopieren';

    const sysBtn = document.getElementById('systemShareBtn');
    if (sysBtn) {
        const canSys = !!(navigator.share && window.isSecureContext);
        sysBtn.style.display = canSys ? 'flex' : 'none';
    }

    if (modal) {
        modal.classList.remove('hidden');
        modal.classList.add('flex');
    }
}

function closeShareModal() {
    const modal = document.getElementById('shareModal');
    if (modal) {
        modal.classList.add('hidden');
        modal.classList.remove('flex');
    }
}

function closeShareModalOnBackdrop(event) {
    if (event.target.id === 'shareModal') {
        closeShareModal();
    }
}

function copyTextToClipboard(text) {
    if (navigator.clipboard && window.isSecureContext) {
        return navigator.clipboard.writeText(text);
    }
    return new Promise((resolve, reject) => {
        try {
            const textArea = document.createElement('textarea');
            textArea.value = text;
            textArea.style.position = 'fixed';
            textArea.style.left = '-999999px';
            textArea.style.top = '-999999px';
            document.body.appendChild(textArea);
            textArea.focus();
            textArea.select();
            const successful = document.execCommand('copy');
            document.body.removeChild(textArea);
            if (successful) resolve();
            else reject(new Error('Kopieren fehlgeschlagen'));
        } catch (err) {
            reject(err);
        }
    });
}

function copyShareUrl() {
    const url = getShareUrl();
    copyTextToClipboard(url).then(() => {
        const btn = document.getElementById('copyShareBtn');
        if (btn) btn.textContent = 'Kopiert! ✓';
        showToast('Link erfolgreich kopiert!', 'link');
        setTimeout(() => {
            if (btn) btn.textContent = 'Kopieren';
        }, 2000);
    }).catch(() => {
        showToast('Kopieren fehlgeschlagen', 'alert');
    });
}

function shareViaWhatsApp() {
    const url = getShareUrl();
    const text = encodeURIComponent(`AK 50 Herren GC Mülheim ${currentTeam} (${currentYear}): ${url}`);
    window.open(`https://api.whatsapp.com/send?text=${text}`, '_blank', 'noopener,noreferrer');
}

function shareViaEmail() {
    const url = getShareUrl();
    const subject = encodeURIComponent(`AK 50 Herren Ergebnisse - GC Mülheim ${currentTeam} (${currentYear})`);
    const body = encodeURIComponent(`Hallo,

hier sind die aktuellen Ergebnisse und Spieltage der AK 50 Herren (GC Mülheim ${currentTeam}, Saison ${currentYear}):

${url}

Sportliche Grüße`);
    window.location.href = `mailto:?subject=${subject}&body=${body}`;
}

function triggerSystemShare() {
    if (navigator.share) {
        navigator.share({
            title: `AK 50 Herren - GC Mülheim ${currentTeam} (${currentYear})`,
            text: `Ergebnisse, Tabellen und Spieltage der AK 50 Herren des GC Mülheim an der Ruhr (${currentYear}):`,
            url: getShareUrl(),
        }).catch((err) => {
            if (err.name !== 'AbortError') {
                copyShareUrl();
            }
        });
    } else {
        copyShareUrl();
    }
}

function computeTeamMvpStats(teamKey, scope) {
    const years = scope === 'all'
        ? Object.keys(GVNRW_DATA).sort()
        : [String(scope)];

    const statsByPlayer = new Map();
    let countedMatchdays = 0;
    const yearsWithData = [];

    years.forEach(year => {
        const groupData = GVNRW_DATA[year]?.[teamKey];
        if (!groupData || !groupData.matchdays_details) return;

        const mdDetails = groupData.matchdays_details;
        let yearHadRound = false;

        Object.values(mdDetails).forEach(d => {
            if (!d) return;
            // Verhindere Doppelzählung, wenn ausgefallener Spieltag auf einen Nachholtermin verlinkt ist
            if (d.is_canceled && d.linked_rescheduled_day && mdDetails[d.linked_rescheduled_day]) return;
            if (d.is_canceled && !d.linked_rescheduled_day) return;

            let players = [];
            const muelheimRes = (d.team_results || []).find(r => (r.team_name || '').toLowerCase().includes('mülheim'));
            if (muelheimRes && Array.isArray(muelheimRes.players) && muelheimRes.players.length > 0) {
                players = muelheimRes.players;
            } else if (muelheimRes && d.players_by_team && Array.isArray(d.players_by_team[muelheimRes.team_name]) && d.players_by_team[muelheimRes.team_name].length > 0) {
                players = d.players_by_team[muelheimRes.team_name];
            } else if (Array.isArray(d.players) && d.players.length > 0) {
                players = d.players;
            }

            if (players.length === 0) return;

            // Streicher nach exakt derselben AK50-Regel bestimmen (vor Ausschluss von DNS/DQ/NR)
            const streicherIdx = getStreicherIndex(players);
            let matchdayHasValidScore = false;

            players.forEach((p, idx) => {
                if (!p || isNonCountingStatus(p)) return;
                const rawCr = (p.plus_cr !== undefined && p.plus_cr !== null && p.plus_cr !== '') ? p.plus_cr : p.cr_diff;
                const val = parseScoreOverCr(rawCr);
                if (val === null) return;

                matchdayHasValidScore = true;
                const fullName = (p.player_name || `${p.name || ''} ${p.familyname || ''}`)
                    .replace(/\\s+/g, ' ')
                    .trim() || 'Spieler';
                const key = fullName.toLowerCase();

                if (!statsByPlayer.has(key)) {
                    statsByPlayer.set(key, {
                        name: fullName,
                        appearances: 0,
                        sumCr: 0,
                        bestCr: Infinity,
                        countedRounds: 0,
                    });
                }

                const entry = statsByPlayer.get(key);
                entry.appearances += 1;
                entry.sumCr += val;
                if (val < entry.bestCr) entry.bestCr = val;
                if (idx !== streicherIdx) entry.countedRounds += 1;
            });

            if (matchdayHasValidScore) {
                countedMatchdays += 1;
                yearHadRound = true;
            }
        });

        if (yearHadRound) yearsWithData.push(year);
    });

    const playersList = Array.from(statsByPlayer.values()).map(p => ({
        name: p.name,
        appearances: p.appearances,
        avgCr: p.sumCr / p.appearances,
        bestCr: p.bestCr,
        countedRounds: p.countedRounds,
        countRate: Math.round((p.countedRounds / p.appearances) * 100),
    }));

    playersList.sort((a, b) => {
        const diffAvg = Math.round(a.avgCr * 1000) - Math.round(b.avgCr * 1000);
        if (diffAvg !== 0) return diffAvg;
        if (b.appearances !== a.appearances) return b.appearances - a.appearances;
        const diffBest = Math.round(a.bestCr * 1000) - Math.round(b.bestCr * 1000);
        if (diffBest !== 0) return diffBest;
        if (b.countedRounds !== a.countedRounds) return b.countedRounds - a.countedRounds;
        return a.name.localeCompare(b.name, 'de');
    });

    return {
        players: playersList,
        countedMatchdays,
        yearsWithData,
    };
}

function updateMvpScopeButtons() {
    document.querySelectorAll('#mvpScopeSelector button').forEach(b => {
        const isActive = b.dataset.scope === currentMvpScope;
        b.className = isActive
            ? 'py-1.5 text-[11px] font-bold rounded-md bg-white dark:bg-slate-800 text-blue-700 dark:text-sky-400 shadow-2xs transition-all text-center cursor-pointer'
            : 'py-1.5 text-[11px] font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white cursor-pointer';
    });
}

function switchMainTab(tabName) {
    const prevTab = currentMainTab;
    currentMainTab = (tabName === 'mvp' || tabName === 'calc') ? tabName : 'liga';
    const isLiga = currentMainTab === 'liga';
    const isMvp = currentMainTab === 'mvp';
    const isCalc = currentMainTab === 'calc';
    if (currentMainTab !== prevTab) {
        const tabLabels = { liga: 'Spieltage', mvp: 'Spieler-Ranking', calc: 'Rechner' };
        trackEvent('tab-wechsel', { tab: tabLabels[currentMainTab] || currentMainTab });
    }
    const btnLiga = document.getElementById('mainTabLiga');
    const btnMvp = document.getElementById('mainTabMvp');
    const btnCalc = document.getElementById('mainTabCalc');
    const secLiga = document.getElementById('ligaViewSection');
    const secMvp = document.getElementById('mvpViewSection');
    const secCalc = document.getElementById('calcViewSection');

    const activeCls = 'py-2 px-1.5 text-[11px] sm:text-xs font-bold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5 cursor-pointer truncate';
    const inactiveCls = 'py-2 px-1.5 text-[11px] sm:text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-all inline-flex items-center justify-center gap-1.5 cursor-pointer truncate';

    if (btnLiga) btnLiga.className = isLiga ? activeCls : inactiveCls;
    if (btnMvp) btnMvp.className = isMvp ? activeCls : inactiveCls;
    if (btnCalc) btnCalc.className = isCalc ? activeCls : inactiveCls;

    if (secLiga) secLiga.classList.toggle('hidden', !isLiga);
    if (secMvp) secMvp.classList.toggle('hidden', !isMvp);
    if (secCalc) secCalc.classList.toggle('hidden', !isCalc);

    if (isMvp) renderMvpView();
    if (isCalc) renderCalcView();
}

// =============================================================================
// 5b. Tabellen-Rechner / Was-wäre-wenn Simulator
// =============================================================================

function getCalcStateKey(year, teamKey) {
    return `${year}::${teamKey}`;
}

function pointsForRank(rank, teamCount) {
    if (!Number.isInteger(rank) || rank < 1 || rank > teamCount) return 0;
    return teamCount - rank + 1;
}

function buildCalculatorContext(groupData) {
    if (!groupData || !Array.isArray(groupData.teams) || groupData.teams.length === 0) {
        return null;
    }

    const teams = groupData.teams;
    const teamCount = teams.length;
    const mdDetails = groupData.matchdays_details || {};

    const orderedDays = Object.keys(mdDetails)
        .filter(k => {
            const d = mdDetails[k];
            if (!d) return false;
            // Verlinkte ausgefallene Tage nicht doppelt zählen
            if (d.is_canceled && d.linked_rescheduled_day && mdDetails[d.linked_rescheduled_day]) return false;
            if (d.is_canceled && !d.linked_rescheduled_day) return false;
            // Spielfreie Spieltage (z. B. 5er-Liga 1. Spieltag 2027) ausklammern
            if ((d.venue || '').toLowerCase().includes('spielfrei')) return false;
            return true;
        })
        .sort((a, b) => {
            const dateA = mdDetails[a].date || '';
            const dateB = mdDetails[b].date || '';
            if (dateA && dateB && dateA !== dateB) return dateA.localeCompare(dateB);
            const idxA = (groupData.headers || []).indexOf(a);
            const idxB = (groupData.headers || []).indexOf(b);
            if (idxA >= 0 && idxB >= 0) return idxA - idxB;
            return (parseInt(a, 10) || 0) - (parseInt(b, 10) || 0);
        });

    const playedDays = [];
    const openDays = [];

    orderedDays.forEach(dayKey => {
        const d = mdDetails[dayKey];
        const hasScores = Array.isArray(d.team_results) && d.team_results.some(
            tr => parseScoreOverCr(tr?.points) !== null || parseScoreOverCr(tr?.score) !== null
        );
        if (hasScores) playedDays.push(dayKey);
        else openDays.push(dayKey);
    });

    const isCompletedSeason = openDays.length === 0 && playedDays.length > 0;
    const simDays = isCompletedSeason ? [playedDays[playedDays.length - 1]] : openDays;

    // Bei abgeschlossener Saison: Punkte des letzten Spieltags vom Ist-Stand abziehen (Basis = vorletzter Spieltag)
    const lastDayPtsByClub = {};
    const defaultAssignments = {};

    if (isCompletedSeason) {
        const lastKey = simDays[0];
        const lastDay = mdDetails[lastKey];
        const lastAssign = {};
        const sortedTr = [...(lastDay.team_results || [])].sort((a, b) => {
            const ra = parseInt(a?.rank, 10);
            const rb = parseInt(b?.rank, 10);
            if (Number.isFinite(ra) && Number.isFinite(rb) && ra !== rb) return ra - rb;
            const pa = parseScoreOverCr(a?.points) ?? -1;
            const pb = parseScoreOverCr(b?.points) ?? -1;
            return pb - pa;
        });

        // Eindeutige Initial-Plätze 1..N vergeben
        const usedRanks = new Set();
        sortedTr.forEach((tr, idx) => {
            const club = tr.team_name;
            const pts = parseScoreOverCr(tr.points) ?? 0;
            lastDayPtsByClub[club] = pts;
            let r = parseInt(tr.rank, 10);
            if (!Number.isInteger(r) || r < 1 || r > teamCount || usedRanks.has(r)) {
                r = 1;
                while (usedRanks.has(r) && r <= teamCount) r += 1;
            }
            if (r <= teamCount) {
                usedRanks.add(r);
                lastAssign[club] = r;
            }
        });
        defaultAssignments[lastKey] = lastAssign;
    } else {
        simDays.forEach(dayKey => {
            const emptyAssign = {};
            teams.forEach(t => {
                emptyAssign[t.club] = null;
            });
            defaultAssignments[dayKey] = emptyAssign;
        });
    }

    const baseTeams = teams.map((t, idx) => {
        const realPoints = parseScoreOverCr(t.points) ?? 0;
        const avgCr = parseScoreOverCr(t.avg_cr);
        const realRankNum = parseInt(t.rank, 10);
        const realRank = Number.isFinite(realRankNum) && realRankNum > 0 ? realRankNum : (idx + 1);
        const subtract = isCompletedSeason ? (lastDayPtsByClub[t.club] ?? 0) : 0;
        const basePoints = Math.max(0, realPoints - subtract);
        return {
            club: t.club,
            realRank,
            realPoints,
            basePoints,
            avgCr,
            origIdx: idx,
        };
    });

    return {
        groupName: groupData.group_name || 'Gruppe',
        teamCount,
        isCompletedSeason,
        simDays,
        mdDetails,
        baseTeams,
        defaultAssignments,
    };
}

function getOrInitCalcAssignments(stateKey, ctx) {
    if (!calcSimState[stateKey]) {
        const clone = {};
        Object.entries(ctx.defaultAssignments).forEach(([dayKey, map]) => {
            clone[dayKey] = { ...map };
        });
        calcSimState[stateKey] = clone;
    }
    return calcSimState[stateKey];
}

function applyCalcRankChange(assignmentsForDay, clubName, newRank) {
    const updated = { ...assignmentsForDay };
    const normalizedNew = (newRank === null || newRank === '' || newRank === undefined)
        ? null
        : parseInt(newRank, 10);
    const oldRank = updated[clubName] ?? null;

    if (normalizedNew === null || !Number.isInteger(normalizedNew)) {
        updated[clubName] = null;
        return updated;
    }

    if (oldRank === normalizedNew) {
        return updated;
    }

    // Auto-Tausch bei Doppelbelegung: anderes Team mit demselben Platz übernimmt den alten Platz
    const conflictingClub = Object.keys(updated).find(
        c => c !== clubName && updated[c] === normalizedNew
    );

    updated[clubName] = normalizedNew;
    if (conflictingClub) {
        updated[conflictingClub] = oldRank;
    }

    return updated;
}

function getLeagueRules(groupName, teamCount) {
    const match = String(groupName || '').match(/Liga\\s*(\\d+)/i);
    const tier = match ? parseInt(match[1], 10) : null;
    const promotionSpots = 1;
    const promotionLabel = tier === 1 ? 'Platz 1' : 'Aufstieg';
    // GV NRW AK 50: Liga 6 ist die unterste Spielklasse (kein Abstieg); Liga 1-5 (6er-Liga) haben 2 Absteiger (Platz 5 & 6)
    let relegationSpots = 0;
    if (tier !== null && tier >= 1 && tier <= 5 && teamCount >= 6) {
        relegationSpots = 2;
    }
    return {
        tier,
        promotionSpots,
        relegationSpots,
        promotionLabel,
        safeCutoffRank: relegationSpots > 0 ? (teamCount - relegationSpots) : teamCount,
    };
}

function computeClinchAnalysis(ctx, assignments) {
    const rules = getLeagueRules(ctx.groupName, ctx.teamCount);
    const N = ctx.teamCount;

    // Prüfen, ob mindestens ein Spieltag noch unbesetzte Plätze enthält
    let openDaysRemaining = 0;
    ctx.simDays.forEach(dayKey => {
        const dayMap = assignments[dayKey] || {};
        const hasUnassigned = ctx.baseTeams.some(t => dayMap[t.club] == null);
        if (hasUnassigned) openDaysRemaining += 1;
    });

    // Im Was-wäre-wenn-Modus (abgeschlossene Saison) bei voll besetztem letzten Spieltag:
    // Rechnerische Grenzen zusätzlich auf Basis "vor dem letzten Spieltag" (basePoints) ausweisen
    const usePreFinalReference = ctx.isCompletedSeason && openDaysRemaining === 0;
    const boundsByClub = {};

    ctx.baseTeams.forEach(t => {
        if (usePreFinalReference) {
            boundsByClub[t.club] = {
                minPoints: t.basePoints + 1,
                maxPoints: t.basePoints + N,
            };
            return;
        }
        let minP = t.basePoints;
        let maxP = t.basePoints;
        ctx.simDays.forEach(dayKey => {
            const dayMap = assignments[dayKey] || {};
            const assignedRank = dayMap[t.club] ?? null;
            if (assignedRank !== null) {
                const pts = pointsForRank(assignedRank, N);
                minP += pts;
                maxP += pts;
            } else {
                const used = new Set(Object.values(dayMap).filter(v => Number.isInteger(v)));
                const freeRanks = [];
                for (let r = 1; r <= N; r++) {
                    if (!used.has(r)) freeRanks.push(r);
                }
                const bestFree = freeRanks.length > 0 ? freeRanks[0] : 1;
                const worstFree = freeRanks.length > 0 ? freeRanks[freeRanks.length - 1] : N;
                maxP += pointsForRank(bestFree, N);
                minP += pointsForRank(worstFree, N);
            }
        });
        boundsByClub[t.club] = { minPoints: minP, maxPoints: maxP };
    });

    const isMathOpen = openDaysRemaining > 0 || usePreFinalReference;
    const statusByClub = {};

    ctx.baseTeams.forEach(t => {
        const myBounds = boundsByClub[t.club];
        let canBeatOrTie = 0;
        let guaranteedAhead = 0;
        ctx.baseTeams.forEach(other => {
            if (other.club === t.club) return;
            const oBounds = boundsByClub[other.club];
            if (oBounds.maxPoints >= myBounds.minPoints) canBeatOrTie += 1;
            if (oBounds.minPoints > myBounds.maxPoints) guaranteedAhead += 1;
        });

        const bestGuaranteedRank = 1 + canBeatOrTie;
        const bestPossibleRank = 1 + guaranteedAhead;

        let badge = null;
        if (isMathOpen) {
            if (bestGuaranteedRank <= rules.promotionSpots) {
                badge = {
                    text: `${rules.promotionLabel} sicher`,
                    icon: 'lock',
                    tone: 'emerald',
                    kind: 'promotion_clinched',
                };
            } else if (rules.relegationSpots > 0 && bestPossibleRank > rules.safeCutoffRank) {
                badge = {
                    text: 'Abstieg fix',
                    icon: 'arrowDown',
                    tone: 'rose',
                    kind: 'relegation_fixed',
                };
            } else if (rules.relegationSpots > 0 && bestGuaranteedRank <= rules.safeCutoffRank) {
                badge = {
                    text: 'Klassenerhalt sicher',
                    icon: 'shield',
                    tone: 'blue',
                    kind: 'safety_clinched',
                };
            } else if (rules.relegationSpots === 0 && bestPossibleRank > rules.promotionSpots) {
                badge = {
                    text: 'Aufstieg nicht mehr möglich',
                    icon: null,
                    tone: 'slate',
                    kind: 'promotion_eliminated',
                };
            }
        }

        statusByClub[t.club] = {
            minPoints: myBounds.minPoints,
            maxPoints: myBounds.maxPoints,
            bestGuaranteedRank,
            bestPossibleRank,
            badge,
        };
    });

    return {
        rules,
        openDaysRemaining,
        usePreFinalReference,
        isMathOpen,
        statusByClub,
    };
}

function computeProjectedStandings(ctx, assignments) {
    const clinch = computeClinchAnalysis(ctx, assignments);
    const rows = ctx.baseTeams.map(t => {
        let simPoints = 0;
        ctx.simDays.forEach(dayKey => {
            const rank = assignments[dayKey]?.[t.club] ?? null;
            if (rank !== null) {
                simPoints += pointsForRank(rank, ctx.teamCount);
            }
        });
        const totalPoints = t.basePoints + simPoints;
        const cInfo = clinch.statusByClub[t.club] || { minPoints: totalPoints, maxPoints: totalPoints, badge: null };
        return {
            club: t.club,
            realRank: t.realRank,
            basePoints: t.basePoints,
            simPoints,
            totalPoints,
            minPoints: cInfo.minPoints,
            maxPoints: cInfo.maxPoints,
            clinchBadge: cInfo.badge,
            avgCr: t.avgCr,
            origIdx: t.origIdx,
        };
    });

    // Sortierung: Gesamt-Punkte absteigend, Tie-Breaker: aktueller Ø > CR aufsteigend
    rows.sort((a, b) => {
        if (b.totalPoints !== a.totalPoints) return b.totalPoints - a.totalPoints;
        const crA = a.avgCr !== null ? a.avgCr : Infinity;
        const crB = b.avgCr !== null ? b.avgCr : Infinity;
        if (crA !== crB) return crA - crB;
        if (a.realRank !== b.realRank) return a.realRank - b.realRank;
        return a.club.localeCompare(b.club, 'de');
    });

    return rows.map((r, idx) => {
        const projectedRank = idx + 1;
        // Positiver Wert = Aufstieg (z. B. von Platz 3 auf Platz 1 -> +2)
        const rankDelta = r.realRank - projectedRank;
        let finalBadge = r.clinchBadge;
        if (!clinch.isMathOpen) {
            if (projectedRank <= clinch.rules.promotionSpots) {
                finalBadge = {
                    text: `Sim. ${clinch.rules.promotionLabel}`,
                    icon: 'trophy',
                    tone: 'emerald',
                    kind: 'sim_promotion',
                };
            } else if (clinch.rules.relegationSpots > 0 && projectedRank > clinch.rules.safeCutoffRank) {
                finalBadge = {
                    text: 'Sim. Abstieg',
                    icon: 'arrowDown',
                    tone: 'rose',
                    kind: 'sim_relegation',
                };
            }
        }
        return {
            ...r,
            projectedRank,
            rankDelta,
            statusBadge: finalBadge,
            clinchMeta: clinch,
        };
    });
}

function resetCalcState() {
    const stateKey = getCalcStateKey(currentYear, currentTeam);
    delete calcSimState[stateKey];
    renderCalcView();
    showToast('Rechner auf realen Stand zurückgesetzt', 'refresh');
}

function renderCalcView() {
    const subtitleEl = document.getElementById('calcSubtitle');
    const ruleBadge = document.getElementById('calcPointsRuleBadge');
    const noticeEl = document.getElementById('calcModeNotice');
    const summaryEl = document.getElementById('calcClinchSummary');
    const tableWrap = document.getElementById('calcTableWrapper');
    const tableBody = document.getElementById('calcTableBody');
    const emptyEl = document.getElementById('calcEmptyState');
    const daysContainer = document.getElementById('calcMatchdaysContainer');

    const groupData = GVNRW_DATA[currentYear]?.[currentTeam];
    const ctx = buildCalculatorContext(groupData);

    if (!ctx || ctx.simDays.length === 0) {
        if (subtitleEl) subtitleEl.textContent = `GC Mülheim ${currentTeam} • Saison ${currentYear}`;
        if (noticeEl) noticeEl.classList.add('hidden');
        if (summaryEl) summaryEl.classList.add('hidden');
        if (tableWrap) tableWrap.classList.add('hidden');
        if (daysContainer) daysContainer.replaceChildren();
        if (emptyEl) {
            emptyEl.classList.remove('hidden');
            emptyEl.replaceChildren();
            const emptyIcon = el('div', 'flex justify-center mb-2 text-blue-700 dark:text-sky-400');
            emptyIcon.appendChild(svgIcon('calculator', 'w-7 h-7'));
            emptyEl.appendChild(emptyIcon);
            emptyEl.appendChild(el('div', 'font-bold text-slate-800 dark:text-slate-200 text-sm mb-1', 'Keine Spieltage zum Simulieren verfügbar'));
            emptyEl.appendChild(el('p', 'text-xs text-slate-500 dark:text-slate-400', `Für GC Mülheim ${currentTeam} (${currentYear}) sind keine spielbaren Termine hinterlegt.`));
        }
        return;
    }

    const stateKey = getCalcStateKey(currentYear, currentTeam);
    const assignments = getOrInitCalcAssignments(stateKey, ctx);
    const projected = computeProjectedStandings(ctx, assignments);
    const clinchMeta = projected[0]?.clinchMeta || null;

    if (subtitleEl) {
        subtitleEl.textContent = `GC Mülheim ${currentTeam} • ${ctx.groupName} (${currentYear})`;
    }
    if (ruleBadge) {
        ruleBadge.textContent = `${ctx.teamCount}er-Liga (${ctx.teamCount}–1 Pkt)`;
    }

    if (noticeEl) {
        noticeEl.replaceChildren();
        noticeEl.classList.remove('hidden');
        if (ctx.isCompletedSeason) {
            const lastDayObj = ctx.mdDetails[ctx.simDays[0]];
            const lastDayLabel = lastDayObj?.day_name || ctx.simDays[0];
            const box = el('div', 'px-2.5 py-2 rounded-lg bg-blue-50 dark:bg-blue-950/60 border border-blue-200/80 dark:border-blue-800/60 text-[11px] text-blue-900 dark:text-sky-200 flex items-start gap-2');
            box.appendChild(svgIcon('info', 'w-3.5 h-3.5 mt-0.5 text-blue-700 dark:text-sky-400 shrink-0'));
            box.appendChild(el('span', '', `Saison ${currentYear} ist bereits beendet – Was-wäre-wenn-Modus für den letzten Spieltag (${lastDayLabel}). Basis („Ist“) sind die Punkte nach dem vorletzten Spieltag.`));
            noticeEl.appendChild(box);
        } else {
            const box = el('div', 'px-2.5 py-2 rounded-lg bg-slate-50 dark:bg-slate-900/60 border border-slate-200 dark:border-slate-700 text-[11px] text-slate-600 dark:text-slate-300 flex items-start gap-2');
            box.appendChild(svgIcon('calendar', 'w-3.5 h-3.5 mt-0.5 text-blue-700 dark:text-sky-400 shrink-0'));
            box.appendChild(el('span', '', `${ctx.simDays.length} offene ${ctx.simDays.length === 1 ? 'Spieltag' : 'Spieltage'} (${ctx.teamCount} Pkt für Platz 1 … 1 Pkt für Platz ${ctx.teamCount}). Doppelte Plätze werden automatisch getauscht.`));
            noticeEl.appendChild(box);
        }
    }

    // Rechnerisch-sicher Zusammenfassung für GC Mülheim
    if (summaryEl && clinchMeta) {
        summaryEl.replaceChildren();
        const mhRow = projected.find(r => (r.club || '').toLowerCase().includes('mülheim'));
        if (mhRow) {
            const rules = clinchMeta.rules;
            const ruleHint = rules.relegationSpots > 0
                ? `${rules.promotionLabel}: Platz 1 · Klassenerhalt: Top ${rules.safeCutoffRank}`
                : `${rules.promotionLabel}: Platz 1 · kein Abstieg (${ctx.groupName})`;
            let sumText = '';
            let sumIcon = 'chart';
            let sumCls = 'px-2.5 py-2 rounded-lg text-[11px] border flex items-center gap-2 ';

            if (mhRow.statusBadge && mhRow.statusBadge.kind === 'promotion_clinched') {
                sumCls += 'bg-blue-700 dark:bg-blue-800 border-blue-700 dark:border-blue-700 text-white font-semibold';
                sumIcon = 'lock';
                sumText = `GC Mülheim ${currentTeam} hat ${rules.promotionLabel === 'Aufstieg' ? 'den Aufstieg' : 'Platz 1'} rechnerisch sicher! (Max: ${mhRow.maxPoints} Pkt)`;
            } else if (mhRow.statusBadge && mhRow.statusBadge.kind === 'safety_clinched') {
                sumCls += 'bg-blue-50 dark:bg-blue-950/50 border-blue-200 dark:border-blue-800/60 text-blue-900 dark:text-sky-200 font-semibold';
                sumIcon = 'shield';
                const prefix = clinchMeta.usePreFinalReference ? 'Vor dem letzten Spieltag: ' : '';
                sumText = `${prefix}Klassenerhalt für GC Mülheim ${currentTeam} rechnerisch sicher (Max: ${mhRow.maxPoints} Pkt · ${ruleHint}).`;
            } else if (mhRow.statusBadge && mhRow.statusBadge.kind === 'relegation_fixed') {
                sumCls += 'bg-slate-100 dark:bg-slate-900/60 border-slate-300 dark:border-slate-600 text-slate-800 dark:text-slate-200 font-semibold';
                sumIcon = 'arrowDown';
                sumText = `GC Mülheim ${currentTeam} kann die Nicht-Abstiegsplätze rechnerisch nicht mehr erreichen (Max: ${mhRow.maxPoints} Pkt).`;
            } else {
                sumCls += 'bg-slate-50 dark:bg-slate-900/50 border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300';
                sumIcon = 'chart';
                const openInfo = clinchMeta.usePreFinalReference
                    ? 'Vor letztem Spieltag'
                    : (clinchMeta.openDaysRemaining > 0 ? `${clinchMeta.openDaysRemaining} unbesetzt` : 'Alle Spieltage simuliert');
                sumText = `GC Mülheim ${currentTeam}: max. ${mhRow.maxPoints} Pkt (${openInfo}) • ${ruleHint}`;
            }

            const sumBox = el('div', sumCls);
            const iconTone = sumIcon === 'lock' ? 'w-3.5 h-3.5 text-white shrink-0' : 'w-3.5 h-3.5 text-blue-700 dark:text-sky-400 shrink-0';
            sumBox.appendChild(svgIcon(sumIcon, iconTone));
            sumBox.appendChild(el('span', '', sumText));
            summaryEl.appendChild(sumBox);
            summaryEl.classList.remove('hidden');
        } else {
            summaryEl.classList.add('hidden');
        }
    }

    // 1. Live-Vorschau der projizierten Endtabelle rendern
    if (tableWrap) tableWrap.classList.remove('hidden');
    if (emptyEl) emptyEl.classList.add('hidden');
    if (tableBody) {
        tableBody.replaceChildren();
        projected.forEach((row, idx) => {
            const isMuelheim = (row.club || '').toLowerCase().includes('mülheim');
            const rowBg = isMuelheim
                ? 'bg-blue-50/90 dark:bg-blue-950/60 font-bold border-l-4 border-blue-600'
                : (idx % 2 === 0 ? 'bg-white dark:bg-slate-800' : 'bg-slate-50/75 dark:bg-slate-800/40');

            const tr = el('tr', `${rowBg} transition-colors`);

            // Rang + Positionswechsel-Badge
            const tdRank = el('td', 'py-2 px-1.5 text-center align-middle whitespace-nowrap');
            const rankWrap = el('div', 'inline-flex items-center justify-center gap-1');
            let rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-slate-100 dark:bg-slate-700 text-slate-600 dark:text-slate-300';
            if (row.projectedRank === 1) rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-700 text-white border border-blue-700';
            else if (row.projectedRank === 2) rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 border border-blue-300 dark:border-blue-800';
            else if (row.projectedRank === 3) rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-50 text-blue-800 dark:bg-blue-950/50 dark:text-sky-300 border border-blue-200 dark:border-blue-800/60';
            rankWrap.appendChild(el('span', rankCls, String(row.projectedRank)));

            if (row.rankDelta > 0) {
                rankWrap.appendChild(el('span', 'text-[10px] font-extrabold text-blue-700 dark:text-sky-400 font-mono', `▲+${row.rankDelta}`));
            } else if (row.rankDelta < 0) {
                rankWrap.appendChild(el('span', 'text-[10px] font-bold text-slate-500 dark:text-slate-400 font-mono', `▼${row.rankDelta}`));
            }
            tdRank.appendChild(rankWrap);
            tr.appendChild(tdRank);

            // Club + Rechnerisch-sicher Badge (rechts neben dem Clubnamen)
            const tdClub = el('td', 'py-2 px-1.5 align-middle');
            const clubRow = el('div', 'flex flex-wrap items-center gap-x-1.5 gap-y-0.5');
            const clubSpan = el('span', 'text-slate-900 dark:text-slate-100 inline-flex items-center gap-1', getShortTeamName(row.club));
            clubSpan.title = row.club;
            if (isMuelheim) clubSpan.appendChild(svgIcon('flag', 'w-3 h-3 text-blue-700 dark:text-sky-400 shrink-0'));
            clubRow.appendChild(clubSpan);

            if (row.statusBadge) {
                let badgeToneCls = 'bg-slate-100 text-slate-600 dark:bg-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-600';
                if (row.statusBadge.tone === 'emerald') {
                    badgeToneCls = 'bg-blue-700 text-white dark:bg-blue-700 dark:text-white border-blue-700';
                } else if (row.statusBadge.tone === 'blue') {
                    badgeToneCls = 'bg-blue-50 text-blue-800 dark:bg-blue-950/70 dark:text-sky-300 border-blue-200 dark:border-blue-800/60';
                } else if (row.statusBadge.tone === 'rose') {
                    badgeToneCls = 'bg-slate-100 text-slate-700 dark:bg-slate-700/80 dark:text-slate-200 border-slate-300 dark:border-slate-600';
                }
                const badgeEl = el('span', `inline-flex items-center gap-1 px-1.5 py-0.2 rounded text-[9px] font-bold border whitespace-nowrap ${badgeToneCls}`);
                if (row.statusBadge.icon) {
                    badgeEl.appendChild(svgIcon(row.statusBadge.icon, 'w-2.5 h-2.5 shrink-0'));
                }
                badgeEl.appendChild(el('span', '', row.statusBadge.text));
                clubRow.appendChild(badgeEl);
            }
            tdClub.appendChild(clubRow);
            tr.appendChild(tdClub);

            // Ist
            tr.appendChild(el('td', 'py-2 px-1.5 text-right font-mono text-slate-600 dark:text-slate-300 align-middle whitespace-nowrap', String(row.basePoints)));

            // + Sim
            const simText = row.simPoints > 0 ? `+${row.simPoints}` : '0';
            const simCls = row.simPoints > 0
                ? 'py-2 px-1.5 text-right font-mono font-semibold text-blue-700 dark:text-sky-400 align-middle whitespace-nowrap'
                : 'py-2 px-1.5 text-right font-mono text-slate-400 dark:text-slate-500 align-middle whitespace-nowrap';
            tr.appendChild(el('td', simCls, simText));

            // Gesamt
            tr.appendChild(el('td', 'py-2 px-1.5 text-right font-mono font-extrabold text-slate-900 dark:text-white align-middle whitespace-nowrap text-xs sm:text-sm', String(row.totalPoints)));

            // Max. erreichbar
            const tdMax = el('td', 'py-2 px-1.5 text-right font-mono text-[11px] text-slate-500 dark:text-slate-400 align-middle whitespace-nowrap', String(row.maxPoints));
            tdMax.title = `Spanne: ${row.minPoints}–${row.maxPoints} Punkte`;
            tr.appendChild(tdMax);

            tableBody.appendChild(tr);
        });
    }

    // 2. Spieltags-Dropdowns mit Auto-Tausch rendern
    if (!daysContainer) return;
    daysContainer.replaceChildren();

    ctx.simDays.forEach(dayKey => {
        const d = ctx.mdDetails[dayKey];
        const dayAssign = assignments[dayKey] || {};

        const card = el('div', 'bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden shadow-2xs');

        const header = el('div', 'px-3 py-2 bg-slate-50 dark:bg-slate-900/60 border-b border-slate-200 dark:border-slate-700 flex items-center justify-between gap-2');
        const headLeft = el('div', 'min-w-0');
        const titleLine = el('div', 'flex items-center gap-1.5 flex-wrap');
        titleLine.appendChild(el('span', 'text-xs font-extrabold text-slate-900 dark:text-white', d?.day_name || dayKey));
        if (d?.date) {
            titleLine.appendChild(el('span', 'text-[10px] font-mono text-slate-500 dark:text-slate-400 bg-slate-200/70 dark:bg-slate-800 px-1.5 py-0.2 rounded', d.date));
        }
        headLeft.appendChild(titleLine);
        if (d?.venue) {
            headLeft.appendChild(el('div', 'text-[11px] text-slate-500 dark:text-slate-400 truncate mt-0.5', d.venue));
        }
        header.appendChild(headLeft);

        if (!ctx.isCompletedSeason) {
            const anyUnset = ctx.baseTeams.some(t => dayAssign[t.club] == null);
            const fillBtn = el('button', 'shrink-0 text-[10px] font-semibold px-2 py-1 rounded-md bg-white dark:bg-slate-700 text-blue-700 dark:text-sky-400 border border-slate-200 dark:border-slate-600 hover:bg-blue-50 dark:hover:bg-slate-600 transition-colors cursor-pointer', anyUnset ? '1–' + ctx.teamCount + ' füllen' : 'Leeren');
            fillBtn.type = 'button';
            fillBtn.addEventListener('click', () => {
                const next = { ...dayAssign };
                if (anyUnset) {
                    const used = new Set(Object.values(next).filter(v => Number.isInteger(v)));
                    let nextFree = 1;
                    ctx.baseTeams.forEach(t => {
                        if (next[t.club] == null) {
                            while (used.has(nextFree) && nextFree <= ctx.teamCount) nextFree += 1;
                            if (nextFree <= ctx.teamCount) {
                                next[t.club] = nextFree;
                                used.add(nextFree);
                            }
                        }
                    });
                } else {
                    ctx.baseTeams.forEach(t => {
                        next[t.club] = null;
                    });
                }
                assignments[dayKey] = next;
                renderCalcView();
            });
            header.appendChild(fillBtn);
        }
        card.appendChild(header);

        const body = el('div', 'divide-y divide-slate-100 dark:divide-slate-700/60');
        ctx.baseTeams.forEach(t => {
            const isMuelheim = (t.club || '').toLowerCase().includes('mülheim');
            const currentVal = dayAssign[t.club] ?? null;

            const row = el('div', `px-3 py-2 flex items-center justify-between gap-2 ${isMuelheim ? 'bg-blue-50/70 dark:bg-blue-950/40' : ''}`);
            const label = el('div', `text-xs truncate min-w-0 flex items-center gap-1 ${isMuelheim ? 'font-bold text-blue-800 dark:text-sky-300' : 'font-medium text-slate-800 dark:text-slate-200'}`);
            label.appendChild(el('span', 'truncate', getShortTeamName(t.club)));
            label.title = t.club;
            if (isMuelheim) label.appendChild(svgIcon('flag', 'w-3 h-3 text-blue-700 dark:text-sky-400 shrink-0'));
            row.appendChild(label);

            const select = el('select', 'shrink-0 min-h-[36px] text-xs font-semibold rounded-lg border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-900 text-slate-900 dark:text-slate-100 px-2.5 py-1.5 focus:outline-none focus:ring-2 focus:ring-blue-600 cursor-pointer');
            select.setAttribute('aria-label', `Platzierung ${t.club} am ${d?.day_name || dayKey}`);

            if (!ctx.isCompletedSeason) {
                const emptyOpt = el('option', '', '– (0 Pkt)');
                emptyOpt.value = '';
                if (currentVal === null) emptyOpt.selected = true;
                select.appendChild(emptyOpt);
            }

            for (let r = 1; r <= ctx.teamCount; r++) {
                const pts = pointsForRank(r, ctx.teamCount);
                const opt = el('option', '', `Platz ${r} (+${pts} Pkt)`);
                opt.value = String(r);
                if (currentVal === r) opt.selected = true;
                select.appendChild(opt);
            }

            select.addEventListener('change', (e) => {
                const val = e.target.value === '' ? null : parseInt(e.target.value, 10);
                assignments[dayKey] = applyCalcRankChange(assignments[dayKey] || {}, t.club, val);
                renderCalcView();
            });

            row.appendChild(select);
            body.appendChild(row);
        });

        card.appendChild(body);
        daysContainer.appendChild(card);
    });
}

function setMvpScope(scope) {
    const safeScope = sanitizeMvpScope(scope, currentYear);
    const prevScope = currentMvpScope;
    currentMvpScope = safeScope;
    if (safeScope !== prevScope) {
        trackEvent('saison-wechsel', { saison: safeScope === 'all' ? 'All-Time' : String(safeScope) });
    }
    if (safeScope !== 'all') {
        setYear(safeScope, false);
    }
    updateMvpScopeButtons();
    renderView();
}

function renderMvpView() {
    const subtitleEl = document.getElementById('mvpSubtitle');
    const badgeEl = document.getElementById('mvpMatchdaysBadge');
    const checkbox = document.getElementById('mvpMinAppsCheckbox');
    const hintEl = document.getElementById('mvpFilterHint');
    const tableWrap = document.getElementById('mvpTableWrapper');
    const tableBody = document.getElementById('mvpTableBody');
    const emptyEl = document.getElementById('mvpEmptyState');

    updateMvpScopeButtons();

    const stats = computeTeamMvpStats(currentTeam, currentMvpScope);
    const scopeLabel = currentMvpScope === 'all'
        ? (stats.yearsWithData.length > 0
            ? `All-Time (${stats.yearsWithData[0]}–${stats.yearsWithData[stats.yearsWithData.length - 1]})`
            : 'All-Time')
        : `Saison ${currentMvpScope}`;

    if (subtitleEl) subtitleEl.textContent = `GC Mülheim ${currentTeam} • ${scopeLabel}`;
    if (badgeEl) {
        badgeEl.textContent = `${stats.countedMatchdays} ${stats.countedMatchdays === 1 ? 'Spieltag' : 'Spieltage'}`;
    }

    const hasMultiApp = stats.players.some(p => p.appearances >= 2);
    const effectiveMinApps = hasMultiApp && mvpMinAppsPref;
    const filtered = effectiveMinApps
        ? stats.players.filter(p => p.appearances >= 2)
        : stats.players;

    if (checkbox) {
        checkbox.disabled = !hasMultiApp;
        checkbox.checked = effectiveMinApps;
    }
    if (hintEl) {
        if (stats.players.length === 0) {
            hintEl.textContent = '';
        } else if (!hasMultiApp) {
            hintEl.textContent = 'ab 2. Spieltag aktiv';
        } else if (effectiveMinApps) {
            const hiddenCount = stats.players.length - filtered.length;
            hintEl.textContent = hiddenCount > 0
                ? `${filtered.length} von ${stats.players.length} Spielern`
                : `${filtered.length} Spieler`;
        } else {
            hintEl.textContent = `Alle ${stats.players.length} Spieler`;
        }
    }

    if (!tableBody || !tableWrap || !emptyEl) return;

    if (filtered.length === 0) {
        tableWrap.classList.add('hidden');
        emptyEl.classList.remove('hidden');
        emptyEl.replaceChildren();
        const mvpEmptyIcon = el('div', 'flex justify-center mb-2 text-blue-700 dark:text-sky-400');
        mvpEmptyIcon.appendChild(svgIcon('flag', 'w-7 h-7'));
        emptyEl.appendChild(mvpEmptyIcon);
        emptyEl.appendChild(el('div', 'font-bold text-slate-800 dark:text-slate-200 text-sm mb-1', `Noch keine Spieler-Scores für ${scopeLabel}`));
        emptyEl.appendChild(el('p', 'text-xs text-slate-500 dark:text-slate-400 max-w-xs mx-auto', `Für GC Mülheim ${currentTeam} liegen im gewählten Zeitraum noch keine gewerteten Runden vor.`));
        if (currentMvpScope !== 'all') {
            const allBtn = el('button', 'mt-3 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-bold bg-blue-700 hover:bg-blue-800 text-white shadow-xs transition-all cursor-pointer');
            allBtn.type = 'button';
            allBtn.appendChild(svgIcon('star', 'w-3.5 h-3.5 shrink-0'));
            allBtn.appendChild(el('span', '', 'All-Time Ranking anzeigen'));
            allBtn.addEventListener('click', () => setMvpScope('all'));
            emptyEl.appendChild(allBtn);
        }
        return;
    }

    tableWrap.classList.remove('hidden');
    emptyEl.classList.add('hidden');
    tableBody.replaceChildren();

    filtered.forEach((p, idx) => {
        const rank = idx + 1;
        let rowBg = idx % 2 === 0 ? 'bg-white dark:bg-slate-800' : 'bg-slate-50/75 dark:bg-slate-800/40';
        if (rank === 1) rowBg = 'bg-blue-50/85 dark:bg-blue-950/50 border-l-4 border-blue-600';
        else if (rank === 2) rowBg = 'bg-blue-50/40 dark:bg-blue-950/25';
        else if (rank === 3) rowBg = 'bg-slate-50/90 dark:bg-slate-800/70';

        const tr = el('tr', `${rowBg} transition-colors`);

        // Rang-Kreis (einheitlich im Blau-Weiß-Stil)
        const tdRank = el('td', 'py-2 px-2 text-center align-middle whitespace-nowrap');
        let rankBadgeCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-slate-100 dark:bg-slate-700 text-slate-600 dark:text-slate-300';
        if (rank === 1) rankBadgeCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-700 text-white border border-blue-700';
        else if (rank === 2) rankBadgeCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 border border-blue-300 dark:border-blue-800';
        else if (rank === 3) rankBadgeCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-50 text-blue-800 dark:bg-blue-950/50 dark:text-sky-300 border border-blue-200 dark:border-blue-800/60';
        tdRank.appendChild(el('span', rankBadgeCls, String(rank)));
        tr.appendChild(tdRank);

        // Spielername
        const tdName = el('td', 'py-2 px-2 align-middle whitespace-nowrap');
        tdName.appendChild(el('span', rank <= 3 ? 'font-bold text-slate-900 dark:text-white' : 'font-medium text-slate-800 dark:text-slate-100', p.name));
        tr.appendChild(tdName);

        // Einsätze
        tr.appendChild(el('td', 'py-2 px-1.5 text-center font-mono text-slate-600 dark:text-slate-300 align-middle whitespace-nowrap', String(p.appearances)));

        // Ø > CR
        tr.appendChild(el('td', 'py-2 px-2 text-right font-mono font-extrabold text-blue-700 dark:text-sky-400 align-middle whitespace-nowrap', formatSignedCr(p.avgCr)));

        // Bestwert
        tr.appendChild(el('td', 'py-2 px-2 text-right font-mono text-slate-600 dark:text-slate-300 align-middle whitespace-nowrap', formatSignedCr(p.bestCr)));

        // Wertung (Konstanz)
        const tdRate = el('td', 'py-2 px-2 text-right align-middle whitespace-nowrap');
        const rateWrap = el('div', 'inline-flex items-center justify-end gap-1');
        rateWrap.appendChild(el('span', 'font-mono font-semibold text-slate-800 dark:text-slate-200', `${p.countedRounds}/${p.appearances}`));
        const pctCls = p.countRate >= 80
            ? 'text-[10px] px-1.5 py-0.2 rounded bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 font-semibold font-mono'
            : 'text-[10px] px-1.5 py-0.2 rounded bg-slate-100 text-slate-600 dark:bg-slate-700 dark:text-slate-300 font-medium font-mono';
        rateWrap.appendChild(el('span', pctCls, `${p.countRate}%`));
        tdRate.appendChild(rateWrap);
        tr.appendChild(tdRate);

        tableBody.appendChild(tr);
    });
}

function formatGermanDateWithWeekday(isoDate) {
    if (!isoDate || !/^\\d{4}-\\d{2}-\\d{2}$/.test(String(isoDate).trim())) return isoDate || '';
    const [y, m, d] = String(isoDate).trim().split('-').map(Number);
    const dt = new Date(y, m - 1, d);
    const weekdays = ['So.', 'Mo.', 'Di.', 'Mi.', 'Do.', 'Fr.', 'Sa.'];
    const wd = weekdays[dt.getDay()] || '';
    const dd = String(d).padStart(2, '0');
    const mm = String(m).padStart(2, '0');
    return `${wd}, ${dd}.${mm}.${y}`;
}

function isHomeVenueMuelheim(venue) {
    const v = (venue || '').toLowerCase();
    return v.includes('mülheim') && !v.includes('raffelberg');
}

function getPlayableMatchdaysForCalendar(groupData) {
    if (!groupData || !groupData.matchdays_details) return [];
    const mdDetails = groupData.matchdays_details;
    return Object.entries(mdDetails)
        .filter(([, d]) => {
            if (!d || !d.date || !/^\\d{4}-\\d{2}-\\d{2}$/.test(String(d.date).trim())) return false;
            if (d.is_canceled && d.linked_rescheduled_day && mdDetails[d.linked_rescheduled_day]) return false;
            if (d.is_canceled && !d.linked_rescheduled_day) return false;
            if ((d.venue || '').toLowerCase().includes('spielfrei')) return false;
            return true;
        })
        .sort((a, b) => String(a[1].date).localeCompare(String(b[1].date)))
        .map(([dayKey, d]) => ({ dayKey, detail: d }));
}

function getNextUpcomingMatchday(groupData, referenceDate = new Date()) {
    const playable = getPlayableMatchdaysForCalendar(groupData);
    if (playable.length === 0) return null;

    const todayStart = new Date(
        referenceDate.getFullYear(),
        referenceDate.getMonth(),
        referenceDate.getDate()
    );

    for (const item of playable) {
        const d = item.detail;
        const hasScores = Array.isArray(d.team_results) && d.team_results.some(
            tr => parseScoreOverCr(tr?.points) !== null || parseScoreOverCr(tr?.score) !== null
        );
        if (hasScores) continue;

        const [y, m, day] = String(d.date).trim().split('-').map(Number);
        const matchDate = new Date(y, m - 1, day);
        const diffDays = Math.round((matchDate.getTime() - todayStart.getTime()) / 86400000);
        if (diffDays >= 0) {
            return {
                dayKey: item.dayKey,
                detail: d,
                diffDays,
                totalPlayable: playable.length,
            };
        }
    }
    return null;
}

function escapeIcsText(text) {
    return String(text || '')
        .replace(/\\\\/g, '\\\\\\\\')
        .replace(/\\r?\\n/g, '\\\\n')
        .replace(/;/g, '\\\\;')
        .replace(/,/g, '\\\\,');
}

function formatIcsDateParts(isoDate, addDays = 0) {
    const [y, m, d] = String(isoDate).trim().split('-').map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d + addDays));
    const yy = String(dt.getUTCFullYear()).padStart(4, '0');
    const mm = String(dt.getUTCMonth() + 1).padStart(2, '0');
    const dd = String(dt.getUTCDate()).padStart(2, '0');
    return `${yy}${mm}${dd}`;
}

function buildSeasonIcs(year, teamKey, groupData, nowDate = new Date()) {
    const playable = getPlayableMatchdaysForCalendar(groupData);
    if (playable.length === 0) return null;

    const groupName = groupData?.group_name || 'AK 50';
    const dtStamp = nowDate.toISOString().replace(/[-:]/g, '').replace(/\\.\\d{3}Z$/, 'Z');
    const lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//GC Muelheim AK 50//GV NRW Spielplan//DE',
        'CALSCALE:GREGORIAN',
        'METHOD:PUBLISH',
        `X-WR-CALNAME:${escapeIcsText(`AK 50 GC Mülheim ${teamKey} (${year})`)}`,
        'X-WR-TIMEZONE:Europe/Berlin',
    ];

    playable.forEach((item, idx) => {
        const d = item.detail;
        const isHome = isHomeVenueMuelheim(d.venue);
        const summary = `⛳ AK 50 GC Mülheim ${teamKey} – ${d.day_name}${isHome ? ' (Heimspiel)' : ''}`;
        const location = String(d.venue || '').replace(/^im\\s+/i, '').trim();
        const desc = [
            `NRW-Mannschaftsmeisterschaft Herren AK 50 (${groupName}, Saison ${year})`,
            d.venue ? `Austragungsort: ${d.venue}` : '',
            `Live-Ergebnisse: https://dirkono.github.io/ak50-muelheim/?year=${year}&team=${teamKey}`,
        ].filter(Boolean).join('\\n');

        lines.push(
            'BEGIN:VEVENT',
            `UID:ak50-muelheim-${teamKey}-${year}-md${idx + 1}@dirkono.github.io`,
            `DTSTAMP:${dtStamp}`,
            `DTSTART;VALUE=DATE:${formatIcsDateParts(d.date, 0)}`,
            `DTEND;VALUE=DATE:${formatIcsDateParts(d.date, 1)}`,
            `SUMMARY:${escapeIcsText(summary)}`,
            ...(location ? [`LOCATION:${escapeIcsText(location)}`] : []),
            `DESCRIPTION:${escapeIcsText(desc)}`,
            'END:VEVENT'
        );
    });

    lines.push('END:VCALENDAR', '');
    return {
        content: lines.join('\\r\\n'),
        count: playable.length,
        filename: `AK50-GC-Muelheim-${teamKey}-Spielplan-${year}.ics`,
    };
}

function downloadSeasonCalendar() {
    const groupData = GVNRW_DATA[currentYear]?.[currentTeam];
    const ics = buildSeasonIcs(currentYear, currentTeam, groupData);
    if (!ics) {
        showToast('Keine Spieltagstermine für den Export gefunden', 'alert');
        return;
    }

    try {
        const blob = new Blob([ics.content], { type: 'text/calendar;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = ics.filename;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showToast(`Spielplan (${ics.count} Spieltage) als .ics gespeichert!`, 'calendar');
        trackEvent('kalender-export', { saison: String(currentYear), team: `GC Mülheim ${currentTeam}` });
    } catch (err) {
        console.error('[App] Fehler beim Kalender-Export:', err);
        showToast('Kalender-Export fehlgeschlagen', 'alert');
    }
}

function renderNextMatchdayBanner(groupData) {
    const container = document.getElementById('nextMatchdayBanner');
    if (!container) return;

    const upcoming = getNextUpcomingMatchday(groupData);
    container.replaceChildren();
    if (!upcoming) {
        container.classList.add('hidden');
        return;
    }

    const d = upcoming.detail;
    const isHome = isHomeVenueMuelheim(d.venue);
    let countdownText = `in ${upcoming.diffDays} Tagen`;
    if (upcoming.diffDays === 0) countdownText = 'heute!';
    else if (upcoming.diffDays === 1) countdownText = 'morgen!';

    const card = el('div', 'bg-blue-50/90 dark:bg-blue-950/50 rounded-xl p-3 border border-blue-200/80 dark:border-blue-800/60 shadow-2xs');
    const topRow = el('div', 'flex items-center justify-between gap-2 flex-wrap mb-1.5');

    const badges = el('div', 'flex items-center gap-1.5 flex-wrap');
    const nextLbl = el('span', 'inline-flex items-center gap-1 text-[10px] font-extrabold uppercase tracking-wider text-blue-800 dark:text-sky-300');
    nextLbl.appendChild(svgIcon('calendar', 'w-3 h-3 shrink-0'));
    nextLbl.appendChild(el('span', '', 'Nächster Spieltag'));
    badges.appendChild(nextLbl);
    badges.appendChild(el('span', 'px-2 py-0.5 rounded-full text-[10px] font-extrabold bg-blue-700 text-white shadow-2xs', countdownText));
    if (isHome) {
        const homeBadge = el('span', 'inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold bg-white dark:bg-slate-800 text-blue-800 dark:text-sky-300 border border-blue-200 dark:border-blue-700');
        homeBadge.appendChild(svgIcon('home', 'w-3 h-3 shrink-0'));
        homeBadge.appendChild(el('span', '', 'Heimspiel'));
        badges.appendChild(homeBadge);
    }
    topRow.appendChild(badges);

    const exportBtn = el('button', 'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] font-bold bg-white hover:bg-blue-100/80 dark:bg-slate-800 dark:hover:bg-slate-700 text-blue-700 dark:text-sky-300 border border-blue-200 dark:border-blue-700 shadow-2xs active:scale-95 transition-all cursor-pointer shrink-0');
    exportBtn.id = 'exportCalendarBtn';
    exportBtn.type = 'button';
    exportBtn.appendChild(svgIcon('calendar', 'w-3.5 h-3.5 shrink-0'));
    exportBtn.appendChild(el('span', '', 'Kalender (.ics)'));
    exportBtn.title = `Alle ${upcoming.totalPlayable} Spieltage ${currentYear} als .ics-Datei herunterladen`;
    exportBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        downloadSeasonCalendar();
    });
    topRow.appendChild(exportBtn);
    card.appendChild(topRow);

    const infoBtn = el('div', 'cursor-pointer group');
    infoBtn.addEventListener('click', () => openMatchdayModal(upcoming.dayKey));
    const dateLine = el('div', 'text-xs sm:text-sm font-bold text-slate-900 dark:text-white group-hover:text-blue-700 dark:group-hover:text-sky-300 transition-colors', `${d.day_name} • ${formatGermanDateWithWeekday(d.date)}`);
    infoBtn.appendChild(dateLine);
    if (d.venue) {
        infoBtn.appendChild(el('div', 'text-[11px] text-slate-600 dark:text-slate-300 truncate mt-0.5', d.venue));
    }
    card.appendChild(infoBtn);

    container.appendChild(card);
    container.classList.remove('hidden');
}

function setYear(year, render = true) {
    const safeYear = sanitizeYearParam(year, currentYear);
    const prevYear = currentYear;
    currentYear = safeYear;
    currentMvpScope = safeYear;
    localStorage.setItem('gvnrw_year', safeYear);
    document.querySelectorAll('#yearSelector button').forEach(b => {
        const isActive = b.dataset.year === safeYear;
        b.className = isActive
            ? 'py-1.5 text-xs font-semibold rounded-md bg-white dark:bg-slate-800 text-blue-700 dark:text-sky-400 shadow-2xs font-bold transition-all text-center'
            : 'py-1.5 text-xs font-semibold rounded-md text-slate-600 dark:text-slate-300 transition-all text-center hover:text-slate-900 dark:hover:text-white';
    });
    updateMvpScopeButtons();
    if (render && safeYear !== prevYear) {
        trackEvent('saison-wechsel', { saison: String(safeYear) });
    }
    if (render) renderView();
}

function setTeam(team, render = true) {
    const safeTeam = sanitizeTeamParam(team, currentTeam);
    const prevTeam = currentTeam;
    currentTeam = safeTeam;
    localStorage.setItem('gvnrw_team', safeTeam);
    document.querySelectorAll('#teamSelector button').forEach(b => {
        const isActive = b.dataset.team === safeTeam;
        b.className = isActive
            ? 'py-1.5 px-2.5 text-xs rounded-md bg-white dark:bg-slate-800 text-blue-700 dark:text-sky-400 shadow-2xs font-bold transition-all flex items-center justify-center gap-1.5'
            : 'py-1.5 px-2.5 text-xs rounded-md text-slate-600 dark:text-slate-300 font-semibold transition-all flex items-center justify-center gap-1.5 hover:text-slate-900 dark:hover:text-white';
    });
    if (render && safeTeam !== prevTeam) {
        trackEvent('team-wechsel', { team: `GC Mülheim ${safeTeam}` });
    }
    if (render) renderView();
}

function toggleClubMatchdays(idx) {
    const elId = document.getElementById(`clubMatchdays-${idx}`);
    const arrow = document.getElementById(`clubArrow-${idx}`);
    if (!elId) return;
    const isHidden = elId.classList.contains('hidden');
    elId.classList.toggle('hidden', !isHidden);
    if (arrow) arrow.textContent = isHidden ? '▴' : '▾';
}

function toggleAllTableMatchdays() {
    allTableExpanded = !allTableExpanded;
    document.querySelectorAll('[id^="clubMatchdays-"]').forEach(elem => {
        elem.classList.toggle('hidden', !allTableExpanded);
    });
    document.querySelectorAll('[id^="clubArrow-"]').forEach(arrow => {
        arrow.textContent = allTableExpanded ? '▴' : '▾';
    });
    const btn = document.getElementById('toggleAllBtn');
    if (btn) {
        btn.replaceChildren();
        btn.appendChild(el('span', '', allTableExpanded ? 'Verbergen ' : 'Spieltage '));
        btn.appendChild(el('span', '', allTableExpanded ? '▴' : '▾'));
    }
}

// 4c. Gegner-Scouting aus historischen Daten (2024–2026+)
// Einmalig aus dem offiziellen GV-NRW-2026-Archiv erfasste Vorjahresdaten für neue 2027-Ligagegner
// (hält den regulären Scraper schlank; live 2027-Ergebnisse werden automatisch ergänzt)
const EXTERNAL_SCOUTING_2026 = {
    'hösel 1': {
        clubName: 'Hösel 1',
        groupName: 'Liga 1.B',
        year: '2026',
        rank: '4',
        points: 6,
        avgCr: 38.6,
        avgHcp: 3.6,
        hcpRounds: 23,
        topPlayers: [
            { name: 'Werner Bellgardt', avgCr: 7.0, rounds: 4 },
            { name: 'Christian Niesing', avgCr: 7.2, rounds: 4 },
            { name: 'Felix Duden', avgCr: 7.2, rounds: 4 },
        ],
    },
    'royal st. barbara´s 1': {
        clubName: 'Royal St. Barbara´s 1',
        groupName: 'Liga 1.A',
        year: '2026',
        rank: '4',
        points: 6,
        avgCr: 49.5,
        avgHcp: 3.7,
        hcpRounds: 24,
        topPlayers: [
            { name: 'Nigel Brennan', avgCr: 7.0, rounds: 4 },
            { name: 'Thorsten Bonde', avgCr: 8.4, rounds: 4 },
            { name: 'Olav Neveling', avgCr: 9.9, rounds: 4 },
        ],
    },
    'lippstadt 1': {
        clubName: 'Lippstadt 1',
        groupName: 'Liga 3.A',
        year: '2026',
        rank: '1',
        points: 29,
        avgCr: 71.7,
        avgHcp: 8.4,
        hcpRounds: 36,
        topPlayers: [
            { name: 'Andreas Ulrich', avgCr: 11.2, rounds: 5 },
            { name: 'Sascha Mannheims', avgCr: 11.9, rounds: 6 },
            { name: 'Ralf Sültrop', avgCr: 12.0, rounds: 4 },
        ],
    },
    'niederrh. gc duisburg': {
        clubName: 'Niederrh. GC Duisburg',
        groupName: 'Liga 5.I',
        year: '2026',
        rank: '6',
        points: 4,
        avgCr: 138.5,
        avgHcp: 17.2,
        hcpRounds: 28,
        topPlayers: [
            { name: 'Max Knappertsbusch', avgCr: 21.1, rounds: 3 },
            { name: 'Martin Schroeder-Finckh', avgCr: 23.0, rounds: 5 },
            { name: 'Kasper Thormod Nielsen', avgCr: 24.2, rounds: 2 },
        ],
    },
    'duvenhof 2': {
        clubName: 'Duvenhof 2',
        groupName: 'Liga 5.K',
        year: '2026',
        rank: '6',
        points: 14,
        avgCr: 104.3,
        avgHcp: 13.1,
        hcpRounds: 36,
        topPlayers: [
            { name: 'Norbert Spicker', avgCr: 15.1, rounds: 2 },
            { name: 'Kurt Dewitz', avgCr: 18.9, rounds: 2 },
            { name: 'Ralf Schroers', avgCr: 19.1, rounds: 4 },
        ],
    },
    'essen-heidhausen 3': {
        clubName: 'Essen-Heidhausen 3',
        groupName: 'Liga 6.I',
        year: '2026',
        rank: '4',
        points: 12,
        avgCr: 138.4,
        avgHcp: 19.2,
        hcpRounds: 30,
        topPlayers: [
            { name: 'Torsten Marheineke', avgCr: 22.1, rounds: 4 },
            { name: 'Jörg Zinn', avgCr: 27.9, rounds: 4 },
            { name: 'Dirk Hottenrott', avgCr: 28.3, rounds: 4 },
        ],
    },
    'srs enterprise 2 (vormals mh-raffelberg)': {
        clubName: 'SRS Enterprise 2 (vormals MH-Raffelberg)',
        groupName: 'Liga 6.I',
        year: '2026',
        rank: '5',
        points: 10,
        avgCr: 162.8,
        avgHcp: 18.9,
        hcpRounds: 30,
        topPlayers: [
            { name: 'Sven Sonnenschein', avgCr: 27.6, rounds: 4 },
            { name: 'Axel Höser', avgCr: 30.8, rounds: 2 },
            { name: 'Michael Heckmann', avgCr: 31.8, rounds: 2 },
        ],
    },
};

function normalizeClubName(name) {
    return String(name || '')
        .trim()
        .toLowerCase()
        .replace(/['’`]/g, '´')
        .replace(/\\s+/g, ' ');
}

function getClubBaseName(name) {
    return getShortTeamName(String(name || ''))
        .replace(/\\([^)]*\\)/g, '')
        .replace(/\\s+\\d+\\s*$/, '')
        .trim()
        .toLowerCase()
        .replace(/\\s+/g, ' ');
}

function isValidScoutingPlayerRound(p) {
    if (!p || isNonCountingStatus(p)) return false;
    const rawBrutto = String(p.erg_brutto ?? '').trim().toUpperCase();
    if (rawBrutto === 'NA' || rawBrutto === 'NR' || rawBrutto === 'DQ' || rawBrutto === 'DNS' || rawBrutto === 'WD' || rawBrutto === '0') {
        return false;
    }
    if (rawBrutto) {
        const bruttoNum = parseInt(rawBrutto, 10);
        if (Number.isFinite(bruttoNum) && bruttoNum < 55) return false;
    }
    const rawCr = (p.plus_cr !== undefined && p.plus_cr !== null && p.plus_cr !== '') ? p.plus_cr : p.cr_diff;
    const val = parseScoreOverCr(rawCr);
    if (val === null || val < -10) return false;
    return true;
}

function collectHistoricalClubProfiles() {
    const byExact = new Map();

    const getOrCreate = (clubName) => {
        const key = normalizeClubName(clubName);
        if (!byExact.has(key)) {
            byExact.set(key, {
                clubName: String(clubName || '').trim(),
                normKey: key,
                baseKey: getClubBaseName(clubName),
                seasons: [],
                hcpSum: 0,
                hcpCount: 0,
                playersMap: new Map(),
            });
        }
        return byExact.get(key);
    };

    const years = Object.keys(GVNRW_DATA).sort();
    years.forEach(yr => {
        const yearObj = GVNRW_DATA[yr] || {};
        Object.keys(yearObj).forEach(tk => {
            const grp = yearObj[tk];
            if (!grp || !Array.isArray(grp.teams)) return;

            grp.teams.forEach(t => {
                const avgCr = parseScoreOverCr(t.avg_cr);
                const pts = parseScoreOverCr(t.points);
                if (avgCr === null && pts === null) return;
                const prof = getOrCreate(t.club);
                const alreadyHasSeason = prof.seasons.some(s => s.year === yr && s.groupName === (grp.group_name || ''));
                if (!alreadyHasSeason) {
                    prof.seasons.push({
                        year: yr,
                        groupName: grp.group_name || '',
                        rank: t.rank || '-',
                        points: pts,
                        avgCr,
                    });
                }
            });

            const mds = grp.matchdays_details || {};
            Object.values(mds).forEach(d => {
                if (!d) return;
                if (d.is_canceled && d.linked_rescheduled_day && mds[d.linked_rescheduled_day]) return;
                if (d.is_canceled && !d.linked_rescheduled_day) return;

                const pbt = d.players_by_team || {};
                Object.entries(pbt).forEach(([cname, plist]) => {
                    if (!Array.isArray(plist) || plist.length === 0) return;
                    const prof = getOrCreate(cname);
                    plist.forEach(p => {
                        if (!p) return;
                        const hcpNum = parseScoreOverCr(p.hcp);
                        if (hcpNum !== null && hcpNum >= -10 && hcpNum <= 54) {
                            prof.hcpSum += hcpNum;
                            prof.hcpCount += 1;
                        }
                        if (!isValidScoutingPlayerRound(p)) return;
                        const rawCr = (p.plus_cr !== undefined && p.plus_cr !== null && p.plus_cr !== '') ? p.plus_cr : p.cr_diff;
                        const crVal = parseScoreOverCr(rawCr);
                        const fullName = (p.player_name || `${p.name || ''} ${p.familyname || ''}`)
                            .replace(/\\s+/g, ' ')
                            .trim();
                        if (!fullName) return;
                        const pKey = fullName.toLowerCase();
                        let pEntry = prof.playersMap.get(pKey);
                        if (!pEntry) {
                            pEntry = { name: fullName, sum: 0, count: 0, best: Infinity };
                            prof.playersMap.set(pKey, pEntry);
                        }
                        pEntry.sum += crVal;
                        pEntry.count += 1;
                        if (crVal < pEntry.best) pEntry.best = crVal;
                    });
                });
            });
        });
    });

    const finalize = (prof) => {
        const sortedSeasons = [...prof.seasons].sort((a, b) => a.year.localeCompare(b.year));
        const crVals = sortedSeasons.map(s => s.avgCr).filter(v => v !== null);
        const avgCr = crVals.length > 0 ? crVals.reduce((a, b) => a + b, 0) / crVals.length : null;
        const avgHcp = prof.hcpCount > 0 ? prof.hcpSum / prof.hcpCount : null;
        const allPlayers = Array.from(prof.playersMap.values()).map(pe => ({
            name: pe.name,
            avgCr: pe.sum / pe.count,
            rounds: pe.count,
            best: pe.best,
        }));
        const multiRound = allPlayers.filter(pe => pe.rounds >= 2);
        const pool = multiRound.length >= 2 ? multiRound : allPlayers;
        pool.sort((a, b) => (a.avgCr - b.avgCr) || (b.rounds - a.rounds) || a.name.localeCompare(b.name, 'de'));
        return {
            clubName: prof.clubName,
            normKey: prof.normKey,
            baseKey: prof.baseKey,
            seasons: sortedSeasons,
            latestSeason: sortedSeasons.length > 0 ? sortedSeasons[sortedSeasons.length - 1] : null,
            avgCr,
            avgHcp,
            hcpRounds: prof.hcpCount,
            topPlayers: pool.slice(0, 3),
        };
    };

    const exactProfiles = new Map();
    const byBase = new Map();
    byExact.forEach(prof => {
        if (prof.seasons.length === 0 && prof.hcpCount === 0) return;
        const fin = finalize(prof);
        exactProfiles.set(fin.normKey, fin);
        if (fin.baseKey) {
            if (!byBase.has(fin.baseKey)) byBase.set(fin.baseKey, []);
            byBase.get(fin.baseKey).push(fin);
        }
    });

    // Externe 2026-Archivprofile für neue 2027-Gegner einbinden (ohne bestehende Live-Daten zu überschreiben)
    Object.entries(EXTERNAL_SCOUTING_2026).forEach(([rawKey, ext]) => {
        const normKey = normalizeClubName(rawKey);
        const extSeason = {
            year: ext.year || '2026',
            groupName: ext.groupName || '',
            rank: ext.rank || '-',
            points: ext.points ?? null,
            avgCr: ext.avgCr ?? null,
        };
        if (!exactProfiles.has(normKey)) {
            const fin = {
                clubName: ext.clubName,
                normKey,
                baseKey: getClubBaseName(ext.clubName),
                seasons: [extSeason],
                latestSeason: extSeason,
                avgCr: ext.avgCr ?? null,
                avgHcp: ext.avgHcp ?? null,
                hcpRounds: ext.hcpRounds || 0,
                topPlayers: Array.isArray(ext.topPlayers) ? ext.topPlayers : [],
            };
            exactProfiles.set(normKey, fin);
            if (fin.baseKey) {
                if (!byBase.has(fin.baseKey)) byBase.set(fin.baseKey, []);
                byBase.get(fin.baseKey).push(fin);
            }
        } else {
            const existing = exactProfiles.get(normKey);
            if (!existing.seasons.some(s => s.year === extSeason.year)) {
                existing.seasons = [extSeason, ...existing.seasons].sort((a, b) => a.year.localeCompare(b.year));
                existing.latestSeason = existing.seasons[existing.seasons.length - 1];
            }
        }
    });

    return { exactProfiles, byBase };
}

function buildOpponentScoutingList(groupData) {
    if (!groupData || !Array.isArray(groupData.teams)) return [];
    const { exactProfiles, byBase } = collectHistoricalClubProfiles();

    // Eigenes Mülheimer Team als Vergleichsbasis ganz oben, gefolgt von allen Ligagegnern
    const orderedTeams = [...groupData.teams].sort((a, b) => {
        const aOwn = (a.club || '').toLowerCase().includes('mülheim') ? 0 : 1;
        const bOwn = (b.club || '').toLowerCase().includes('mülheim') ? 0 : 1;
        return aOwn - bOwn;
    });

    return orderedTeams.map(t => {
        const clubName = String(t.club || '').trim();
        const isOwnTeam = clubName.toLowerCase().includes('mülheim');
        const normKey = normalizeClubName(clubName);
        const baseKey = getClubBaseName(clubName);

        const exact = exactProfiles.get(normKey);
        if (exact) {
            return {
                clubName,
                isOwnTeam,
                matchType: 'exact',
                profile: exact,
            };
        }

        const refs = (byBase.get(baseKey) || []).filter(p => p.normKey !== normKey);
        if (refs.length > 0) {
            // Bevorzuge aktuellste Referenz mit den meisten Daten
            refs.sort((a, b) => {
                const yrA = a.latestSeason?.year || '';
                const yrB = b.latestSeason?.year || '';
                if (yrB !== yrA) return yrB.localeCompare(yrA);
                return b.hcpRounds - a.hcpRounds;
            });
            return {
                clubName,
                isOwnTeam,
                matchType: 'club_ref',
                profile: refs[0],
            };
        }

        return {
            clubName,
            isOwnTeam,
            matchType: 'new',
            profile: null,
        };
    });
}

function renderOpponentScouting(groupData) {
    const container = document.getElementById('opponentScoutingSection');
    if (!container) return;

    const list = buildOpponentScoutingList(groupData);
    if (list.length === 0) {
        container.classList.add('hidden');
        container.replaceChildren();
        return;
    }

    const hasPlayedScores = Array.isArray(groupData.teams) && groupData.teams.some(
        t => parseScoreOverCr(t.points) !== null || parseScoreOverCr(t.avg_cr) !== null
    );
    const stateKey = `${currentYear}-${currentTeam}`;
    if (scoutingExpandedState[stateKey] === undefined) {
        // Bei zukünftigen/ungespielten Saisons (z. B. 2027) direkt aufgeklappt anzeigen
        scoutingExpandedState[stateKey] = !hasPlayedScores;
    }
    const isExpanded = Boolean(scoutingExpandedState[stateKey]);

    const opponentsOnly = list.filter(x => !x.isOwnTeam);
    const exactCount = opponentsOnly.filter(x => x.matchType === 'exact').length;
    const refCount = opponentsOnly.filter(x => x.matchType === 'club_ref').length;
    const newCount = opponentsOnly.filter(x => x.matchType === 'new').length;

    const summaryParts = [];
    if (refCount === 0 && newCount === 0 && exactCount > 0) {
        summaryParts.push(`${list.length} Teams`);
    } else {
        if (exactCount > 0) summaryParts.push(`${exactCount} bekannt`);
        if (refCount > 0) summaryParts.push(`${refCount} Club-Ref.`);
        if (newCount > 0) summaryParts.push(`${newCount} neu`);
    }

    container.replaceChildren();
    container.classList.remove('hidden');

    const card = el('div', 'bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 overflow-hidden shadow-2xs');

    const headerBtn = el('button', 'w-full px-3 py-2.5 bg-slate-50 dark:bg-slate-800/80 hover:bg-slate-100/80 dark:hover:bg-slate-700/60 flex items-center justify-between gap-2 text-left transition-colors cursor-pointer');
    headerBtn.type = 'button';
    headerBtn.id = 'toggleScoutingBtn';
    headerBtn.setAttribute('aria-expanded', isExpanded ? 'true' : 'false');

    const headLeft = el('div', 'flex items-center gap-2 min-w-0 flex-wrap');
    const scoutTitle = el('span', 'inline-flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200');
    scoutTitle.appendChild(svgIcon('target', 'w-3.5 h-3.5 text-blue-700 dark:text-sky-400 shrink-0'));
    scoutTitle.appendChild(el('span', '', `Gegner-Scouting (${currentYear})`));
    headLeft.appendChild(scoutTitle);
    if (summaryParts.length > 0) {
        headLeft.appendChild(el('span', 'text-[10px] font-semibold px-2 py-0.2 rounded-full bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 border border-blue-200/80 dark:border-blue-800/60', summaryParts.join(' • ')));
    }
    headerBtn.appendChild(headLeft);

    const headRight = el('span', 'shrink-0 text-[10px] font-semibold text-blue-700 dark:text-sky-400 flex items-center gap-1');
    headRight.appendChild(el('span', '', isExpanded ? 'Verbergen' : 'Anzeigen'));
    headRight.appendChild(el('span', '', isExpanded ? '▴' : '▾'));
    headerBtn.appendChild(headRight);

    headerBtn.addEventListener('click', () => {
        scoutingExpandedState[stateKey] = !isExpanded;
        trackEvent('scouting-toggle', { saison: String(currentYear), team: `Mülheim ${currentTeam}` });
        renderOpponentScouting(groupData);
    });
    card.appendChild(headerBtn);

    if (isExpanded) {
        const body = el('div', 'p-2.5 sm:p-3 border-t border-slate-200 dark:border-slate-700 space-y-2');
        body.id = 'opponentScoutingList';

        list.forEach(item => {
            const boxCls = item.isOwnTeam
                ? 'rounded-lg p-2.5 border border-blue-200 dark:border-blue-800/70 border-l-4 border-l-blue-700 bg-blue-50/75 dark:bg-blue-950/40'
                : item.matchType === 'exact'
                    ? 'rounded-lg p-2.5 border border-slate-200 dark:border-slate-700 bg-slate-50/70 dark:bg-slate-900/40'
                    : item.matchType === 'club_ref'
                        ? 'rounded-lg p-2.5 border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800/80'
                        : 'rounded-lg p-2.5 border border-dashed border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-800/60';
            const box = el('div', boxCls);

            const topRow = el('div', 'flex items-center justify-between gap-2 flex-wrap');
            const nameEl = el('div', `text-xs font-bold inline-flex items-center gap-1.5 ${item.isOwnTeam ? 'text-blue-800 dark:text-sky-300' : 'text-slate-900 dark:text-white'}`);
            nameEl.appendChild(el('span', '', getShortTeamName(item.clubName)));
            if (item.isOwnTeam) {
                nameEl.appendChild(svgIcon('flag', 'w-3 h-3 text-blue-700 dark:text-sky-400 shrink-0'));
            }
            nameEl.title = item.clubName;
            topRow.appendChild(nameEl);

            const rightBadges = el('div', 'inline-flex items-center gap-1 flex-wrap');
            if (item.isOwnTeam) {
                rightBadges.appendChild(el('span', 'px-1.5 py-0.2 rounded text-[10px] font-bold bg-blue-700 text-white border border-blue-700', 'Eigenes Team'));
            }
            if (item.matchType === 'exact' && item.profile) {
                const yrList = item.profile.seasons.map(s => s.year);
                const yrSpan = yrList.length > 1 ? `${yrList[0]}–${yrList[yrList.length - 1]}` : (yrList[0] || 'Historie');
                rightBadges.appendChild(el('span', 'px-1.5 py-0.2 rounded text-[10px] font-bold bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 border border-blue-200/80 dark:border-blue-800/60', `Daten ${yrSpan}`));
            } else if (item.matchType === 'club_ref') {
                rightBadges.appendChild(el('span', 'px-1.5 py-0.2 rounded text-[10px] font-semibold bg-blue-50 text-blue-800 dark:bg-blue-950/60 dark:text-sky-300 border border-blue-200 dark:border-blue-800/60', 'Club-Referenz'));
            } else {
                rightBadges.appendChild(el('span', 'px-1.5 py-0.2 rounded text-[10px] font-semibold bg-slate-100 text-slate-600 dark:bg-slate-700 dark:text-slate-300 border border-slate-200 dark:border-slate-600', 'Neuer Gegner'));
            }
            topRow.appendChild(rightBadges);
            box.appendChild(topRow);

            if (item.matchType === 'exact' && item.profile) {
                const p = item.profile;
                const kpiRow = el('div', 'mt-1.5 flex flex-wrap gap-1.5 text-[11px]');
                if (p.avgCr !== null) {
                    const pill = el('span', 'px-2 py-0.5 rounded-md bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-mono');
                    pill.appendChild(el('span', 'text-slate-400 dark:text-slate-400 font-sans mr-1', 'Ø > CR'));
                    pill.appendChild(el('strong', 'text-blue-700 dark:text-sky-400', p.avgCr.toFixed(1).replace('.', ',')));
                    kpiRow.appendChild(pill);
                }
                if (p.avgHcp !== null) {
                    const pill = el('span', 'px-2 py-0.5 rounded-md bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-mono');
                    pill.appendChild(el('span', 'text-slate-400 dark:text-slate-400 font-sans mr-1', 'Ø HCP'));
                    pill.appendChild(el('strong', 'text-slate-900 dark:text-white', p.avgHcp.toFixed(1).replace('.', ',')));
                    kpiRow.appendChild(pill);
                }
                if (p.latestSeason) {
                    const ls = p.latestSeason;
                    kpiRow.appendChild(el('span', 'px-2 py-0.5 rounded-md bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-600 dark:text-slate-300', `${ls.year}: #${ls.rank} (${ls.groupName})`));
                }
                box.appendChild(kpiRow);

                if (p.topPlayers.length > 0) {
                    const topWrap = el('div', 'mt-2 pt-1.5 border-t border-slate-200/70 dark:border-slate-700/60');
                    topWrap.appendChild(el('div', 'text-[10px] font-bold uppercase tracking-wider text-slate-400 dark:text-slate-400 mb-1', 'Stärkste Spieler (Ø > CR)'));
                    const chips = el('div', 'flex flex-wrap gap-1');
                    p.topPlayers.forEach((pl, pIdx) => {
                        const scoreStr = (pl.avgCr > 0 ? '+' : '') + pl.avgCr.toFixed(1).replace('.', ',');
                        const chip = el('span', 'inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10px] bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200');
                        chip.appendChild(el('span', 'font-mono font-bold text-blue-700 dark:text-sky-400', `#${pIdx + 1}`));
                        chip.appendChild(el('span', '', pl.name));
                        chip.appendChild(el('span', 'font-mono font-bold text-blue-700 dark:text-sky-400', scoreStr));
                        chip.appendChild(el('span', 'text-slate-400', `(${pl.rounds})`));
                        chips.appendChild(chip);
                    });
                    topWrap.appendChild(chips);
                    box.appendChild(topWrap);
                }
            } else if (item.matchType === 'club_ref' && item.profile) {
                const ref = item.profile;
                const refYrs = ref.seasons.map(s => s.year).join('/');
                const note = el('p', 'mt-1 text-[11px] text-slate-600 dark:text-slate-300', `Keine Direktdaten für ${getShortTeamName(item.clubName)} – anderes Team desselben Clubs: ${getShortTeamName(ref.clubName)} (${refYrs}).`);
                box.appendChild(note);

                const kpiRow = el('div', 'mt-1.5 flex flex-wrap gap-1.5 text-[10px] text-slate-600 dark:text-slate-300');
                if (ref.avgCr !== null) {
                    kpiRow.appendChild(el('span', 'px-2 py-0.5 rounded bg-slate-50 dark:bg-slate-900/50 border border-slate-200 dark:border-slate-700 font-mono', `Ref. Ø > CR: ${ref.avgCr.toFixed(1).replace('.', ',')}`));
                }
                if (ref.avgHcp !== null) {
                    kpiRow.appendChild(el('span', 'px-2 py-0.5 rounded bg-slate-50 dark:bg-slate-900/50 border border-slate-200 dark:border-slate-700 font-mono', `Ref. Ø HCP: ${ref.avgHcp.toFixed(1).replace('.', ',')}`));
                }
                box.appendChild(kpiRow);
            } else {
                box.appendChild(el('p', 'mt-1 text-[11px] text-slate-500 dark:text-slate-400', '2024–2026 noch nicht in unserer Liga gespielt – erste Daten folgen nach dem 1. Spieltag.'));
            }

            body.appendChild(box);
        });

        card.appendChild(body);
    }

    container.appendChild(card);
}

// 5. Sicheres DOM-Rendering für Tabellen, Grid & Modal (Priorität 2)
function renderView() {
    const yearData = GVNRW_DATA[currentYear] || {};
    const groupData = yearData[currentTeam];
    const tableBody = document.getElementById('standingsTableBody');
    const matchdaysGrid = document.getElementById('matchdaysGrid');
    const noticeContainer = document.getElementById('tableNoticeContainer');

    if (!groupData) {
        renderNextMatchdayBanner(null);
        renderOpponentScouting(null);
        const titleEl = document.getElementById('leagueGroupTitle');
        if (titleEl) titleEl.textContent = 'Keine Daten';
        if (tableBody) {
            tableBody.replaceChildren();
            const tr = el('tr');
            const td = el('td', 'py-6 text-center text-slate-400', 'Keine Daten für dieses Jahr verfügbar.');
            td.colSpan = 4;
            tr.appendChild(td);
            tableBody.appendChild(tr);
        }
        if (matchdaysGrid) matchdaysGrid.replaceChildren();
        return;
    }

    const groupName = groupData.group_name || 'Gruppe';
    renderNextMatchdayBanner(groupData);
    const groupTitleEl = document.getElementById('leagueGroupTitle');
    if (groupTitleEl) groupTitleEl.textContent = `${groupName} (${currentYear})`;

    const subDescEl = document.getElementById('subHeaderDesc');
    if (subDescEl) subDescEl.textContent = `${currentTeam}. Mannschaft · Saison ${currentYear}`;

    const teams = groupData.teams || [];
    const muelheimTeam = teams.find(t => (t.club || '').toLowerCase().includes('mülheim'));
    const rankBadge = document.getElementById('myRankBadge');
    const ptsTag = document.getElementById('seasonPointsTag');

    if (muelheimTeam) {
        if (rankBadge) rankBadge.textContent = `Rang #${muelheimTeam.rank}`;
        if (ptsTag) ptsTag.textContent = `${muelheimTeam.points} Punkte`;
    } else {
        if (rankBadge) rankBadge.textContent = '-';
        if (ptsTag) ptsTag.textContent = '';
    }

    // Sichere Tabellengenerierung
    if (tableBody) {
        tableBody.replaceChildren();
        teams.forEach((t, idx) => {
            const isMuelheim = (t.club || '').toLowerCase().includes('mülheim');
            const rowBg = isMuelheim
                ? 'bg-blue-50/90 dark:bg-blue-950/60 font-bold border-l-4 border-blue-600'
                : (idx % 2 === 0 ? 'bg-white dark:bg-slate-800' : 'bg-slate-50/75 dark:bg-slate-800/40');

            const tr = el('tr', `${rowBg} hover:bg-blue-50/50 dark:hover:bg-slate-700/50 transition-colors cursor-pointer`);
            tr.dataset.clubIdx = String(idx);

            // Rang
            const tdRank = el('td', 'py-2 px-2 text-center align-middle');
            let rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-slate-100 dark:bg-slate-700 text-slate-600 dark:text-slate-300';
            if (t.rank === '1' || t.rank === 1) rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-700 text-white border border-blue-700';
            else if (t.rank === '2' || t.rank === 2) rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-100 text-blue-900 dark:bg-blue-950/80 dark:text-sky-300 border border-blue-300 dark:border-blue-800';
            else if (t.rank === '3' || t.rank === 3) rankCls = 'inline-flex items-center justify-center w-5 h-5 rounded-full text-[10px] font-bold bg-blue-50 text-blue-800 dark:bg-blue-950/50 dark:text-sky-300 border border-blue-200 dark:border-blue-800/60';
            tdRank.appendChild(el('span', rankCls, String(t.rank || '-')));
            tr.appendChild(tdRank);

            // Club Name & Toggle
            const tdClub = el('td', 'py-2 px-2.5');
            const clubHeader = el('div', 'font-medium text-slate-900 dark:text-slate-100 flex items-center justify-between');
            const clubTitle = el('span', 'flex items-center gap-1', t.club || '-');
            if (isMuelheim) {
                clubTitle.appendChild(svgIcon('flag', 'w-3 h-3 text-blue-700 dark:text-sky-400 shrink-0'));
            }
            clubHeader.appendChild(clubTitle);

            if (t.matchdays && Object.keys(t.matchdays).length > 0) {
                const toggleBtn = el('button', 'inline-flex items-center gap-0.5 text-[10px] text-slate-400 hover:text-blue-700 dark:hover:text-sky-400 px-1 py-0.2 rounded hover:bg-slate-100 dark:hover:bg-slate-700/50 transition-colors ml-1.5');
                toggleBtn.type = 'button';
                toggleBtn.dataset.action = 'toggle-club';
                toggleBtn.dataset.clubIdx = String(idx);
                toggleBtn.appendChild(el('span', '', 'Spieltage'));
                const arrow = el('span', '', '▾');
                arrow.id = `clubArrow-${idx}`;
                toggleBtn.appendChild(arrow);
                clubHeader.appendChild(toggleBtn);
            }
            tdClub.appendChild(clubHeader);

            // Ausklappbare Spieltagsübersicht
            if (t.matchdays && Object.keys(t.matchdays).length > 0) {
                const mdContainer = el('div', 'hidden mt-1 flex flex-wrap gap-1');
                mdContainer.id = `clubMatchdays-${idx}`;
                Object.entries(t.matchdays).forEach(([k, v]) => {
                    if (!v) return;
                    const isNachholer = String(v).includes('[Nachholer]');
                    const cleanVal = String(v).replace(' [Nachholer]', '');
                    const badgeCls = isNachholer
                        ? 'inline-block px-1.5 py-0.2 rounded text-[10px] bg-blue-600 text-white font-bold shadow-xs'
                        : 'inline-block px-1.5 py-0.2 rounded text-[10px] bg-slate-100 text-slate-700 dark:bg-slate-700/60 dark:text-slate-300 border border-slate-200 dark:border-slate-700';
                    const badge = el('span', badgeCls, `${isNachholer ? k + ' (Nachholer)' : k}: `);
                    badge.appendChild(el('strong', '', cleanVal));
                    mdContainer.appendChild(badge);
                });
                tdClub.appendChild(mdContainer);
            }
            tr.appendChild(tdClub);

            // Punkte
            const tdPoints = el('td', 'py-2 px-2.5 text-right font-bold text-blue-700 dark:text-sky-400 align-middle text-xs sm:text-sm', String(t.points != null ? t.points : '-'));
            tr.appendChild(tdPoints);

            // Ø über CR
            const tdAvgCr = el('td', 'py-2 px-2.5 text-right text-slate-500 dark:text-slate-400 font-mono align-middle text-xs', String(t.avg_cr != null ? t.avg_cr : '-'));
            tr.appendChild(tdAvgCr);

            tableBody.appendChild(tr);
        });
    }

    // Spielplan-Hinweise
    const matchdaysDetails = groupData.matchdays_details || {};
    const canceledList = Object.keys(matchdaysDetails).filter(k => matchdaysDetails[k].is_canceled);
    const rescheduledList = Object.keys(matchdaysDetails).filter(k => matchdaysDetails[k].is_rescheduled);

    if (noticeContainer) {
        noticeContainer.replaceChildren();
        if (canceledList.length > 0 || rescheduledList.length > 0) {
            let noteText = '';
            if (canceledList.length > 0 && rescheduledList.length > 0) {
                noteText = `Spielplan-Besonderheit (${groupName}): Der ${canceledList.join(', ')} fiel aus und wurde im Nachholtermin (${rescheduledList.join(', ')}) ausgetragen. Die Punkte fließen vollständig in das offizielle Endergebnis ein.`;
            } else if (canceledList.length > 0) {
                noteText = `Spielplan-Besonderheit (${groupName}): Folgende Spieltage fielen aus: ${canceledList.join(', ')}.`;
            } else {
                noteText = `Spielplan-Besonderheit (${groupName}): Enthält nachgeholte Spieltage: ${rescheduledList.join(', ')}. Alle Punkte fließen vollständig in das Endergebnis ein.`;
            }
            const box = el('div', 'px-4 py-2.5 bg-blue-50/70 dark:bg-blue-950/40 border-t border-blue-200/70 dark:border-blue-800/50 text-xs text-blue-900 dark:text-sky-200 flex items-start gap-2');
            box.appendChild(svgIcon('info', 'w-4 h-4 mt-0.5 text-blue-700 dark:text-sky-400 shrink-0'));
            box.appendChild(el('div', '', noteText));
            noticeContainer.appendChild(box);
        }
    }

    // Sichere Spieltags-Kacheln
    if (matchdaysGrid) {
        matchdaysGrid.replaceChildren();
        const dayKeys = Object.keys(matchdaysDetails).sort((a, b) => {
            const dateA = matchdaysDetails[a].date || '';
            const dateB = matchdaysDetails[b].date || '';
            if (dateA && dateB) return dateA.localeCompare(dateB);
            const idxA = (groupData.headers || []).indexOf(a);
            const idxB = (groupData.headers || []).indexOf(b);
            if (idxA >= 0 && idxB >= 0) return idxA - idxB;
            return (parseInt(a) || 0) - (parseInt(b) || 0);
        });

        if (dayKeys.length === 0) {
            matchdaysGrid.appendChild(el('p', 'col-span-2 text-center py-6 text-xs text-slate-400', 'Keine Spieltage für diese Gruppe hinterlegt.'));
            return;
        }

        dayKeys.forEach(dayKey => {
            const d = matchdaysDetails[dayKey];
            const myResult = (d.team_results || []).find(r => (r.team_name || '').toLowerCase().includes('mülheim'));
            let scoreText = '-';
            if (myResult) {
                if (myResult.score) {
                    scoreText = `${myResult.score} (${myResult.points || '0'} Pkt)`;
                } else if (myResult.points) {
                    scoreText = `${myResult.points} Pkt`;
                }
            }

            let cardClass = 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700 shadow-xs hover:border-blue-500';
            if (d.is_canceled && d.linked_rescheduled_day) {
                cardClass = 'bg-blue-50/40 dark:bg-blue-950/20 border-2 border-blue-500 shadow-xs hover:border-blue-600';
            } else if (d.is_canceled) {
                cardClass = 'bg-slate-50/80 dark:bg-slate-900/40 border-dashed border-slate-300 dark:border-slate-600 opacity-85 hover:border-blue-400';
            } else if (d.is_rescheduled) {
                cardClass = 'bg-white dark:bg-slate-800 border-2 border-blue-400 dark:border-blue-600 shadow-xs hover:border-blue-500';
            }

            const card = el('div', `${cardClass} rounded-xl p-3.5 border transition-all cursor-pointer flex flex-col justify-between active:scale-[0.98]`);
            card.dataset.dayKey = dayKey;

            const topDiv = el('div');
            const headerRow = el('div', 'flex justify-between items-start mb-1 flex-wrap gap-1');

            const titleWrap = el('div');
            if (d.is_canceled && d.linked_rescheduled_day) {
                const wrap = el('div', 'flex items-center gap-2 flex-wrap');
                wrap.appendChild(el('span', 'font-extrabold text-sm text-slate-900 dark:text-white', d.day_name));
                const rBadge = el('span', 'inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-extrabold bg-blue-700 text-white shadow-xs');
                rBadge.appendChild(svgIcon('refresh', 'w-3 h-3 shrink-0'));
                rBadge.appendChild(el('span', '', 'Nachholer am 19.09.'));
                wrap.appendChild(rBadge);
                titleWrap.appendChild(wrap);
            } else if (d.is_rescheduled) {
                const wrap = el('div', 'flex items-center gap-2 flex-wrap');
                const canceledLabel = d.linked_canceled_day ? ` (Nachholer für ${d.linked_canceled_day})` : '';
                wrap.appendChild(el('span', 'font-extrabold text-sm text-slate-900 dark:text-white', `${d.day_name}${canceledLabel}`));
                const rBadge = el('span', 'inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-extrabold bg-blue-700 text-white shadow-xs');
                rBadge.appendChild(svgIcon('refresh', 'w-3 h-3 shrink-0'));
                rBadge.appendChild(el('span', '', 'Nachholspieltag'));
                wrap.appendChild(rBadge);
                titleWrap.appendChild(wrap);
            } else {
                titleWrap.appendChild(el('span', 'font-bold text-sm text-slate-900 dark:text-white', d.day_name));
            }
            headerRow.appendChild(titleWrap);

            const dateWrap = el('div');
            if (d.is_canceled && d.linked_rescheduled_day) {
                const rDiv = el('div', 'text-right');
                rDiv.appendChild(el('span', 'px-1.5 py-0.5 rounded text-[10px] font-bold bg-slate-100 text-slate-700 dark:bg-slate-700 dark:text-slate-200 border border-slate-300 dark:border-slate-600', 'Urspr. 02.05. ausgefallen'));
                rDiv.appendChild(el('div', 'text-xs text-blue-600 dark:text-blue-400 font-bold font-mono mt-0.5', 'gespielt 19.09.'));
                dateWrap.appendChild(rDiv);
            } else if (d.is_canceled) {
                dateWrap.appendChild(el('span', 'px-1.5 py-0.5 rounded text-[10px] font-bold bg-slate-100 text-slate-700 dark:bg-slate-700 dark:text-slate-200 border border-slate-300 dark:border-slate-600', 'Ausgefallen'));
                if (d.date) {
                    dateWrap.appendChild(el('span', 'text-[11px] text-slate-400 line-through font-mono ml-1', ` ${d.date}`));
                }
            } else if (d.is_rescheduled) {
                dateWrap.appendChild(el('span', 'text-[11px] text-blue-700 dark:text-blue-300 bg-blue-100 dark:bg-blue-950/80 px-2 py-0.5 rounded-md font-mono font-bold border border-blue-300 dark:border-blue-700', d.date || ''));
            } else {
                dateWrap.appendChild(el('span', 'text-[11px] text-slate-500 dark:text-slate-400 bg-slate-100 dark:bg-slate-700/60 px-2 py-0.5 rounded-md font-mono', d.date || 'Termin folgt'));
            }
            headerRow.appendChild(dateWrap);
            topDiv.appendChild(headerRow);

            const venueText = d.venue ? d.venue : (d.is_canceled ? 'Spieltag fand nicht statt' : 'Spielort offen');
            topDiv.appendChild(el('p', 'text-xs text-slate-500 dark:text-slate-400 truncate mb-3', venueText));
            card.appendChild(topDiv);

            const bottomRow = el('div', 'flex justify-between items-center pt-2.5 border-t border-slate-100 dark:border-slate-700');
            bottomRow.appendChild(el('span', 'text-xs font-bold text-blue-700 dark:text-sky-400', scoreText));
            const detailsHint = el('span', 'text-xs text-slate-400 dark:text-slate-500 inline-flex items-center gap-0.5 font-medium');
            detailsHint.appendChild(el('span', '', 'Details'));
            detailsHint.appendChild(svgIcon('chevronRight', 'w-3.5 h-3.5 shrink-0'));
            bottomRow.appendChild(detailsHint);
            card.appendChild(bottomRow);

            const gapInfo = computeMatchdayRankGap(d);
            if (gapInfo) {
                const gapCls = gapInfo.isLeader
                    ? 'mt-2 px-2 py-1 rounded-lg text-[11px] font-semibold bg-blue-50 dark:bg-blue-950/60 text-blue-800 dark:text-sky-300 border border-blue-200/80 dark:border-blue-800/60 flex items-center gap-1.5 min-w-0'
                    : 'mt-2 px-2 py-1 rounded-lg text-[11px] font-medium bg-slate-100/90 dark:bg-slate-900/60 text-slate-700 dark:text-slate-300 border border-slate-200/80 dark:border-slate-700 flex items-center gap-1.5 min-w-0';
                const gapLine = el('div', gapCls);
                if (gapInfo.isLeader) {
                    gapLine.appendChild(svgIcon('trophy', 'w-3 h-3 text-blue-700 dark:text-sky-400 shrink-0'));
                }
                gapLine.appendChild(el('span', 'truncate', gapInfo.text));
                gapLine.title = gapInfo.text;
                card.appendChild(gapLine);
            }

            matchdaysGrid.appendChild(card);
        });
    }

    renderOpponentScouting(groupData);
    renderMvpView();
    renderCalcView();
}

// 6. Sicheres Modal-Rendering (Mannschaften & Spieler)
function openMatchdayModal(dayKey) {
    const groupData = GVNRW_DATA[currentYear]?.[currentTeam];
    const d = groupData?.matchdays_details?.[dayKey];
    if (!d) return;

    currentModalDayKey = dayKey;

    const titleEl = document.getElementById('modalDayTitle');
    const dateEl = document.getElementById('modalDayDate');
    const venueEl = document.getElementById('modalVenueText');
    const teeRow = document.getElementById('modalTeeRow');
    const teeText = document.getElementById('modalTeeText');

    if (titleEl) titleEl.textContent = d.day_name;
    if (dateEl) dateEl.textContent = d.date ? `Datum: ${d.date}` : 'Termin noch offen';
    if (venueEl) venueEl.textContent = d.venue || (d.is_canceled ? 'Spieltag ausgefallen' : 'Nicht spezifiziert');

    if (teeRow && teeText) {
        if (d.tee_info) {
            teeRow.style.display = 'block';
            teeText.textContent = d.tee_info;
        } else {
            teeRow.style.display = 'none';
        }
    }

    const bannerBox = document.getElementById('modalBannerContainer');
    if (bannerBox) {
        bannerBox.replaceChildren();
        if (d.is_canceled && d.linked_rescheduled_day) {
            const b = el('div', 'mb-3 p-3 rounded-xl bg-blue-50 dark:bg-blue-950/60 border border-blue-200 dark:border-blue-800 text-xs text-blue-900 dark:text-blue-200');
            const bTitle = el('div', 'font-extrabold flex items-center gap-1.5 mb-1');
            bTitle.appendChild(svgIcon('refresh', 'w-3.5 h-3.5 text-blue-700 dark:text-sky-400 shrink-0'));
            bTitle.appendChild(el('span', '', 'Spieltag wurde nachgeholt!'));
            b.appendChild(bTitle);
            b.appendChild(el('p', '', 'Dieser Spieltag war ursprünglich für den 02.05.2026 angesetzt, musste jedoch wetterbedingt abgesagt werden. Er wurde am 19.09.2026 im GC Essen-Heidhausen nachgeholt. Die hier angezeigten Ergebnisse und Punkte stammen von diesem Nachholtermin.'));
            bannerBox.appendChild(b);
        } else if (d.is_canceled) {
            const b = el('div', 'mb-3 p-3 rounded-xl bg-slate-100 dark:bg-slate-900/60 border border-slate-300 dark:border-slate-700 text-xs text-slate-700 dark:text-slate-200');
            const bTitle = el('div', 'font-bold flex items-center gap-1.5 mb-1');
            bTitle.appendChild(svgIcon('info', 'w-3.5 h-3.5 text-slate-500 dark:text-slate-400 shrink-0'));
            bTitle.appendChild(el('span', '', 'Spieltag ausgefallen / entfallen'));
            b.appendChild(bTitle);
            b.appendChild(el('p', '', 'Dieser Spieltag wurde nicht ausgetragen.'));
            bannerBox.appendChild(b);
        }
    }

    // Standard-Team ermitteln: Bevorzuge Mülheim, sonst erstes Team der Gruppe
    const muelheimResult = (d.team_results || []).find(r => (r.team_name || '').toLowerCase().includes('mülheim'));
    if (muelheimResult) {
        currentModalTeamName = muelheimResult.team_name;
    } else if (d.team_results && d.team_results.length > 0) {
        currentModalTeamName = d.team_results[0].team_name;
    } else {
        currentModalTeamName = 'GC Mülheim';
    }

    renderModalTeams(d);
    renderModalPlayers(d, currentModalTeamName);

    switchModalTab('teams');
    const modal = document.getElementById('detailModal');
    if (modal) {
        modal.classList.remove('hidden');
        modal.classList.add('flex');
    }
}

function renderModalTeams(d) {
    const gapBanner = document.getElementById('modalRankGapBanner');
    if (gapBanner) {
        const gapInfo = computeMatchdayRankGap(d);
        gapBanner.replaceChildren();
        if (gapInfo) {
            const boxCls = gapInfo.isLeader
                ? 'px-3 py-2 rounded-xl text-xs font-bold bg-blue-50 dark:bg-blue-950/60 text-blue-900 dark:text-sky-300 border border-blue-200/80 dark:border-blue-800/60 flex items-center gap-1.5'
                : 'px-3 py-2 rounded-xl text-xs font-semibold bg-slate-50 dark:bg-slate-900/60 text-slate-700 dark:text-slate-200 border border-slate-200 dark:border-slate-700 flex items-center gap-1.5';
            const box = el('div', boxCls);
            if (gapInfo.isLeader) {
                box.appendChild(svgIcon('trophy', 'w-3.5 h-3.5 text-blue-700 dark:text-sky-400 shrink-0'));
            }
            box.appendChild(el('span', '', gapInfo.text));
            gapBanner.appendChild(box);
            gapBanner.classList.remove('hidden');
        } else {
            gapBanner.classList.add('hidden');
        }
    }

    const teamBody = document.getElementById('modalTeamResultsBody');
    if (!teamBody) return;
    teamBody.replaceChildren();
    const results = d.team_results || [];
    if (results.length === 0) {
        const tr = el('tr');
        const td = el('td', 'py-6 text-center text-slate-400', 'Keine Mannschaftsergebnisse für diesen Spieltag.');
        td.colSpan = 5;
        tr.appendChild(td);
        teamBody.appendChild(tr);
        return;
    }

    results.forEach(r => {
        const isMuelheim = (r.team_name || '').toLowerCase().includes('mülheim');
        const isSelected = (r.team_name === currentModalTeamName);

        let rowClasses = 'cursor-pointer transition-all hover:bg-blue-50/70 dark:hover:bg-slate-700/60 active:scale-[0.99] ';
        if (isSelected) {
            rowClasses += 'bg-blue-50/90 dark:bg-blue-950/70 font-semibold ring-1 ring-inset ring-blue-500/50';
        } else if (isMuelheim) {
            rowClasses += 'bg-slate-50/80 dark:bg-slate-900/40 font-medium';
        }

        const tr = el('tr', rowClasses);
        tr.title = `Einzelspieler von ${r.team_name} anzeigen`;

        tr.appendChild(el('td', 'py-2.5 px-2.5 text-center font-semibold text-slate-500', r.rank ? `#${r.rank}` : '-'));
        const tdName = el('td', 'py-2.5 px-2.5 font-medium text-slate-900 dark:text-white flex items-center gap-1.5');
        tdName.appendChild(el('span', '', r.team_name || '-'));
        if (isMuelheim) {
            tdName.appendChild(svgIcon('flag', 'w-3 h-3 text-blue-700 dark:text-sky-400 shrink-0'));
        }
        tr.appendChild(tdName);

        tr.appendChild(el('td', 'py-2.5 px-2.5 text-right font-mono text-slate-700 dark:text-slate-300', String(r.score != null ? r.score : '-')));
        tr.appendChild(el('td', 'py-2.5 px-2.5 text-right font-bold text-blue-700 dark:text-sky-400', r.points ? `${r.points} Pkt` : '-'));

        const tdArrow = el('td', 'py-2.5 px-1 text-center text-slate-400 dark:text-slate-500');
        tdArrow.appendChild(svgIcon('chevronRight', 'w-3.5 h-3.5 mx-auto'));
        tr.appendChild(tdArrow);

        tr.addEventListener('click', () => {
            selectModalTeam(r.team_name);
            switchModalTab('players');
        });

        teamBody.appendChild(tr);
    });
}

function selectModalTeam(teamName) {
    currentModalTeamName = teamName;
    const groupData = GVNRW_DATA[currentYear]?.[currentTeam];
    const d = groupData?.matchdays_details?.[currentModalDayKey];
    if (!d) return;

    renderModalTeams(d);
    renderModalPlayers(d, currentModalTeamName);
}

function setModalViewMode(mode) {
    currentModalViewMode = mode;
    const groupData = GVNRW_DATA[currentYear]?.[currentTeam];
    const d = groupData?.matchdays_details?.[currentModalDayKey];
    if (!d) return;

    renderModalPlayers(d, currentModalTeamName);
}

function renderScorecardTables(pars, scores) {
    const tableWrap = el('div', 'text-[10px] overflow-x-auto');

    function formatHole(score, par) {
        const td = el('td', 'p-1 border border-slate-200 dark:border-slate-700 font-mono text-center');
        if (score == null || par == null) {
            td.textContent = '-';
            return td;
        }
        const diff = score - par;
        let badgeCls = 'text-slate-800 dark:text-slate-200 font-medium';
        if (diff <= -2) badgeCls = 'bg-blue-700 text-white font-extrabold px-1 rounded';
        else if (diff === -1) badgeCls = 'bg-blue-100 text-blue-900 dark:bg-blue-950 dark:text-sky-300 font-bold px-1 rounded';
        else if (diff === 0) badgeCls = 'text-slate-700 dark:text-slate-300';
        else if (diff === 1) badgeCls = 'text-slate-900 dark:text-slate-100 font-semibold';
        else badgeCls = 'bg-slate-200 text-slate-700 dark:bg-slate-700 dark:text-slate-200 font-semibold px-1 rounded';
        td.appendChild(el('span', badgeCls, String(score)));
        return td;
    }

    // Front 9 Tabelle
    const tableF = el('table', 'w-full border-collapse border border-slate-200 dark:border-slate-700');
    const theadF = el('thead', 'bg-slate-100 dark:bg-slate-900/60 text-slate-600 dark:text-slate-400');
    const trHeaderF = el('tr');
    trHeaderF.appendChild(el('th', 'p-1 border border-slate-200 dark:border-slate-700 text-left font-semibold', 'Loch'));
    for (let i = 0; i < 9; i++) {
        trHeaderF.appendChild(el('th', 'p-1 border border-slate-200 dark:border-slate-700 text-center font-medium', String(i + 1)));
    }
    trHeaderF.appendChild(el('th', 'p-1 border border-slate-200 dark:border-slate-700 font-bold bg-slate-200/60 dark:bg-slate-800', 'OUT'));
    theadF.appendChild(trHeaderF);
    tableF.appendChild(theadF);

    const tbodyF = el('tbody');
    const trParF = el('tr', 'text-slate-500');
    trParF.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 font-semibold text-slate-400', 'Par'));
    for (let i = 0; i < 9; i++) {
        trParF.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 text-center text-slate-400 font-mono', String(pars[i] != null ? pars[i] : '-')));
    }
    trParF.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 text-center font-mono font-semibold bg-slate-100/60 dark:bg-slate-800/60', String(pars[9] != null ? pars[9] : '-')));
    tbodyF.appendChild(trParF);

    const trScoreF = el('tr');
    trScoreF.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 font-semibold text-slate-700 dark:text-slate-300', 'Score'));
    for (let i = 0; i < 9; i++) {
        trScoreF.appendChild(formatHole(scores[i], pars[i]));
    }
    trScoreF.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 text-center font-mono font-bold bg-slate-200/60 dark:bg-slate-800', String(scores[9] != null ? scores[9] : '-')));
    tbodyF.appendChild(trScoreF);
    tableF.appendChild(tbodyF);
    tableWrap.appendChild(tableF);

    // Back 9 Tabelle
    const tableB = el('table', 'w-full border-collapse border border-slate-200 dark:border-slate-700 mt-1');
    const theadB = el('thead', 'bg-slate-100 dark:bg-slate-900/60 text-slate-600 dark:text-slate-400');
    const trHeaderB = el('tr');
    trHeaderB.appendChild(el('th', 'p-1 border border-slate-200 dark:border-slate-700 text-left font-semibold', 'Loch'));
    for (let i = 10; i < 19; i++) {
        trHeaderB.appendChild(el('th', 'p-1 border border-slate-200 dark:border-slate-700 text-center font-medium', String(i)));
    }
    trHeaderB.appendChild(el('th', 'p-1 border border-slate-200 dark:border-slate-700 font-bold bg-slate-200/60 dark:bg-slate-800', 'IN'));
    trHeaderB.appendChild(el('th', 'p-1 border border-slate-200 dark:border-slate-700 font-bold bg-blue-100 dark:bg-blue-900/40 text-blue-900 dark:text-blue-200', 'TOT'));
    theadB.appendChild(trHeaderB);
    tableB.appendChild(theadB);

    const tbodyB = el('tbody');
    const trParB = el('tr', 'text-slate-500');
    trParB.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 font-semibold text-slate-400', 'Par'));
    for (let i = 10; i < 19; i++) {
        trParB.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 text-center text-slate-400 font-mono', String(pars[i] != null ? pars[i] : '-')));
    }
    trParB.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 text-center font-mono font-semibold bg-slate-100/60 dark:bg-slate-800/60', String(pars[19] != null ? pars[19] : '-')));
    trParB.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 text-center font-mono font-bold bg-slate-100/60 dark:bg-slate-800/60', String(pars[20] != null ? pars[20] : '-')));
    tbodyB.appendChild(trParB);

    const trScoreB = el('tr');
    trScoreB.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 font-semibold text-slate-700 dark:text-slate-300', 'Score'));
    for (let i = 10; i < 19; i++) {
        trScoreB.appendChild(formatHole(scores[i], pars[i]));
    }
    trScoreB.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 text-center font-mono font-bold bg-slate-200/60 dark:bg-slate-800', String(scores[19] != null ? scores[19] : '-')));
    trScoreB.appendChild(el('td', 'p-1 border border-slate-200 dark:border-slate-700 font-extrabold bg-blue-50 dark:bg-blue-950/60 text-blue-800 dark:text-sky-300 font-mono text-center', String(scores[20] != null ? scores[20] : '-')));
    tbodyB.appendChild(trScoreB);
    tableB.appendChild(tbodyB);
    tableWrap.appendChild(tableB);

    return tableWrap;
}

function renderModalPlayers(d, teamName) {
    const isMuelheim = (teamName || '').toLowerCase().includes('mülheim');
    const tabBtnPlayers = document.getElementById('tabBtnPlayers');
    const shortName = getShortTeamName(teamName);

    if (tabBtnPlayers) {
        tabBtnPlayers.replaceChildren();
        if (!isMuelheim && currentModalViewMode === 'compare') {
            tabBtnPlayers.appendChild(svgIcon('compare', 'w-3.5 h-3.5 shrink-0'));
            tabBtnPlayers.appendChild(el('span', 'truncate', `Mülheim vs. ${shortName}`));
        } else {
            tabBtnPlayers.appendChild(svgIcon('user', 'w-3.5 h-3.5 shrink-0'));
            tabBtnPlayers.appendChild(el('span', 'truncate', `Einzelspieler (${shortName})`));
        }
    }

    // Team-Pill-Leiste befüllen
    const teamBar = document.getElementById('modalPlayerTeamBar');
    if (teamBar) {
        teamBar.replaceChildren();
        const results = d.team_results || [];
        results.forEach(r => {
            const isSelected = (r.team_name === teamName);
            const rShort = getShortTeamName(r.team_name);
            const btnCls = isSelected
                ? 'py-1 px-2.5 text-xs font-bold rounded-lg bg-blue-700 text-white shadow-xs shrink-0 transition-all cursor-pointer'
                : 'py-1 px-2.5 text-xs font-medium rounded-lg bg-slate-100 dark:bg-slate-700/80 text-slate-700 dark:text-slate-200 hover:bg-slate-200 dark:hover:bg-slate-700 shrink-0 transition-all cursor-pointer';
            const btn = el('button', btnCls, rShort);
            btn.title = r.team_name;
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                selectModalTeam(r.team_name);
            });
            teamBar.appendChild(btn);
        });
    }

    const toggleBar = document.getElementById('modalCompareToggleBar');
    const playersList = document.getElementById('modalPlayersList');
    const compareContainer = document.getElementById('modalCompareContainer');

    // Wenn Mülheim ausgewählt ist: Kein Vergleichs-Schalter nötig
    if (isMuelheim) {
        if (toggleBar) toggleBar.classList.add('hidden');
        if (compareContainer) compareContainer.classList.add('hidden');
        if (playersList) playersList.classList.remove('hidden');
    } else {
        // Wenn ein Gegner gewählt ist: Umschalter anzeigen & Buttons stylen
        if (toggleBar) toggleBar.classList.remove('hidden');
        const btnSolo = document.getElementById('btnViewSolo');
        const btnComp = document.getElementById('btnViewCompare');
        if (btnSolo && btnComp) {
            const isComp = (currentModalViewMode === 'compare');
            btnSolo.className = !isComp
                ? 'py-1.5 px-2 text-xs font-semibold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5 cursor-pointer'
                : 'py-1.5 px-2 text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 transition-all inline-flex items-center justify-center gap-1.5 hover:text-slate-900 dark:hover:text-white cursor-pointer';
            btnComp.className = isComp
                ? 'py-1.5 px-2 text-xs font-semibold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5 cursor-pointer'
                : 'py-1.5 px-2 text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 transition-all inline-flex items-center justify-center gap-1.5 hover:text-slate-900 dark:hover:text-white cursor-pointer';
        }

        if (currentModalViewMode === 'compare') {
            if (playersList) playersList.classList.add('hidden');
            if (compareContainer) {
                compareContainer.classList.remove('hidden');
                renderModalComparison(d, teamName);
            }
            return;
        } else {
            if (compareContainer) compareContainer.classList.add('hidden');
            if (playersList) playersList.classList.remove('hidden');
        }
    }

    // Einzelspieler für das ausgewählte Team (Solo-Modus) rendern
    if (!playersList) return;
    playersList.replaceChildren();

    let players = [];
    const teamRes = (d.team_results || []).find(r => r.team_name === teamName);
    if (teamRes && Array.isArray(teamRes.players) && teamRes.players.length > 0) {
        players = teamRes.players;
    } else if (d.players_by_team && Array.isArray(d.players_by_team[teamName]) && d.players_by_team[teamName].length > 0) {
        players = d.players_by_team[teamName];
    } else if (isMuelheim && Array.isArray(d.players) && d.players.length > 0) {
        players = d.players;
    }

    if (players.length === 0) {
        const emptyBox = el('div', 'p-6 text-center bg-slate-50 dark:bg-slate-900/60 rounded-xl border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-500 dark:text-slate-400 my-2');
        const emptyIco = el('div', 'flex justify-center mb-2 text-blue-700 dark:text-sky-400');
        emptyIco.appendChild(svgIcon('flag', 'w-7 h-7'));
        emptyBox.appendChild(emptyIco);
        emptyBox.appendChild(el('div', 'font-bold text-slate-800 dark:text-slate-200 text-sm mb-1', 'Noch keine Einzelspieler-Daten verfügbar'));
        emptyBox.appendChild(el('p', 'text-slate-500 dark:text-slate-400', `Für ${teamName} liegen an diesem Spieltag keine Einzelergebnisse vor.`));
        playersList.appendChild(emptyBox);
        return;
    }

    const streicherIdx = getStreicherIndex(players);

    players.forEach((p, pIdx) => {
        const isStreich = (pIdx === streicherIdx);
        const cardBg = isStreich
            ? 'bg-slate-50/75 dark:bg-slate-800/40 border-dashed border-slate-300 dark:border-slate-700 opacity-75'
            : 'bg-white dark:bg-slate-800/90 border-slate-200 dark:border-slate-700 shadow-2xs';

        const card = el('div', `${cardBg} p-3 rounded-xl border`);
        const headerRow = el('div', 'flex justify-between items-start gap-2');

        const leftDiv = el('div', 'min-w-0');
        const nameRow = el('div', `font-bold text-xs sm:text-sm ${isStreich ? 'text-slate-600 dark:text-slate-400' : 'text-slate-900 dark:text-white'} flex items-center gap-1.5 flex-wrap`);
        const firstName = p.name || '';
        const lastName = p.familyname || '';
        const fullName = p.player_name || `${firstName} ${lastName}`.trim() || 'Spieler';
        nameRow.appendChild(el('span', '', fullName));
        if (isStreich) {
            nameRow.appendChild(el('span', 'text-[10px] px-1.5 py-0.5 bg-slate-200 dark:bg-slate-700 text-slate-600 dark:text-slate-300 rounded font-semibold uppercase tracking-wide', 'Streicher'));
        }
        leftDiv.appendChild(nameRow);

        const hcpRow = el('div', 'text-[11px] text-slate-500 dark:text-slate-400 mt-0.5', 'HCP: ');
        hcpRow.appendChild(el('strong', 'text-slate-700 dark:text-slate-300', String(p.hcp || '-')));
        if (p.playinhcp) {
            const spHcp = el('span', '', ' • Sp.HCP: ');
            spHcp.appendChild(el('strong', 'text-slate-700 dark:text-slate-300', String(p.playinhcp)));
            hcpRow.appendChild(spHcp);
        }
        leftDiv.appendChild(hcpRow);
        headerRow.appendChild(leftDiv);

        const rightDiv = el('div', 'text-right shrink-0');
        const rawPlusCr = (p.plus_cr !== undefined && p.plus_cr !== null && p.plus_cr !== '') ? p.plus_cr : p.cr_diff;
        const parsedCr = parseScoreOverCr(rawPlusCr);
        let plusCrText = '-';
        if (parsedCr !== null) {
            const cleanCrStr = String(rawPlusCr).replace(/[()]/g, '').trim();
            plusCrText = (parsedCr > 0 && !cleanCrStr.startsWith('+') ? '+' + cleanCrStr : cleanCrStr) + ' ü. CR';
        } else if (rawPlusCr !== undefined && rawPlusCr !== null && String(rawPlusCr).trim() !== '') {
            plusCrText = String(rawPlusCr).trim();
        }
        const plusCrCls = isStreich
            ? 'text-xs sm:text-sm font-bold text-slate-400 dark:text-slate-500 font-mono line-through decoration-slate-400/80'
            : 'text-xs sm:text-sm font-extrabold text-blue-700 dark:text-sky-400 font-mono';
        rightDiv.appendChild(el('div', plusCrCls, plusCrText));

        const bruttoScore = p.erg_brutto || p.brutto || '-';
        const bruttoCls = isStreich
            ? 'text-[11px] text-slate-400 dark:text-slate-500 font-mono line-through'
            : 'text-[11px] text-slate-500 font-mono';
        rightDiv.appendChild(el('div', bruttoCls, `Brutto: ${bruttoScore}`));
        headerRow.appendChild(rightDiv);

        card.appendChild(headerRow);

        // Loch-für-Loch Scorekarte mit ausklappbarem details-Element
        if (p.pars && p.pars.length >= 21 && p.scores && p.scores.length >= 21) {
            const detailsElem = el('details', 'group mt-2 border-t border-slate-100 dark:border-slate-700/60 pt-1.5');
            detailsElem.open = true;

            const summary = el('summary', 'cursor-pointer text-[11px] font-semibold text-blue-700 dark:text-sky-400 hover:text-blue-800 dark:hover:text-sky-300 flex items-center justify-between py-0.5 select-none list-none');
            summary.appendChild(el('span', '', 'Scorekarte (18 Loch)'));
            summary.appendChild(el('span', 'text-xs transition-transform group-open:rotate-180', '▾'));
            detailsElem.appendChild(summary);

            detailsElem.appendChild(renderScorecardTables(p.pars, p.scores));
            card.appendChild(detailsElem);
        }

        playersList.appendChild(card);
    });
}

function renderModalComparison(d, oppTeamName) {
    const container = document.getElementById('modalCompareContainer');
    if (!container) return;
    container.replaceChildren();

    // 1. Teams & Spieler ermitteln
    const muelheimResult = (d.team_results || []).find(r => (r.team_name || '').toLowerCase().includes('mülheim'));
    const oppResult = (d.team_results || []).find(r => r.team_name === oppTeamName);

    let mulPlayers = [];
    if (muelheimResult && Array.isArray(muelheimResult.players) && muelheimResult.players.length > 0) {
        mulPlayers = muelheimResult.players;
    } else if (d.players && Array.isArray(d.players) && d.players.length > 0) {
        mulPlayers = d.players;
    }

    let oppPlayers = [];
    if (oppResult && Array.isArray(oppResult.players) && oppResult.players.length > 0) {
        oppPlayers = oppResult.players;
    } else if (d.players_by_team && Array.isArray(d.players_by_team[oppTeamName])) {
        oppPlayers = d.players_by_team[oppTeamName];
    }

    if (mulPlayers.length === 0 || oppPlayers.length === 0) {
        const emptyBox = el('div', 'p-6 text-center bg-slate-50 dark:bg-slate-900/60 rounded-xl border border-dashed border-slate-300 dark:border-slate-700 text-xs text-slate-500 dark:text-slate-400 my-2');
        const emptyIco = el('div', 'flex justify-center mb-2 text-blue-700 dark:text-sky-400');
        emptyIco.appendChild(svgIcon('flag', 'w-7 h-7'));
        emptyBox.appendChild(emptyIco);
        emptyBox.appendChild(el('div', 'font-bold text-slate-800 dark:text-slate-200 text-sm mb-1', 'Kein direkter Vergleich möglich'));
        emptyBox.appendChild(el('p', 'text-slate-500 dark:text-slate-400', 'Für mindestens eine der Mannschaften liegen an diesem Spieltag keine Einzelspieler-Ergebnisse vor.'));
        container.appendChild(emptyBox);
        return;
    }

    // Sortiere beide Kader nach plus_cr aufsteigend (niedrigste zuerst = Position #1 bis #6; DNS/DQ/NR ans Ende)
    function sortPlayersByCr(list) {
        const streichIdx = getStreicherIndex(list);
        return list
            .map((p, idx) => ({
                player: p,
                val: isNonCountingStatus(p) ? Infinity : (parseScoreOverCr(p.plus_cr) ?? Infinity),
                isStreich: idx === streichIdx,
                idx,
            }))
            .sort((a, b) => {
                if (a.isStreich !== b.isStreich) return a.isStreich ? 1 : -1;
                if (a.val !== b.val) return a.val - b.val;
                return a.idx - b.idx;
            })
            .map(entry => entry.player);
    }
    const sortedMul = sortPlayersByCr(mulPlayers);
    const sortedOpp = sortPlayersByCr(oppPlayers);

    const mulName = muelheimResult?.team_name || 'GC Mülheim';
    const mulShort = getShortTeamName(mulName);
    const oppShort = getShortTeamName(oppTeamName);

    const mulScore = muelheimResult ? parseFloat(muelheimResult.score) : NaN;
    const oppScore = oppResult ? parseFloat(oppResult.score) : NaN;
    const diffScore = (!isNaN(mulScore) && !isNaN(oppScore)) ? (mulScore - oppScore) : null;

    // Ø HCP berechnen
    function calcAvgHcp(players) {
        const valid = players.map(p => parseFloat(p.hcp)).filter(v => !isNaN(v));
        if (valid.length === 0) return '-';
        return (valid.reduce((a, b) => a + b, 0) / valid.length).toFixed(1);
    }
    const mulAvgHcp = calcAvgHcp(sortedMul);
    const oppAvgHcp = calcAvgHcp(sortedOpp);

    // =========================================================================
    // A. VS-Kopfzeile (Mülheim vs. Gegner) im blau-weißen Farbschema
    // =========================================================================
    const vsCard = el('div', 'bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 p-3 sm:p-4 shadow-2xs');
    const vsGrid = el('div', 'grid grid-cols-3 items-center gap-2 text-center');

    // Links: Mülheim
    const mulCol = el('div', 'text-left');
    mulCol.appendChild(el('div', 'text-[10px] font-bold text-slate-500 dark:text-slate-400 uppercase tracking-wider', 'Mülheim'));
    mulCol.appendChild(el('div', 'text-xs sm:text-sm font-extrabold text-blue-700 dark:text-sky-400 truncate', mulShort));
    const mulScoreText = muelheimResult?.score ? `+${muelheimResult.score} ü. CR` : '-';
    mulCol.appendChild(el('div', 'text-xs sm:text-sm font-bold text-slate-900 dark:text-white font-mono mt-0.5', mulScoreText));
    mulCol.appendChild(el('div', 'text-[10px] text-slate-500 dark:text-slate-400 mt-0.5', `${muelheimResult?.points || '-'} Pkt • Ø HCP ${mulAvgHcp}`));
    vsGrid.appendChild(mulCol);

    // Mitte: VS Badge & Schlag-Differenz
    const centerCol = el('div', 'flex flex-col items-center justify-center');
    centerCol.appendChild(el('span', 'text-[10px] font-extrabold text-slate-400 uppercase tracking-widest', 'VS'));
    let diffLabel = '-';
    let diffBadgeCls = 'text-[10px] sm:text-[11px] font-bold px-2 py-0.5 rounded-full border ';
    if (diffScore !== null) {
        if (diffScore < 0) {
            diffLabel = `Mülheim ${diffScore.toFixed(1)}`;
            diffBadgeCls += 'bg-blue-100 dark:bg-blue-950 text-blue-900 dark:text-sky-200 border-blue-200 dark:border-blue-800';
        } else if (diffScore > 0) {
            diffLabel = `Mülheim +${diffScore.toFixed(1)}`;
            diffBadgeCls += 'bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700';
        } else {
            diffLabel = 'Gleichstand (0.0)';
            diffBadgeCls += 'bg-blue-50 dark:bg-blue-950/60 text-blue-700 dark:text-sky-400 border-blue-200 dark:border-blue-800';
        }
    }
    const diffBadge = el('span', `${diffBadgeCls} font-mono mt-1 text-center`, diffLabel);
    centerCol.appendChild(diffBadge);
    vsGrid.appendChild(centerCol);

    // Rechts: Gegner
    const oppCol = el('div', 'text-right');
    oppCol.appendChild(el('div', 'text-[10px] font-bold text-slate-500 dark:text-slate-400 uppercase tracking-wider', 'Gegner'));
    oppCol.appendChild(el('div', 'text-xs sm:text-sm font-extrabold text-slate-900 dark:text-white truncate', oppShort));
    const oppScoreText = oppResult?.score ? `+${oppResult.score} ü. CR` : '-';
    oppCol.appendChild(el('div', 'text-xs sm:text-sm font-bold text-slate-900 dark:text-white font-mono mt-0.5', oppScoreText));
    oppCol.appendChild(el('div', 'text-[10px] text-slate-500 dark:text-slate-400 mt-0.5', `${oppResult?.points || '-'} Pkt • Ø HCP ${oppAvgHcp}`));
    vsGrid.appendChild(oppCol);

    vsCard.appendChild(vsGrid);
    container.appendChild(vsCard);

    // =========================================================================
    // B. Team-Splits & Streich-Puffer Card (Top 5 gewertet)
    // =========================================================================
    const hasScores5 = sortedMul.slice(0, 5).every(p => p.scores && p.scores.length >= 21) &&
                       sortedOpp.slice(0, 5).every(p => p.scores && p.scores.length >= 21);

    const splitsCard = el('div', 'bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 p-3 shadow-2xs');
    const splitsHeader = el('div', 'flex items-center justify-between border-b border-slate-100 dark:border-slate-700/60 pb-1.5 mb-2');
    const splitsTitle = el('span', 'inline-flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200');
    splitsTitle.appendChild(svgIcon('chart', 'w-3.5 h-3.5 text-blue-700 dark:text-sky-400 shrink-0'));
    splitsTitle.appendChild(el('span', '', 'Team-Splits (Top 5 gewertet)'));
    splitsHeader.appendChild(splitsTitle);
    splitsHeader.appendChild(el('span', 'text-[10px] text-slate-400', `${mulShort} vs. ${oppShort}`));
    splitsCard.appendChild(splitsHeader);

    const splitsTable = el('div', 'space-y-1.5 text-xs');

    function makeSplitRow(label, valMul, valOpp) {
        const row = el('div', 'flex items-center justify-between py-1 px-2.5 rounded-lg bg-slate-50 dark:bg-slate-900/40');
        const left = el('span', 'font-mono font-bold text-blue-700 dark:text-sky-400 text-xs w-16 text-left', String(valMul));

        const midDiv = el('div', 'text-center flex-1');
        midDiv.appendChild(el('span', 'text-[11px] text-slate-600 dark:text-slate-300 font-medium', label));
        const numMul = parseFloat(String(valMul).replace('+', ''));
        const numOpp = parseFloat(String(valOpp).replace('+', ''));
        if (!isNaN(numMul) && !isNaN(numOpp)) {
            const diffNum = numMul - numOpp;
            const diffSign = diffNum < 0 ? `${diffNum.toFixed(0)}` : `+${diffNum.toFixed(0)}`;
            const diffClass = diffNum < 0 ? 'text-blue-700 dark:text-sky-400 font-bold' : 'text-slate-500 font-medium';
            midDiv.appendChild(el('span', `text-[10px] ml-1.5 ${diffClass} font-mono`, `(${diffSign})`));
        }

        const right = el('span', 'font-mono font-bold text-slate-800 dark:text-slate-200 text-xs w-16 text-right', String(valOpp));
        row.appendChild(left);
        row.appendChild(midDiv);
        row.appendChild(right);
        return row;
    }

    if (hasScores5) {
        const mulOut = sortedMul.slice(0, 5).reduce((sum, p) => sum + (p.scores[9] || 0), 0);
        const oppOut = sortedOpp.slice(0, 5).reduce((sum, p) => sum + (p.scores[9] || 0), 0);
        splitsTable.appendChild(makeSplitRow('Front 9 (Out)', mulOut, oppOut));

        const mulIn = sortedMul.slice(0, 5).reduce((sum, p) => sum + (p.scores[19] || 0), 0);
        const oppIn = sortedOpp.slice(0, 5).reduce((sum, p) => sum + (p.scores[19] || 0), 0);
        splitsTable.appendChild(makeSplitRow('Back 9 (In)', mulIn, oppIn));
    }

    // Streich-Puffer: Abstand zwischen Platz 5 und Streichergebnis Platz 6 (nur bei numerischen Werten)
    if (sortedMul.length >= 6 && sortedOpp.length >= 6) {
        const mulP5 = parseScoreOverCr(sortedMul[4]?.plus_cr);
        const mulP6 = parseScoreOverCr(sortedMul[5]?.plus_cr);
        const oppP5 = parseScoreOverCr(sortedOpp[4]?.plus_cr);
        const oppP6 = parseScoreOverCr(sortedOpp[5]?.plus_cr);
        if (mulP5 !== null && mulP6 !== null && oppP5 !== null && oppP6 !== null) {
            const mulBuf = Math.max(0, mulP6 - mulP5);
            const oppBuf = Math.max(0, oppP6 - oppP5);
            splitsTable.appendChild(makeSplitRow('Streich-Puffer (P5 - P6)', `+${mulBuf.toFixed(1)}`, `+${oppBuf.toFixed(1)}`));
        }
    }

    splitsCard.appendChild(splitsTable);
    container.appendChild(splitsCard);

    // =========================================================================
    // C. Positions-Duelle (#1 bis #6)
    // =========================================================================
    const duellHeader = el('div', 'flex items-center justify-between pt-1');
    const duellTitle = el('span', 'inline-flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-slate-700 dark:text-slate-200');
    duellTitle.appendChild(svgIcon('compare', 'w-3.5 h-3.5 text-blue-700 dark:text-sky-400 shrink-0'));
    duellTitle.appendChild(el('span', '', 'Positions-Duelle (#1 bis #6)'));
    duellHeader.appendChild(duellTitle);
    duellHeader.appendChild(el('span', 'text-[10px] text-slate-400', 'Tippen für Scorekarten'));
    container.appendChild(duellHeader);

    const maxRows = Math.min(6, Math.max(sortedMul.length, sortedOpp.length));
    for (let i = 0; i < maxRows; i++) {
        const pMul = sortedMul[i];
        const pOpp = sortedOpp[i];
        const isStreich = (i === 5);

        const cardCls = isStreich
            ? 'bg-slate-50/70 dark:bg-slate-900/40 rounded-xl border border-dashed border-slate-300 dark:border-slate-700 p-2.5 opacity-80'
            : 'bg-white dark:bg-slate-800 rounded-xl border border-slate-200 dark:border-slate-700 p-2.5 shadow-2xs';

        const rowCard = el('div', cardCls);

        // Header der Positionszeile
        const topRow = el('div', 'flex items-center justify-between text-[11px] text-slate-400 font-bold mb-1.5 pb-1 border-b border-slate-100 dark:border-slate-700/60');
        topRow.appendChild(el('span', 'text-blue-700 dark:text-sky-400 font-bold', `${mulShort} #${i + 1}`));

        // Differenz in der Mitte
        let diffText = '=';
        let diffCls = 'text-slate-500 font-mono';
        if (pMul && pOpp) {
            const mulVal = parseScoreOverCr(pMul.plus_cr);
            const oppVal = parseScoreOverCr(pOpp.plus_cr);
            if (mulVal !== null && oppVal !== null) {
                const diff = mulVal - oppVal;
                if (diff < 0) {
                    diffText = `${diff.toFixed(1)}`;
                    diffCls = 'text-blue-700 dark:text-sky-400 font-bold font-mono';
                } else if (diff > 0) {
                    diffText = `+${diff.toFixed(1)}`;
                    diffCls = 'text-slate-600 dark:text-slate-300 font-medium font-mono';
                } else {
                    diffText = 'AS (=)';
                }
            } else {
                diffText = '-';
            }
        }
        const badgeCenter = el('div', 'flex items-center gap-1');
        if (isStreich) {
            badgeCenter.appendChild(el('span', 'text-[9px] px-1.5 py-0.2 bg-slate-200 dark:bg-slate-700 text-slate-600 dark:text-slate-300 rounded font-bold uppercase', 'Streicher'));
        }
        badgeCenter.appendChild(el('span', `${diffCls} px-2 py-0.5 rounded-full bg-slate-100 dark:bg-slate-900/60 text-[10px]`, diffText));
        topRow.appendChild(badgeCenter);

        topRow.appendChild(el('span', 'text-slate-600 dark:text-slate-300 font-bold text-right', `${oppShort} #${i + 1}`));
        rowCard.appendChild(topRow);

        // Spieler-Inhalte (2 Spalten: Links Mülheim, Rechts Gegner)
        const playersGrid = el('div', 'grid grid-cols-2 gap-2 text-xs');

        // Spieler Mülheim
        const pMulBox = el('div', 'text-left');
        if (pMul) {
            const mulName = `${pMul.name || ''} ${pMul.familyname || ''}`.trim() || 'Spieler';
            pMulBox.appendChild(el('div', `font-bold ${isStreich ? 'text-slate-600 dark:text-slate-400' : 'text-slate-900 dark:text-white'} truncate`, mulName));
            const mulNum = parseScoreOverCr(pMul.plus_cr);
            const scoreDetail = el('div', `text-[11px] font-mono ${isStreich ? 'text-slate-400 dark:text-slate-500 line-through font-bold' : 'text-blue-700 dark:text-sky-400 font-extrabold'}`);
            scoreDetail.textContent = mulNum !== null ? `${mulNum > 0 ? '+' : ''}${pMul.plus_cr} ü. CR` : (pMul.plus_cr || '-');
            pMulBox.appendChild(scoreDetail);
            pMulBox.appendChild(el('div', `text-[10px] text-slate-500 font-mono${isStreich ? ' line-through' : ''}`, `Brutto: ${pMul.erg_brutto || '-'} • HCP ${pMul.hcp || '-'}`));
        } else {
            pMulBox.appendChild(el('span', 'text-slate-400 text-xs italic', 'Kein Spieler'));
        }
        playersGrid.appendChild(pMulBox);

        // Spieler Gegner
        const pOppBox = el('div', 'text-right');
        if (pOpp) {
            const oppName = `${pOpp.name || ''} ${pOpp.familyname || ''}`.trim() || 'Spieler';
            pOppBox.appendChild(el('div', `font-bold ${isStreich ? 'text-slate-600 dark:text-slate-400' : 'text-slate-900 dark:text-white'} truncate`, oppName));
            const oppNum = parseScoreOverCr(pOpp.plus_cr);
            const scoreDetail = el('div', `text-[11px] font-mono ${isStreich ? 'text-slate-400 dark:text-slate-500 line-through' : 'text-slate-700 dark:text-slate-300'} font-bold`);
            scoreDetail.textContent = oppNum !== null ? `${oppNum > 0 ? '+' : ''}${pOpp.plus_cr} ü. CR` : (pOpp.plus_cr || '-');
            pOppBox.appendChild(scoreDetail);
            pOppBox.appendChild(el('div', `text-[10px] text-slate-500 font-mono${isStreich ? ' line-through' : ''}`, `Brutto: ${pOpp.erg_brutto || '-'} • HCP ${pOpp.hcp || '-'}`));
        } else {
            pOppBox.appendChild(el('span', 'text-slate-400 text-xs italic', 'Kein Spieler'));
        }
        playersGrid.appendChild(pOppBox);

        rowCard.appendChild(playersGrid);

        // Ausklappbare Scorekarten für beide Spieler im Duell
        const hasScorecards = (pMul && pMul.pars && pMul.pars.length >= 21) || (pOpp && pOpp.pars && pOpp.pars.length >= 21);
        if (hasScorecards) {
            const duellDetails = el('details', 'group mt-2 border-t border-slate-100 dark:border-slate-700/60 pt-1.5');
            const summary = el('summary', 'cursor-pointer text-[10px] font-semibold text-blue-700 dark:text-sky-400 hover:text-blue-800 flex items-center justify-between select-none list-none py-0.5');
            summary.appendChild(el('span', '', 'Scorekarten dieses Duells anzeigen'));
            summary.appendChild(el('span', 'transition-transform group-open:rotate-180 text-xs', '▾'));
            duellDetails.appendChild(summary);

            const cardWrapper = el('div', 'space-y-2 mt-1.5');
            if (pMul && pMul.pars && pMul.pars.length >= 21 && pMul.scores && pMul.scores.length >= 21) {
                const wrapM = el('div');
                wrapM.appendChild(el('div', 'text-[10px] font-bold text-blue-700 dark:text-sky-400 mb-0.5', `Scorekarte: ${pMul.name} ${pMul.familyname} (${mulShort})`));
                wrapM.appendChild(renderScorecardTables(pMul.pars, pMul.scores));
                cardWrapper.appendChild(wrapM);
            }
            if (pOpp && pOpp.pars && pOpp.pars.length >= 21 && pOpp.scores && pOpp.scores.length >= 21) {
                const wrapO = el('div');
                wrapO.appendChild(el('div', 'text-[10px] font-bold text-slate-700 dark:text-slate-300 mb-0.5', `Scorekarte: ${pOpp.name} ${pOpp.familyname} (${oppShort})`));
                wrapO.appendChild(renderScorecardTables(pOpp.pars, pOpp.scores));
                cardWrapper.appendChild(wrapO);
            }
            duellDetails.appendChild(cardWrapper);
            rowCard.appendChild(duellDetails);
        }

        container.appendChild(rowCard);
    }
}

function closeModal() {
    const modal = document.getElementById('detailModal');
    if (modal) {
        modal.classList.remove('flex');
        modal.classList.add('hidden');
    }
}

function closeModalOnBackdrop(e) {
    if (e.target.id === 'detailModal') {
        closeModal();
    }
}

function switchModalTab(tabName) {
    currentModalTab = tabName;
    const isTeams = tabName === 'teams';
    const tabTeams = document.getElementById('tabBtnTeams');
    const tabPlayers = document.getElementById('tabBtnPlayers');
    const contentTeams = document.getElementById('tabContentTeams');
    const contentPlayers = document.getElementById('tabContentPlayers');

    if (tabTeams) {
        tabTeams.className = isTeams
            ? 'py-2 px-2 text-xs font-semibold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5'
            : 'py-2 px-2 text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 transition-all inline-flex items-center justify-center gap-1.5 hover:text-slate-900 dark:hover:text-white';
    }
    if (tabPlayers) {
        tabPlayers.className = !isTeams
            ? 'py-2 px-2 text-xs font-semibold rounded-lg bg-blue-700 text-white shadow-xs transition-all inline-flex items-center justify-center gap-1.5 truncate'
            : 'py-2 px-2 text-xs font-semibold rounded-lg text-slate-600 dark:text-slate-300 transition-all inline-flex items-center justify-center gap-1.5 hover:text-slate-900 dark:hover:text-white truncate';
    }
    if (contentTeams) contentTeams.classList.toggle('hidden', !isTeams);
    if (contentPlayers) contentPlayers.classList.toggle('hidden', isTeams);
}

// 7. Initialisierung & Event Listener Bindings
function init() {
    document.getElementById('openShareBtn')?.addEventListener('click', openShareModal);
    document.getElementById('closeShareModalBtn')?.addEventListener('click', closeShareModal);
    document.getElementById('shareModal')?.addEventListener('click', closeShareModalOnBackdrop);
    document.getElementById('copyShareBtn')?.addEventListener('click', copyShareUrl);
    document.getElementById('shareWhatsAppBtn')?.addEventListener('click', shareViaWhatsApp);
    document.getElementById('shareEmailBtn')?.addEventListener('click', shareViaEmail);
    document.getElementById('systemShareBtn')?.addEventListener('click', triggerSystemShare);

    document.getElementById('closeDetailModalBtn')?.addEventListener('click', closeModal);
    document.getElementById('detailModal')?.addEventListener('click', closeModalOnBackdrop);
    document.getElementById('tabBtnTeams')?.addEventListener('click', () => switchModalTab('teams'));
    document.getElementById('tabBtnPlayers')?.addEventListener('click', () => switchModalTab('players'));

    document.getElementById('btnViewSolo')?.addEventListener('click', () => setModalViewMode('solo'));
    document.getElementById('btnViewCompare')?.addEventListener('click', () => setModalViewMode('compare'));

    document.getElementById('toggleAllBtn')?.addEventListener('click', toggleAllTableMatchdays);

    document.getElementById('mainTabLiga')?.addEventListener('click', () => switchMainTab('liga'));
    document.getElementById('mainTabMvp')?.addEventListener('click', () => switchMainTab('mvp'));
    document.getElementById('mainTabCalc')?.addEventListener('click', () => switchMainTab('calc'));
    document.getElementById('calcResetBtn')?.addEventListener('click', resetCalcState);

    document.getElementById('mvpScopeSelector')?.addEventListener('click', (e) => {
        const btn = e.target.closest('button[data-scope]');
        if (btn && btn.dataset.scope) {
            setMvpScope(btn.dataset.scope);
        }
    });

    document.getElementById('mvpMinAppsCheckbox')?.addEventListener('change', (e) => {
        mvpMinAppsPref = !!e.target.checked;
        renderMvpView();
    });

    document.getElementById('yearSelector')?.addEventListener('click', (e) => {
        const btn = e.target.closest('button[data-year]');
        if (btn && btn.dataset.year) {
            setYear(btn.dataset.year);
        }
    });

    document.getElementById('teamSelector')?.addEventListener('click', (e) => {
        const btn = e.target.closest('button[data-team]');
        if (btn && btn.dataset.team) {
            setTeam(btn.dataset.team);
        }
    });

    document.getElementById('standingsTableBody')?.addEventListener('click', (e) => {
        const row = e.target.closest('[data-club-idx]');
        if (row && row.dataset.clubIdx !== undefined) {
            toggleClubMatchdays(row.dataset.clubIdx);
        }
    });

    document.getElementById('matchdaysGrid')?.addEventListener('click', (e) => {
        const card = e.target.closest('[data-day-key]');
        if (card && card.dataset.dayKey) {
            openMatchdayModal(card.dataset.dayKey);
        }
    });

    setYear(currentYear, false);
    setTeam(currentTeam, false);
    renderView();
    if (pendingNoTrackToast) {
        showToast(pendingNoTrackToast, 'check');
        pendingNoTrackToast = null;
    }
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
} else {
    init();
}

// 8. PWA Service Worker Registrierung
if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
        navigator.serviceWorker.register('./sw.js')
            .then((reg) => {
                console.log('[PWA] Service Worker erfolgreich registriert:', reg.scope);
            })
            .catch((err) => {
                console.warn('[PWA] Service Worker Registrierung fehlgeschlagen:', err);
            });
    });
}
"""
    app_file.write_text(app_code.strip() + "\n", encoding="utf-8")
    logger.info(f"App-Logik (app.js) generiert: {app_file}")
    return app_file



# =============================================================================
# CLI
# =============================================================================

def parse_args(args: list[str] | None = None):
    parser = argparse.ArgumentParser(
        description="GV NRW AK 50 Herren Scraper mit Mülheim 1 & 2 und Spielerdetails"
    )
    parser.add_argument(
        "--year",
        default="2026",
        help="Saisonjahr (2024, 2025, 2026, 2027) - Standard: 2026",
    )
    parser.add_argument(
        "--team",
        default="1",
        choices=["1", "2"],
        help="Mannschaft: 1 (GC Mülheim 1) oder 2 (GC Mülheim 2)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Erzwingt Aktualisierung und Deployment auf GitHub Pages, auch wenn der Daten-Hash unverändert ist",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Nur lokale Ausführung: Aktualisiert HTML, PWA und app.js lokal ohne GitHub Pages Deployment",
    )
    parser.add_argument(
        "--skip-unchanged",
        action="store_true",
        help="Überspringt das Neuschreiben der Dateien im --local-Modus, wenn die eingebetteten Daten in index.html unverändert sind",
    )
    parser.add_argument(
        "--scrape-years",
        nargs="+",
        default=None,
        help="Bestimmte Jahre scrapen (z. B. --scrape-years 2026). Standard: alle Jahre 2024-2027",
    )
    return parser.parse_args(args)


# =============================================================================
# PWA (Progressive Web App) Generator Funktionen
# =============================================================================

def create_golf_icon_png(size: int = 192, antialias: bool = True) -> bytes:
    """
    Erzeugt ein Golf-App-Icon im PNG-Format mit reinem Python (zlib, struct, math),
    ohne externe Abhängigkeiten wie Pillow.
    Vereinsblau-Hintergrund (#006eb7), weiße Konturen/Golf-Symbol (Fahne, Loch, Ball, Ring).
    """
    bg = (0, 110, 183)  # #006eb7 (GC Mülheim Vereinsblau)
    fg = (255, 255, 255)

    subsamples = [(-0.25, -0.25), (0.25, -0.25), (-0.25, 0.25), (0.25, 0.25)] if antialias else [(0.0, 0.0)]
    num_samples = len(subsamples)
    inv_size = 1.0 / size

    def test_point(nx: float, ny: float) -> bool:
        # Kreisring / Emblem
        dx = nx - 0.5
        dy = ny - 0.5
        dist_center = math.sqrt(dx * dx + dy * dy)
        if 0.435 <= dist_center <= 0.455:
            return True

        # Fahnenstange: Vertikale Linie bei nx=0.38
        if (abs(nx - 0.38) <= 0.012) and (0.22 <= ny <= 0.74):
            return True

        # Fahnentuch: Dreieck von nx=0.38 bis nx=0.68
        if 0.38 <= nx <= 0.68:
            t = (nx - 0.38) / 0.30
            top_y = 0.22 + 0.11 * t
            bot_y = 0.44 - 0.11 * t
            if top_y <= ny <= bot_y:
                return True

        # Loch / Grün-Basis: Ellipse am Stangenfuß
        dx_b = (nx - 0.38) / 0.11
        dy_b = (ny - 0.74) / 0.025
        if dx_b * dx_b + dy_b * dy_b <= 1.0:
            return True

        # Golfball: Weißer Kreis bei (0.60, 0.70)
        dx_ball = (nx - 0.60) / 0.075
        dy_ball = (ny - 0.70) / 0.075
        if dx_ball * dx_ball + dy_ball * dy_ball <= 1.0:
            return True

        return False

    raw_bytes = bytearray()
    for y in range(size):
        raw_bytes.append(0)  # Filter byte: 0 (None)
        for x in range(size):
            hits = 0
            for sx, sy in subsamples:
                nx = (x + 0.5 + sx) * inv_size
                ny = (y + 0.5 + sy) * inv_size
                if test_point(nx, ny):
                    hits += 1
            if hits == 0:
                raw_bytes.extend(bg)
            elif hits == num_samples:
                raw_bytes.extend(fg)
            else:
                alpha = hits / num_samples
                r = int(bg[0] * (1.0 - alpha) + fg[0] * alpha)
                g = int(bg[1] * (1.0 - alpha) + fg[1] * alpha)
                b = int(bg[2] * (1.0 - alpha) + fg[2] * alpha)
                raw_bytes.extend((r, g, b))

    def make_chunk(chunk_type: bytes, data: bytes) -> bytes:
        content = chunk_type + data
        crc = struct.pack(">I", zlib.crc32(content) & 0xFFFFFFFF)
        return struct.pack(">I", len(data)) + content + crc

    header = b"\x89PNG\r\n\x1a\n"
    ihdr = make_chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
    idat = make_chunk(b"IDAT", zlib.compress(bytes(raw_bytes), 9))
    iend = make_chunk(b"IEND", b"")
    return header + ihdr + idat + iend


def generate_pwa_icons(output_dir: Path | str = ".", force: bool = False) -> dict[str, Path]:
    """
    Stellt die PWA-Icons icon-192.png und icon-512.png im Zielordner bereit.
    Nutzt vorrangig die echten Vereinslogo-Icons aus dem Projektordner.
    Falls sie bereits existieren und force=False ist, bleiben sie erhalten.
    """
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    icon_192_path = out_path / "icon-192.png"
    icon_512_path = out_path / "icon-512.png"

    proj_192 = Path("icon-192.png")
    proj_512 = Path("icon-512.png")

    if force or not icon_192_path.exists() or icon_192_path.stat().st_size == 0:
        if proj_192.exists() and proj_192.resolve() != icon_192_path.resolve() and proj_192.stat().st_size > 0:
            icon_192_path.write_bytes(proj_192.read_bytes())
            logger.info(f"PWA-Vereins-Icon übernommen: {icon_192_path} (192x192)")
        else:
            icon_192_path.write_bytes(create_golf_icon_png(192))
            logger.info(f"PWA-Icon generiert: {icon_192_path} (192x192)")

    if force or not icon_512_path.exists() or icon_512_path.stat().st_size == 0:
        if proj_512.exists() and proj_512.resolve() != icon_512_path.resolve() and proj_512.stat().st_size > 0:
            icon_512_path.write_bytes(proj_512.read_bytes())
            logger.info(f"PWA-Vereins-Icon übernommen: {icon_512_path} (512x512)")
        else:
            icon_512_path.write_bytes(create_golf_icon_png(512))
            logger.info(f"PWA-Icon generiert: {icon_512_path} (512x512)")

    return {"icon-192": icon_192_path, "icon-512": icon_512_path}


def generate_pwa_manifest(output_dir: Path | str = ".") -> Path:
    """
    Erzeugt die Web App Manifest-Datei (manifest.json).
    """
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    manifest_file = out_path / "manifest.json"

    manifest_data = {
        "name": "GC Mülheim AK 50",
        "short_name": "AK 50 Golf",
        "description": "Ergebnisse, Spieltage & Scorekarten AK 50 Herren GC Mülheim",
        "start_url": "./index.html",
        "scope": "./",
        "display": "standalone",
        "orientation": "portrait-primary",
        "background_color": "#ffffff",
        "theme_color": "#006eb7",
        "icons": [
            {
                "src": "icon-192.png",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable",
            },
            {
                "src": "icon-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable",
            },
        ],
    }

    manifest_file.write_text(json.dumps(manifest_data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"PWA-Manifest generiert: {manifest_file}")
    return manifest_file


def generate_pwa_service_worker(output_dir: Path | str = ".") -> Path:
    """
    Erzeugt die Service Worker-Datei (sw.js) mit Network-First-Strategie.
    Aktuelle Daten werden online stets live vom Netlify-Server bezogen.
    Nur bei Verbindungsabbruch / Offline wird auf den Cache zurückgegriffen.
    """
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    sw_file = out_path / "sw.js"

    sw_code = """// Service Worker für GC Mülheim AK 50 PWA
// Strategie: Network-First (nur Same-Origin, immer frische Daten, Cache als Offline-Fallback)

const CACHE_NAME = 'gcmh-ak50-v15';
const ASSETS_TO_CACHE = [
    './',
    './index.html',
    './ergebnisse.html',
    './app.js',
    './styles.css',
    './manifest.json',
    './icon-192.png',
    './icon-512.png'
];

self.addEventListener('install', (event) => {
    event.waitUntil(
        caches.open(CACHE_NAME).then((cache) => {
            return cache.addAll(ASSETS_TO_CACHE).catch((err) => {
                console.warn('[SW] Vorab-Caching Warnung:', err);
            });
        }).then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', (event) => {
    event.waitUntil(
        caches.keys().then((keys) => {
            return Promise.all(
                keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key))
            );
        }).then(() => self.clients.claim())
    );
});

// Network-First Strategie: Nur Same-Origin-GETs abfangen (Drittanbieter-Requests unberührt lassen)
self.addEventListener('fetch', (event) => {
    if (event.request.method !== 'GET') return;

    let reqUrl;
    try {
        reqUrl = new URL(event.request.url);
    } catch (e) {
        return;
    }
    if (reqUrl.origin !== self.location.origin) return;

    event.respondWith(
        fetch(event.request)
            .then((networkResponse) => {
                if (networkResponse && networkResponse.status === 200 && networkResponse.type === 'basic') {
                    const responseClone = networkResponse.clone();
                    caches.open(CACHE_NAME).then((cache) => {
                        cache.put(event.request, responseClone);
                    });
                }
                return networkResponse;
            })
            .catch(() => {
                return caches.match(event.request).then((cachedResponse) => {
                    if (cachedResponse) {
                        return cachedResponse;
                    }
                    if (event.request.mode === 'navigate') {
                        return caches.match('./index.html') || caches.match('./ergebnisse.html');
                    }
                    return Response.error();
                });
            })
    );
});
"""
    sw_file.write_text(sw_code.strip() + "\n", encoding="utf-8")
    logger.info(f"PWA-Service-Worker generiert: {sw_file}")
    return sw_file


def generate_pwa_files(output_dir: Path | str = ".") -> dict[str, Path]:
    """
    Stellt sicher, dass alle PWA-Komponenten (app.js, Icons, manifest.json, sw.js)
    im Zielverzeichnis existieren.
    """
    target = Path(output_dir)
    target.mkdir(parents=True, exist_ok=True)

    app_js = generate_app_js(target)
    icons = generate_pwa_icons(target)
    manifest = generate_pwa_manifest(target)
    sw = generate_pwa_service_worker(target)

    return {
        "app_js": app_js,
        "icon-192": icons["icon-192"],
        "icon-512": icons["icon-512"],
        "manifest": manifest,
        "sw": sw,
    }


def compute_data_hash(data: Any) -> str:
    """
    Berechnet einen deterministischen SHA-256 Hash über das serialisierte Daten-Dictionary
    (sort_keys=True), um inhaltliche Änderungen der Ligadaten zuverlässig zu erkennen.
    """
    serialized = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def extract_dataset_from_html(filepath: Path | str) -> dict[str, Any] | None:
    """
    Liest den eingebetteten JSON-Datensatz (#golf-data) aus einer bestehenden HTML-Datei
    aus (z. B. als Merge-Basis für --scrape-years in GitHub Actions ohne data_muelheim.json).
    """
    path = Path(filepath)
    if not path.exists():
        return None
    try:
        content = path.read_text(encoding="utf-8")
        marker = '<script id="golf-data" type="application/json">'
        start = content.find(marker)
        if start == -1:
            return None
        start += len(marker)
        end = content.find("</script>", start)
        if end == -1:
            return None
        raw_json = content[start:end].strip().replace("<\\/", "</")
        if not raw_json:
            return None
        data = json.loads(raw_json)
        return data if isinstance(data, dict) else None
    except Exception as e:
        logger.warning(f"Konnte Datensatz aus {path} nicht lesen: {e}")
        return None


def extract_dataset_hash_from_html(filepath: Path | str) -> str | None:
    """
    Liest den eingebetteten JSON-Datensatz (#golf-data) aus einer bestehenden HTML-Datei
    und berechnet dessen SHA-256-Hash (z. B. für GitHub Actions ohne .last_deploy_hash).
    """
    data = extract_dataset_from_html(filepath)
    return compute_data_hash(data) if data is not None else None


def deploy_to_github(
    html_path: Path | str = "ergebnisse.html",
    token: str = GITHUB_TOKEN,
    user: str = GITHUB_USER,
    repo: str = GITHUB_REPO,
    branch: str = "main",
) -> dict[str, Any] | None:
    """
    Lädt die Web-App-Dateien für GitHub Pages per GitHub REST API (PUT /repos/{user}/{repo}/contents/{path})
    in den Branch 'main' hoch.

    Zu übertragende Dateien:
    - ergebnisse.html (als index.html für GitHub Pages Root)
    - manifest.json
    - sw.js
    - icon-192.png
    - icon-512.png

    Vor jedem Upload wird ein GET auf die GitHub REST API ausgeführt, um den SHA-Hash
    bereits existierender Dateien abzufragen (erforderlich für Updates).
    Entspricht der SHA-Wert auf GitHub exakt dem lokalen Git-Blob-SHA, wird der Upload
    übersprungen, um redundante Commits zu vermeiden.
    """
    if not token:
        print("\n[-] GitHub-Deployment Fehler: Kein GITHUB_TOKEN in .env gefunden.")
        return None

    if not user or not repo:
        print("\n[!] GitHub-Deployment übersprungen: Bitte konfiguriere GITHUB_USER und GITHUB_REPO.")
        return None

    path = Path(html_path)
    if not path.exists():
        print(f"\n[-] GitHub-Deployment Fehler: Datei '{path}' nicht gefunden.")
        return None

    print(f"\n[+] Starte GitHub Pages Deployment auf {user}/{repo} (Branch: {branch})...")

    base_dir = path.parent if path.parent.is_dir() else Path(".")

    # PWA-Dateien sicherstellen
    generate_pwa_files(base_dir)

    upload_map: dict[str, Path] = {
        "index.html": path,
        "app.js": base_dir / "app.js",
        "manifest.json": base_dir / "manifest.json",
        "sw.js": base_dir / "sw.js",
        "icon-192.png": base_dir / "icon-192.png",
        "icon-512.png": base_dir / "icon-512.png",
    }
    for optional_asset in ("styles.css", "robots.txt"):
        asset_path = base_dir / optional_asset
        if asset_path.exists():
            upload_map[optional_asset] = asset_path

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": user or "GVNRW-Scraper",
    }

    uploaded_files: dict[str, Any] = {}
    has_errors = False

    for remote_name, local_file in upload_map.items():
        if not local_file.exists():
            fallback = Path(local_file.name)
            if fallback.exists():
                local_file = fallback
            else:
                print(f"    [-] Datei '{local_file}' nicht gefunden, überspringe...")
                has_errors = True
                continue

        raw_bytes = local_file.read_bytes()
        # Git-Blob-SHA berechnen: sha1("blob <size>\0<bytes>")
        git_blob_sha = hashlib.sha1(
            f"blob {len(raw_bytes)}\0".encode("ascii") + raw_bytes
        ).hexdigest()

        # 1. GET auf GitHub Contents API, um bestehenden SHA zu ermitteln
        api_url = f"https://api.github.com/repos/{user}/{repo}/contents/{remote_name}?ref={branch}"
        existing_sha = None

        try:
            get_res = safe_request_get(
                api_url, headers=headers, timeout=20, raise_for_status=False
            )
            if get_res.status_code == 200:
                existing_sha = get_res.json().get("sha")
            elif get_res.status_code != 404:
                print(f"    [!] Hinweis bei GET {remote_name}: HTTP {get_res.status_code}")
        except Exception as e:
            print(f"    [-] Fehler beim Abfragen von {remote_name}: {e}")
            has_errors = True
            continue

        # Wenn der Hash auf GitHub identisch ist, Upload überspringen
        if existing_sha and existing_sha == git_blob_sha:
            print(f"    * {remote_name}: Bereits aktuell auf GitHub ({existing_sha[:7]}), kein Upload nötig.")
            uploaded_files[remote_name] = {"sha": existing_sha, "status": "unchanged"}
            continue

        # 2. PUT auf GitHub Contents API
        put_url = f"https://api.github.com/repos/{user}/{repo}/contents/{remote_name}"
        b64_content = base64.b64encode(raw_bytes).decode("ascii")
        commit_message = (
            f"Update {remote_name} via GV NRW Scraper"
            if existing_sha
            else f"Add {remote_name} via GV NRW Scraper"
        )
        payload: dict[str, Any] = {
            "message": commit_message,
            "content": b64_content,
            "branch": branch,
        }
        if existing_sha:
            payload["sha"] = existing_sha

        try:
            put_res = requests.put(put_url, headers=headers, json=payload, timeout=30)
            if put_res.status_code in (200, 201):
                res_data = put_res.json()
                new_commit_sha = (
                    res_data.get("commit", {}).get("sha", "")[:7]
                    or res_data.get("content", {}).get("sha", "")[:7]
                )
                action = "aktualisiert" if put_res.status_code == 200 else "erstellt"
                print(f"    * {remote_name}: Erfolgreich {action} (Commit: {new_commit_sha})")
                uploaded_files[remote_name] = {
                    "sha": res_data.get("content", {}).get("sha"),
                    "commit": new_commit_sha,
                    "status": action,
                }
            else:
                has_errors = True
                print(f"    [-] Fehler beim Upload von {remote_name}: HTTP {put_res.status_code}")
                try:
                    err_detail = put_res.json().get("message", put_res.text)
                    print(f"        Detail: {err_detail}")
                except Exception:
                    print(f"        Detail: {put_res.text}")
        except Exception as e:
            has_errors = True
            print(f"    [-] Verbindungsfehler bei Upload von {remote_name}: {e}")

    live_url = f"https://{user}.github.io/{repo}/"
    if not has_errors and uploaded_files:
        print("====================================================================")
        print("🚀 GitHub Pages Deployment ERFOLGREICH!")
        print(f"Öffentlicher Weblink: {live_url}")
        print("====================================================================")
        return {
            "url": live_url,
            "files": uploaded_files,
        }
    elif uploaded_files:
        print(f"[!] GitHub Pages Deployment mit Teil-Erfolg abgeschlossen: {live_url}")
        return {
            "url": live_url,
            "files": uploaded_files,
        }
    else:
        print("[-] GitHub Pages Deployment fehlgeschlagen.")
        return None


def main():
    args = parse_args()
    force_deploy = bool(getattr(args, "force", False) or "--force" in sys.argv)
    is_local = bool(getattr(args, "local", False) or "--local" in sys.argv)
    skip_unchanged = bool(
        getattr(args, "skip_unchanged", False) or "--skip-unchanged" in sys.argv
    )

    scraper = GVNRWScraper()

    print("=" * 68)
    print("Golfverband NRW (GV NRW) - AK 50 Herren Scraper")
    print("Interaktive Ansicht für GC Mülheim 1 & GC Mülheim 2")
    print("=" * 68)

    # Prüfe auf bestehenden Deploy-Hash
    hash_file = Path(".last_deploy_hash")
    last_deploy_hash = None
    if hash_file.exists():
        try:
            last_deploy_hash = hash_file.read_text(encoding="utf-8").strip()
        except Exception as e:
            logger.warning(f"Konnte .last_deploy_hash nicht lesen: {e}")

    json_path = Path("data_muelheim.json")
    scrape_years = getattr(args, "scrape_years", None)
    years_to_scrape = scrape_years if scrape_years else ["2024", "2025", "2026", "2027"]
    print(f"\n[+] Lade Datensatz für Jahre ({', '.join(years_to_scrape)}) für Mülheim 1 & 2...")
    try:
        scraped_data = scraper.fetch_complete_muelheim_dataset(
            years=years_to_scrape
        )
        if scrape_years:
            existing_data: dict[str, Any] | None = None
            if json_path.exists():
                try:
                    loaded = json.loads(json_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing_data = loaded
                except Exception:
                    existing_data = None
            if existing_data is None:
                existing_data = extract_dataset_from_html("index.html")
            if existing_data is not None:
                existing_data.update(scraped_data)
                dataset = existing_data
            else:
                dataset = scraped_data
        else:
            dataset = scraped_data
    except Exception as e:
        if is_local and json_path.exists():
            logger.warning(f"Konnte Live-Daten nicht laden ({e}), verwende bestehende data_muelheim.json...")
            dataset = json.loads(json_path.read_text(encoding="utf-8"))
        elif is_local:
            fallback_html_data = extract_dataset_from_html("index.html")
            if fallback_html_data is not None:
                logger.warning(f"Konnte Live-Daten nicht laden ({e}), verwende bestehende index.html...")
                dataset = fallback_html_data
            else:
                raise
        else:
            raise

    # Not-Aus Plausibilitätsprüfung (Priorität 4)
    is_plausible, plausibility_error = validate_dataset_plausibility(dataset)
    if not is_plausible:
        print("\n" + "!" * 68)
        print(f"[-] NOT-AUS AKTIVIERT: {plausibility_error}")
        print("[-] Abbruch ohne Schreiben von data_muelheim.json, ergebnisse.html, app.js oder GitHub-Upload.")
        print("!" * 68)
        return

    new_hash = compute_data_hash(dataset)
    if last_deploy_hash is None:
        last_deploy_hash = extract_dataset_hash_from_html("index.html")
    data_changed = (last_deploy_hash is None or last_deploy_hash != new_hash)
    index_exists = Path("index.html").exists()
    html_exists = index_exists and Path("ergebnisse.html").exists()

    # 1. JSON Export & PWA / HTML Generierung
    # Bei --skip-unchanged (z. B. GitHub Actions Cron) nur schreiben, wenn Daten sich geändert haben oder index.html fehlt
    if skip_unchanged:
        should_update_files = data_changed or not index_exists or force_deploy
    else:
        should_update_files = data_changed or not html_exists or force_deploy or is_local

    if should_update_files:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(dataset, f, ensure_ascii=False, indent=2)
        print(f"[+] Datensatz gespeichert in: {json_path} (Hash: {new_hash[:10]})")

        generate_pwa_files()
        print("[+] PWA-Assets bereitgestellt (app.js, manifest.json, sw.js, icon-192.png, icon-512.png)")

        current_time_str = datetime.now().strftime("%d.%m.%Y, %H:%M Uhr")
        index_path = Path("index.html")
        scraper.generate_interactive_mobile_html(
            dataset, filepath=index_path, timestamp=current_time_str
        )
        html_bytes = index_path.read_bytes()
        Path("ergebnisse.html").write_bytes(html_bytes)
        Path("mobile_view.html").write_bytes(html_bytes)
        print(
            f"[+] 'index.html' (sowie 'ergebnisse.html' & 'mobile_view.html') "
            f"generiert mit Zeitstempel: {current_time_str}"
        )
    else:
        print(f"[i] Ligadaten unverändert (Hash: {new_hash[:10]}). Bestehende HTML-Dateien werden verwendet.")

    # 2. Konsolenausgabe für das gewählte Jahr und Team
    chosen_year = args.year
    chosen_team = args.team
    team_data = dataset.get(chosen_year, {}).get(chosen_team)

    if team_data:
        print(f"\n====================================================================")
        print(f"AK 50 Herren {chosen_year} • GC Mülheim {chosen_team} ({team_data.get('group_name')})")
        print(f"====================================================================")
        print(f"{'Rang':<6} {'Club':<30} {'Punkte':<8} {'Ø > CR'}")
        print("-" * 55)
        for t in team_data.get("teams", []):
            mark = " <--" if "mülheim" in t["club"].lower() else ""
            print(f"{t['rank']:<6} {t['club']:<30} {t['points']:<8} {t['avg_cr']}{mark}")

        print("\nSpieltage & Spielorte:")
        for day_name, d in team_data.get("matchdays_details", {}).items():
            venue_info = f" ({d['venue']})" if d.get("venue") else ""
            date_info = f" am {d['date']}" if d.get("date") else ""
            tag = " [Ausgefallen / Entfallen]" if d.get("is_canceled") else (" [Nachholspieltag]" if d.get("is_rescheduled") else "")
            print(f"  * {day_name}{date_info}{venue_info}{tag}")
            if d.get("is_canceled"):
                print(f"      (Spieltag fand nicht statt / wurde am 19.09. nachgeholt)")
            elif d.get("team_results"):
                for tr in d["team_results"]:
                    if "mülheim" in tr["team_name"].lower() and tr.get("points"):
                        print(f"      Mülheim Score: {tr['score']} | Punkte: {tr['points']} (Tagestranging: #{tr['rank']})")

    print(f"\n[+] Fertig! 'index.html' und 'ergebnisse.html' liegen im aktuellen Verzeichnis.")

    # 3. Deployment auf GitHub Pages
    github_result = None

    if is_local:
        print("\n[+] Lokaler Modus aktiv (--local): GitHub Pages Deployment übersprungen.")
        if should_update_files:
            print("[+] Lokale Web-App aktualisiert: index.html, ergebnisse.html & app.js")
        else:
            print("[i] Lokale Web-App unverändert gelassen (--skip-unchanged).")
    elif data_changed or force_deploy:
        if force_deploy and not data_changed:
            print("\n[+] Option --force aktiv: GitHub Pages Deployment wird trotz unveränderter Daten erzwungen.")
        else:
            print("\n[+] Neue Daten vorhanden: Starte automatisches GitHub Pages Deployment...")

        try:
            github_result = deploy_to_github(html_path="index.html")
            if github_result:
                try:
                    hash_file.write_text(new_hash, encoding="utf-8")
                    print(f"[+] Deploy-Hash erfolgreich in .last_deploy_hash gespeichert ({new_hash[:10]}).")
                except Exception as e:
                    logger.warning(f"Konnte .last_deploy_hash nicht speichern: {e}")
        except Exception as e:
            print(f"[-] Unerwarteter Fehler bei deploy_to_github: {e}")
    else:
        print("\n[i] Keine neuen Daten vorhanden (Hash unverändert). Deployment übersprungen.")
        print("[i] Hinweis: Verwende '--force', um das Deployment manuell zu erzwingen.")

    # 4. Ausgabe der Live-URL
    print("\n" + "=" * 68)
    if is_local:
        local_path = Path("index.html").resolve()
        print("🌐 LOKALE DATEI:")
        print(f"  * Browser-Pfad: file:///{local_path}")
        print(f"  * Remote-URL:   https://{GITHUB_USER}.github.io/{GITHUB_REPO}/ (nicht aktualisiert)")
    else:
        print("🌐 LIVE-URL:")
        gh_url = f"https://{GITHUB_USER}.github.io/{GITHUB_REPO}/"
        if github_result:
            print(f"  * GitHub Pages: {gh_url} (Aktiv aktualisiert)")
        else:
            print(f"  * GitHub Pages: {gh_url}")
    print("=" * 68)


if __name__ == "__main__":
    main()
