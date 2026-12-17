import asyncio
import os
import time

from src.Logging.Logger import Logger
from src.Utility.BrowserUtility import BrowserUtility
from src.Utility.UrlUtility import UrlUtility


_AUTH_COOKIE_NAMES = {
    "logged_in",
    "session",
    "token",
    "jwt",
    "access_token",
    "id_token",
    "connect.sid",
    "_educative_session",
    "_devpath_session",
}


class LoginAccount:
    def __init__(self, configJson=None):
        self.browserUtil = None
        self.logger = None
        if configJson:
            self.logger = Logger(configJson, "LoginAccount").logger
        self.configJson = configJson
        self.browser = None


    def _getLoginUrl(self):
        base_url = UrlUtility.DEFAULT_BASE_URL
        urls_file = (self.configJson or {}).get("courseUrlsFilePath") or ""
        if urls_file and os.path.isfile(urls_file):
            try:
                with open(urls_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("http"):
                            base_url = UrlUtility.getBaseUrl(line)
                            break
            except Exception:
                pass
        return f"{base_url}/explore"


    def start(self, configJson):
        self.configJson = configJson
        self.configJson['headless'] = False
        self.browserUtil = BrowserUtility(self.configJson)
        self.logger = Logger(self.configJson, "LoginAccount").logger
        self.logger.info("""LoginAccount initiated...
                            Login your account in the browser...
                            To Terminate, Click on Logout Button
                         """)
        try:
            self.browser = self.browserUtil.loadBrowser()
            self.browser.get(self._getLoginUrl())
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            self.logger.error("Keyboard Interrupt")
        except Exception as e:
            lineNumber = e.__traceback__.tb_lineno
            self.logger.error(f"start: {lineNumber}: {e}")
        finally:
            self.logger.debug("Exiting...")
            asyncio.get_event_loop().run_until_complete(self.browserUtil.shutdownChromeViaWebsocket())


    def _hasAuthCookie(self):
        try:
            cookies = self.browser.get_cookies() or []
            for cookie in cookies:
                name = (cookie.get("name") or "").lower()
                if name in _AUTH_COOKIE_NAMES or "logged_in" in name:
                    if cookie.get("value"):
                        return True
        except Exception:
            pass
        try:
            return bool(self.browser.execute_script(
                '''return document.cookie.includes('logged_in')'''))
        except Exception:
            return False


    def checkIfLoggedIn(self, *, headless_wait_seconds=0):
        self.logger = Logger(self.configJson, "LoginAccount").logger
        self.logger.info("Checking if logged in...")
        if self._hasAuthCookie():
            return True

        # Headed sessions allow manual SSO. Headless reconnects may need
        # a shorter wait for the site to restore its login cookie.
        wait = headless_wait_seconds if self.configJson.get("headless", False) else 120
        if wait > 0:
            self.logger.info(f"Waiting up to {wait}s for browser login...")
            deadline = time.monotonic() + wait
            while (remaining := deadline - time.monotonic()) > 0:
                time.sleep(min(2, remaining))
                if self._hasAuthCookie():
                    self.logger.info("Login detected in browser.")
                    return True

        raise Exception("Login to your account in the browser...")
