"""
StaticAssetDownloader.py

Reads every URL stored in the static_assets table, downloads the file via an
authenticated requests.Session (cookies extracted from the browser after login),
and saves it under save_dir/ mirroring the URL path exactly.

Authenticated assets fall back to same-origin browser fetch on access errors.

Extension rules
---------------
  URL already ends with a filename extension (.png, .zip …)
      → saved at exact path, extension unchanged

  URL ends with a bare image ID (no extension)
      → saved at exact path with no extension added (e.g. …/image/5779054965817344)

Deduplication
-------------
  A Python set tracks every URL already downloaded within this run.
  On restart, existence of the file on disk is checked first, so
  previously downloaded files are never re-fetched.

Usage
-----
    python -m src.Utility.StaticAssetDownloader <path/to/educative_scraper.db>
    python -m src.Utility.StaticAssetDownloader          # auto-discover db
"""

import asyncio
import base64
import configparser
import json
import sqlite3
import sys
from pathlib import Path
import requests
from selenium.common.exceptions import InvalidSessionIdException, WebDriverException

from src.Common.Constants import constants
from src.Main.LoginAccount import LoginAccount
from src.Utility.BrowserUtility import BrowserUtility
from src.Utility.OSUtility import OSUtility
from src.Utility.UrlUtility import UrlUtility
from src.Logging.Logger import Logger


# ── Helpers ───────────────────────────────────────────────────────────────── #

def _load_config_json() -> dict:
    """Build a configJson dict from the user's config.ini (same keys as GUI)."""
    cfg = configparser.ConfigParser()
    cfg.read(constants.defaultConfigPath)
    s = cfg["ScraperConfig"]

    def _bool(key):
        return s.get(key, "false").strip().lower() == "true"

    return {
        "userDataDir":        s.get("userdatadir", "UserData0"),
        "headless":           _bool("headless"),
        "courseUrlsFilePath": s.get("courseurlsfilepath", ""),
        "saveDirectory":      s.get("savedirectory", "."),
        "logger":             s.get("logger", "INFO"),
        "moduleType":         s.get("moduletype", "COURSE-PATH"),
        "isProxy":            _bool("isproxy"),
        "proxy":              s.get("proxy", ""),
        "scraperType":        s.get("scrapertype", "API-JSON-Scraper"),
        "scrapingMethod":     s.get("scrapingmethod", "SingleFile-HTML"),
        "fileType":           s.get("filetype", "html"),
        "ucdriver":           _bool("ucdriver"),
        "binaryversion":      s.get("binaryversion", "116"),
        "autoresume":         _bool("autoresume"),
        "autofixtextfile":    _bool("autofixtextfile"),
        "blockscraper":       _bool("blockscraper"),
        "autonext":           _bool("autonext"),
        "overwrite":          _bool("overwrite"),
        "useExtension":       _bool("useExtension"),
        "retryFailedUrls":    _bool("retryfailedurls"),
    }


def resolve_db_path(config_json: dict = None, db_path: str = None) -> str:
    if db_path:
        p = Path(db_path)
        if not p.exists():
            raise FileNotFoundError(f"Error: database not found at '{p}'")
        return str(p)

    cfg = config_json or _load_config_json()
    save_dir = Path(cfg.get("saveDirectory", "."))
    from_save_dir = save_dir / "educative_scraper.db"
    if from_save_dir.exists():
        return str(from_save_dir)

    default = Path(constants.defaultConfigPath).parent.parent / "downloaded_files" / "educative_scraper.db"
    if default.exists():
        return str(default)

    fallback = Path(__file__).resolve().parent.parent.parent / "downloaded_files" / "educative_scraper.db"
    if fallback.exists():
        return str(fallback)

    raise FileNotFoundError(
        "Usage: python -m src.Utility.StaticAssetDownloader <path/to/educative_scraper.db>\n"
        f"Could not find DB in saveDirectory ('{from_save_dir}'), default ('{default}'), or fallback ('{fallback}')."
    )


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def _url_path(url: str) -> str:
    """Extract the path portion of a URL without using urlparse.

    urlparse treats ';' as a path-parameter separator and silently removes it
    from .path, which corrupts filenames like '5900909211549696;'.
    Manual splitting avoids that.
    """
    try:
        after_scheme = url.split("://", 1)[1]          # strip scheme
        raw_path = after_scheme.split("/", 1)[1]        # strip host
        return raw_path.split("?")[0].split("#")[0]     # strip query + fragment
    except IndexError:
        return url


def _file_path_for_url(url: str, save_dir: Path) -> Path:
    """
    Map a full URL to a local path under save_dir, mirroring the URL path exactly.

    URL with     extension:  .../image/123/file.zip  → save_dir/api/.../image/123/file.zip
    URL without  extension:  .../image/123456789     → save_dir/api/.../image/123456789
    URL with trailing ';':   .../image/123456789;    → save_dir/api/.../image/123456789;
    """
    path = _url_path(url)
    if path.startswith("udata/"):
        import urllib.parse
        path = urllib.parse.unquote(path)
        path = "api/" + path
    return save_dir / path


def _detect_base_url_from_db(conn: sqlite3.Connection) -> str:
    try:
        row = conn.execute("SELECT url FROM courses WHERE url IS NOT NULL LIMIT 1").fetchone()
        if row and row[0]:
            return UrlUtility.getBaseUrl(row[0])
    except Exception:
        pass
    return UrlUtility.DEFAULT_BASE_URL


def _close_browser(browser_utils):
    try:
        asyncio.get_event_loop().run_until_complete(browser_utils.shutdownChromeViaWebsocket())
    except Exception:
        pass


def _fetch_with_reconnect(browser, url, base_url, login, logger):
    try:
        return _fetch_browser_once(browser, url, base_url, login, logger)
    except requests.RequestException as exc:
        logger.warning(f"Browser fetch failed for {url}: {exc}. Retrying once.")
        return _fetch_browser_once(browser, url, base_url, login, logger)


def _fetch_browser_once(browser, url, base_url, login, logger):
    try:
        return _browser_asset(browser, url)
    except WebDriverException as exc:
        disconnected = isinstance(exc, InvalidSessionIdException) or any(
            msg in str(exc).lower() for msg in ("not connected to devtools", "invalid session id")
        )
        reconnect = getattr(browser, "reconnect", None)
        if not disconnected or not callable(reconnect):
            raise

    logger.warning("Chrome session disconnected. Reconnecting once to retry the current asset.")
    try:
        reconnect()
        browser.set_script_timeout(60)
        browser.set_page_load_timeout(30)
        browser.get(base_url)
        login.checkIfLoggedIn(headless_wait_seconds=15)
    except Exception as exc:
        raise WebDriverException(f"Could not restore signed-in Chrome session: {exc}") from exc
    return _browser_asset(browser, url)


def _browser_asset(browser, url):
    result = browser.execute_async_script("""
        const [url, done] = arguments;
        fetch(url, {mode: 'same-origin', credentials: 'same-origin',
                    signal: AbortSignal.timeout(25000)})
          .then(async response => {
            const type = response.headers.get('content-type') || '';
            if (response.status !== 200 || type.includes('text/html'))
                return done({status: response.status, type});
            const reader = new FileReader();
            reader.onload = () => done({status: 200, type, data: reader.result.split(',')[1]});
            reader.onerror = () => done({error: "FileReader failed"});
            reader.readAsDataURL(await response.blob());
          }).catch(err => done({error: err.name + ": " + err.message}));
    """, url)
    if not result:
        raise requests.RequestException("Browser fetch failed")
    if result.get("error"):
        raise requests.RequestException(result["error"])
    response = requests.Response()
    response.status_code = result["status"]
    response.headers["Content-Type"] = result["type"]
    response._content = base64.b64decode(result.get("data", ""))
    return response


def _build_session(browser, base_url: str = None) -> requests.Session:
    """
    Extract all cookies from the authenticated browser and load them into a
    requests.Session. Also sets a realistic User-Agent and Referer so the
    API doesn't reject the request.
    """
    base = UrlUtility.getBaseUrl(base_url)
    session = requests.Session()
    for cookie in browser.get_cookies():
        session.cookies.set(
            cookie["name"],
            cookie["value"],
            domain=cookie.get("domain", ""),
        )
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/116.0.0.0 Safari/537.36"
        ),
        "Referer": f"{base}/",
        "Accept": "*/*",
    })
    return session

def _normalize_educative_api_url(raw_url, base_url: str = None) -> str:
    normalized = UrlUtility.normalizeApiUrl(raw_url, base_url=base_url, include_udata=True)
    if normalized and base_url and "://" in normalized:
        target_base = UrlUtility.getBaseUrl(base_url)
        after_scheme = normalized.split("://", 1)[1]
        path_and_query = "/" + after_scheme.split("/", 1)[1] if "/" in after_scheme else ""
        normalized = f"{target_base}{path_and_query}"
    return normalized


def _resolve_url_entry(entry, save_dir: Path, base_url: str = None):
    """Normalise an assets_json entry into a (key, fetch_url, dest, use_session) tuple.

    Two entry shapes are supported:
      - Plain string  — a /api/ URL from any standard component type.
                        Fetched via the authenticated session.
      - [local_path, download_url]  — a D2Diagram pair written by the extractor.
        local_path : the /api/educative-d2-diagrams/... save path
        download_url : the public GCS URL to fetch from (no auth needed)

    Returns None if the entry cannot be resolved to a valid asset.
    """
    if isinstance(entry, list) and len(entry) == 2:
        local_path, download_url = entry
        if not (local_path and download_url):
            return None
        dest = save_dir / local_path.lstrip("/")
        return (local_path, download_url, dest, False)  # use_session=False (public GCS)

    # Plain URL string — must be a valid educative/devpath /api/ URL
    normalized = _normalize_educative_api_url(entry, base_url=base_url)
    if not normalized:
        return None
    dest = _file_path_for_url(normalized, save_dir)
    return (normalized, normalized, dest, True)  # use_session=True


# ── DB helpers for failed_urls ───────────────────────────────────────────── #

def _ensure_failed_urls_table(conn: sqlite3.Connection):
    """Create the failed_urls table if it doesn't exist."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS failed_urls (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            status_code INTEGER NOT NULL,
            url         TEXT    NOT NULL,
            recorded_at TEXT    NOT NULL,
            UNIQUE(url)
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_failed_urls_status ON failed_urls(status_code);")
    conn.commit()


def _load_failed_urls(conn: sqlite3.Connection) -> set:
    """Return the set of URLs already recorded as failed."""
    rows = conn.execute("SELECT url FROM failed_urls").fetchall()
    return {row["url"] for row in rows}


def _record_failed_url(conn: sqlite3.Connection, status_code: int, url: str):
    """Persist a failed URL with its status code. Upserts on conflict."""
    from datetime import datetime
    conn.execute(
        """
        INSERT INTO failed_urls (status_code, url, recorded_at)
        VALUES (?, ?, ?)
        ON CONFLICT(url) DO UPDATE SET
            status_code = excluded.status_code,
            recorded_at = excluded.recorded_at
        """,
        (status_code, url, datetime.utcnow().isoformat()),
    )
    conn.commit()


def get_failed_urls_map(db_path: str) -> dict:
    """Return a dict mapping status_code -> list[url] for all recorded failures."""
    conn = _connect(db_path)
    _ensure_failed_urls_table(conn)
    rows = conn.execute("SELECT status_code, url FROM failed_urls ORDER BY status_code, url").fetchall()
    conn.close()
    result: dict = {}
    for row in rows:
        sc = row["status_code"]
        result.setdefault(sc, []).append(row["url"])
    return result


# ── Core download logic ───────────────────────────────────────────────────── #

def download_all(db_path: str, config_json: dict, progress_queue=None, retry_failed: bool = False):
    logger   = Logger(config_json, "StaticAssetDownloader").logger
    save_dir = Path(config_json["saveDirectory"])

    conn = _connect(db_path)
    _ensure_failed_urls_table(conn)

    # Preserve unattempted failures when a retry is interrupted.
    known_failed_urls = set() if retry_failed else _load_failed_urls(conn)
    if known_failed_urls:
        logger.info(f"Skipping {len(known_failed_urls)} previously-failed URL(s) (set retry_failed=True to retry).")
        print(f"Skipping {len(known_failed_urls)} previously-failed URL(s).")

    rows = conn.execute(
        "SELECT course_id, topic_index, assets_json FROM static_assets ORDER BY course_id, topic_index"
    ).fetchall()

    if not rows:
        print("No rows found in static_assets. Run StaticAssetExtractor first.")
        conn.close()
        return

    logger.info(f"Found {len(rows)} topic row(s) in static_assets.")
    print(f"Found {len(rows)} topic row(s) in static_assets.")

    base_url = _detect_base_url_from_db(conn)

    # Build the global unique key set once for progress and final totals.
    # Both plain educative URLs and D2Diagram [local_path, gcs_url] pairs
    # are normalised via _resolve_url_entry.
    unique_urls: set = set()
    for row in rows:
        try:
            assets = json.loads(row["assets_json"])
        except json.JSONDecodeError:
            continue

        for url_entries in assets.values():
            for entry in url_entries:
                resolved = _resolve_url_entry(entry, save_dir, base_url=base_url)
                if resolved:
                    unique_urls.add(resolved[0])  # key

    total_urls = len(unique_urls)
    logger.info(f"Total unique URL(s) to resolve: {total_urls}")
    print(f"Total unique URL(s) to resolve: {total_urls}")

    if progress_queue:
        progress_queue.put(("color", "green"))
        progress_queue.put(("max-topic", len(rows)))
        progress_queue.put(("progress-topic", 0))
        progress_queue.put(("max-course", total_urls))
        progress_queue.put(("progress-course", 0))

    # ── Start browser, log in, extract cookies, keep browser available for authenticated fallback ── #
    browserUtils = BrowserUtility(config_json)
    loginUtils   = LoginAccount(config_json)
    osUtils      = OSUtility(config_json)

    browser = browserUtils.loadBrowser()
    browserUtils.browser = browser
    loginUtils.browser   = browser
    browser.set_window_size(1920, 1080)

    try:
        browser.get(base_url)
        osUtils.sleep(3)
        loginUtils.checkIfLoggedIn()
        active_base_url = UrlUtility.getBaseUrl(browser.current_url, default=base_url)
        session = _build_session(browser, base_url=active_base_url)
        logger.info(f"Extracted {len(browser.get_cookies())} cookies from browser session ({active_base_url})")
    except Exception as e:
        logger.error(f"Login / cookie extraction failed: {e}")
        conn.close()
        _close_browser(browserUtils)
        raise
    consecutive_fetch_errors = 0
    consecutive_denials = 0
    browser_mode = False
    pending = set()
    skipped_previous = 0
    downloaded_set: set = set()   # cross-row dedup (same URL referenced by multiple topics)
    already_in_disk = 0
    downloaded    = 0
    skipped       = 0
    skipped_dup   = 0
    skipped_404   = 0
    failed_total  = 0
    deleted_rows  = 0
    stopped_for_auth = False
    processed_urls = 0

    try:
        for row_num, row in enumerate(rows, start=1):
            course_id   = row["course_id"]
            topic_index = row["topic_index"]

            try:
                assets = json.loads(row["assets_json"])
            except json.JSONDecodeError:
                continue

            # Flatten and deduplicate all entries (plain URLs + D2 pairs) for this topic row.
            # Each entry is resolved to (key, fetch_url, dest, use_session) via _resolve_url_entry.
            seen_in_row: set = set()
            row_urls: list = []  # list of (key, fetch_url, dest, use_session)
            for url_entries in assets.values():
                for entry in url_entries:
                    resolved = _resolve_url_entry(entry, save_dir, base_url=active_base_url)
                    if resolved and resolved[0] not in seen_in_row:
                        seen_in_row.add(resolved[0])
                        row_urls.append(resolved)
            row_failed = 0

            for key, fetch_url, dest, use_session in row_urls:
                if key in pending:
                    row_failed += 1
                    continue
                if key in downloaded_set:
                    skipped += 1
                    skipped_dup += 1
                    continue

                # Check if already on disk
                existing  = (
                    list(dest.parent.glob(f"{dest.name}*"))
                    if dest.parent.exists() else []
                )
                if existing:
                    logger.info(f"Already on disk, skipping: {fetch_url}")
                    downloaded_set.add(key)
                    skipped += 1
                    already_in_disk += 1
                    processed_urls += 1
                    if progress_queue:
                        progress_queue.put(("progress-course", processed_urls))
                    continue

                # Skip URLs that previously failed (unless retry mode already cleared them)
                if fetch_url in known_failed_urls:
                    skipped_previous += 1
                    logger.info(f"Skipping previously-failed URL: {fetch_url}")
                    pending.add(key)
                    row_failed += 1
                    skipped += 1
                    processed_urls += 1
                    if progress_queue:
                        progress_queue.put(("progress-course", processed_urls))
                    continue

                logger.info(f"Downloading: {fetch_url}")
                try:
                    if not use_session:
                        resp = requests.get(fetch_url, timeout=30)
                    elif browser_mode:
                        resp = _fetch_with_reconnect(browser, fetch_url, active_base_url, loginUtils, logger)
                    else:
                        resp = session.get(fetch_url, timeout=30)
                        if resp.status_code in (401, 403) or "text/html" in resp.headers.get("Content-Type", ""):
                            logger.warning(f"Session returned {resp.status_code}, checking in signed-in browser")
                            browser_mode = True
                            resp = _fetch_with_reconnect(browser, fetch_url, active_base_url, loginUtils, logger)
                    if use_session and "text/html" in resp.headers.get("Content-Type", "") and resp.status_code == 200:
                        logger.error("Browser returned HTML instead of an asset. Check login and lesson access.")
                        failed_total += 1
                        stopped_for_auth = True
                        break
                except (requests.RequestException, WebDriverException) as e:
                    if isinstance(e, WebDriverException):
                        logger.error(f"Browser download failed: {e}")
                        failed_total += 1
                        stopped_for_auth = True
                        break
                    logger.warning(f"Request error for {fetch_url}: {e}")
                    pending.add(key)
                    consecutive_fetch_errors += 1
                    _record_failed_url(conn, -1, fetch_url)  # -1 = network/request error
                    row_failed   += 1
                    failed_total += 1
                    processed_urls += 1
                    if progress_queue:
                        progress_queue.put(("progress-course", processed_urls))
                    if consecutive_fetch_errors >= 3:
                        logger.error("Three consecutive request failures. Pausing downloads.")
                        stopped_for_auth = True
                        break
                    continue

                consecutive_fetch_errors = 0
                status_code = resp.status_code
                if use_session:
                    consecutive_denials = consecutive_denials + 1 if status_code == 403 else 0
                if status_code == 404:
                    logger.warning(f"Not found (HTTP 404), skipping: {fetch_url}")
                    _record_failed_url(conn, 404, fetch_url)
                    downloaded_set.add(key)
                    skipped += 1
                    skipped_404 += 1
                    processed_urls += 1
                    if progress_queue:
                        progress_queue.put(("progress-course", processed_urls))
                    continue

                if status_code != 200:
                    logger.warning(f"Failed (HTTP {status_code}): {fetch_url}")
                    _record_failed_url(conn, status_code, fetch_url)
                    row_failed   += 1
                    failed_total += 1
                    processed_urls += 1
                    if progress_queue:
                        progress_queue.put(("progress-course", processed_urls))
                    pending.add(key)
                    if use_session and (status_code == 401 or consecutive_denials >= 3):
                        logger.error(f"HTTP {status_code}, consecutive 403s: {consecutive_denials}. Check login and course access.")
                        stopped_for_auth = True
                        break
                    continue

                file_bytes = resp.content
                if not file_bytes:
                    logger.warning(f"Empty response body for: {fetch_url}")
                    row_failed   += 1
                    failed_total += 1
                    processed_urls += 1
                    if progress_queue:
                        progress_queue.put(("progress-course", processed_urls))
                    continue

                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(file_bytes)

                downloaded_set.add(key)
                conn.execute("DELETE FROM failed_urls WHERE url = ?", (fetch_url,))
                conn.commit()
                downloaded += 1
                processed_urls += 1
                if progress_queue:
                    progress_queue.put(("progress-course", processed_urls))
                content_type = resp.headers.get("content-type", "")
                logger.info(f"Saved ({len(file_bytes)} bytes, {content_type}): {dest}")

                osUtils.sleep(0.5)

            if stopped_for_auth:
                logger.error("Stopping downloader due to access, network or browser failure.")
                print("Stopping downloader due to access, network or browser failure.")
                if progress_queue:
                    progress_queue.put(("progress-topic", row_num))
                    progress_queue.put(("color", "red"))
                break

            # All URLs for this topic succeeded (downloaded or already on disk) — clean up DB row
            if row_failed == 0:
                conn.execute(
                    "DELETE FROM static_assets WHERE course_id = ? AND topic_index = ?",
                    (course_id, topic_index),
                )
                conn.commit()
                deleted_rows += 1
                logger.info(
                    f"Deleted static_assets row: course_id={course_id}, topic_index={topic_index}"
                )
            else:
                logger.warning(
                    f"Keeping static_assets row (course_id={course_id}, topic_index={topic_index}): "
                    f"{row_failed} URL(s) unresolved — enable Retry Failed URLs"
                )

            resolved = already_in_disk + downloaded + skipped_404
            left = max(total_urls - resolved, 0)
            progress_msg = (
                f"Progress {row_num}/{len(rows)} | "
                f"resolved={resolved}/{total_urls} | "
                f"already in disk={already_in_disk} | "
                f"Failed: {failed_total} | Previously failed and skipped: {skipped_previous}\n"
                f"downloaded={downloaded} | "
                f"left={left}"
            )
            logger.info(progress_msg)
            print(progress_msg)
            if progress_queue:
                progress_queue.put(("progress-topic", row_num))

    except KeyboardInterrupt:
        conn.commit()
        logger.info("Interrupted by user.")
        if progress_queue:
            progress_queue.put(("color", "red"))
    finally:
        conn.close()
        _close_browser(browserUtils)

    left = max(total_urls - (already_in_disk + downloaded + skipped_404), 0)
    retry_tip = (
        f"Previously failed and skipped: {skipped_previous}. "
        "Enable Retry Failed URLs and run Download Assets again to retry them.\n"
        if skipped_previous else ""
    )
    summary = (
        "\nDone.\n"
        f"Total: {total_urls}\n"
        f"Already in disk: {already_in_disk}\n"
        f"Total downloaded: {downloaded}\n"
        f"Left: {left}\n"
        f"Failed: {failed_total}\n"
        f"{retry_tip}"
        f"Skipped not found (404): {skipped_404}\n"
        f"Skipped duplicate URL(s): {skipped_dup}\n"
        f"DB rows deleted: {deleted_rows}\n"
        f"Stopped early (access/network/browser error): {'yes' if stopped_for_auth else 'no'}"
    )
    logger.info(summary)
    print(summary)


def run_from_config(config_json: dict = None, db_path: str = None, progress_queue=None, retry_failed: bool = False):
    cfg = config_json or _load_config_json()
    resolved_db = resolve_db_path(config_json=cfg, db_path=db_path)
    # Allow retry_failed to be passed via config_json (e.g. from GUI)
    if not retry_failed:
        retry_failed = bool(cfg.get("retryFailedUrls", False))
    print(f"Database : {resolved_db}")
    print(f"Save dir : {cfg['saveDirectory']}")
    print(f"Retry failed URLs: {retry_failed}")
    download_all(resolved_db, cfg, progress_queue=progress_queue, retry_failed=retry_failed)


# ── Entry point ───────────────────────────────────────────────────────────── #

def _resolve_db_path(config_json: dict = None) -> str:
    db_arg = sys.argv[1] if len(sys.argv) > 1 else None
    try:
        return resolve_db_path(config_json=config_json or _load_config_json(), db_path=db_arg)
    except FileNotFoundError as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    cfg = _load_config_json()
    db  = _resolve_db_path(cfg)
    print(f"Database : {db}")
    print(f"Save dir : {cfg['saveDirectory']}")
    download_all(db, cfg)



