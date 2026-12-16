import re
from urllib.parse import urlparse


class UrlUtility:
    DEFAULT_BASE_URL = "https://www.devpath.com"
    SUPPORTED_HOST_SUFFIXES = ("devpath.com", "devpath.io", "educative.io")
    DOMAIN_REGEX_PART = r"(?:www\.)?(?:devpath\.com|devpath\.io|educative\.io)"
    _STRIP_DOMAIN_RE = re.compile(rf"^https?://{DOMAIN_REGEX_PART}", re.IGNORECASE)
    _API_URL_RE = re.compile(rf"^https?://{DOMAIN_REGEX_PART}/api/", re.IGNORECASE)
    _API_OR_UDATA_URL_RE = re.compile(rf"^https?://{DOMAIN_REGEX_PART}/(?:api|udata)/", re.IGNORECASE)

    def __init__(self):
        pass


    @staticmethod
    def getBaseUrl(url=None, default=None):
        """Return canonical https://www.<domain> origin for supported Educative/DevPath URLs."""
        fallback = default or UrlUtility.DEFAULT_BASE_URL
        if not url or not isinstance(url, str):
            return fallback
        try:
            parsed = urlparse(url.strip())
            host = (parsed.hostname or "").lower()
            if not host:
                return fallback
            for suffix in UrlUtility.SUPPORTED_HOST_SUFFIXES:
                if host == suffix:
                    return f"https://www.{suffix}"
                if host.endswith("." + suffix):
                    return f"https://{host}"
        except Exception:
            pass
        return fallback


    @staticmethod
    def stripDomain(url):
        """Remove any supported Educative/DevPath scheme+host prefix from a URL."""
        if not url or not isinstance(url, str):
            return url
        return UrlUtility._STRIP_DOMAIN_RE.sub("", url)


    @staticmethod
    def normalizeApiUrl(raw_url, base_url=None, include_udata=False):
        """Normalize relative or absolute Educative/DevPath API (and optional udata) URLs."""
        if not isinstance(raw_url, str):
            return ""
        url = raw_url.strip()
        if not url:
            return ""
        base = UrlUtility.getBaseUrl(base_url)

        if url.startswith("/api/"):
            return base + url
        if url.startswith("api/"):
            return base + "/" + url
        if include_udata:
            if url.startswith("/udata/"):
                return base + url
            if url.startswith("udata/"):
                return base + "/" + url
            pattern = UrlUtility._API_OR_UDATA_URL_RE
        else:
            pattern = UrlUtility._API_URL_RE

        if pattern.match(url):
            if url.startswith("http://"):
                return "https://" + url[len("http://"):]
            return url
        return ""


    @staticmethod
    def appendShowContentQuery(url):
        if not url:
            return url
        if "showContent=true" not in url:
            if "?" in url:
                return url + "&showContent=true"
            else:
                return url + "?showContent=true"
        return url


    @staticmethod
    def getTopicUrlSelector(url):
        url = url.split("/")
        if url[-1] in ["assessment?showContent=true", "cloudlab?showContent=true", "project?showContent=true", "mock-interview?showContent=true"]:
            url = url[:-1]
        modifiedCourseUrl = "/".join(url[3:-1]) + "/"
        return f"//a[contains(@href, '{modifiedCourseUrl}')]"


    @staticmethod
    def getCourseApiCollectionListUrl(resMap, workType="collection", baseUrl=None):
        try:
            base = UrlUtility.getBaseUrl(baseUrl)
            return f"{base}/api/collection/{resMap['authorId']}/{resMap['collectionId']}?work_type={workType}"
        except Exception as e:
            lineNumber = e.__traceback__.tb_lineno
            raise Exception(f"UrlUtility:getCourseApiCollectionListUrl: {lineNumber}: {e}")


    @staticmethod
    def getCourseApiPalUrl(authorId, collectionId, workType="collection", baseUrl=None):
        try:
            base = UrlUtility.getBaseUrl(baseUrl)
            return f"{base}/api/pal/{authorId}/{collectionId}?work_type={workType}"
        except Exception as e:
            lineNumber = e.__traceback__.tb_lineno
            raise Exception(f"UrlUtility:getCourseApiPalUrl: {lineNumber}: {e}")


    @staticmethod
    def getCourseApiProjectUrl(authorId, collectionId, projectId, workType="collection", baseUrl=None):
        try:
            base = UrlUtility.getBaseUrl(baseUrl)
            return f"{base}/api/project/{authorId}/{collectionId}/{projectId}?work_type={workType}"
        except Exception as e:
            lineNumber = e.__traceback__.tb_lineno
            raise Exception(f"UrlUtility:getCourseApiProjectUrl: {lineNumber}: {e}")


    @staticmethod
    def getCollectionTopicApiUrl(authorId, collectionId, pageId, workType="collection", baseUrl=None):
        try:
            base = UrlUtility.getBaseUrl(baseUrl)
            return f"{base}/api/collection/{authorId}/{collectionId}/page/{pageId}?work_type={workType}"
        except Exception as e:
            lineNumber = e.__traceback__.tb_lineno
            raise Exception(f"UrlUtility:getCollectionTopicApiUrl: {lineNumber}: {e}")


    @staticmethod
    def getProjectTopicApiUrl(authorId, collectionId, projectId, pageId, workType="collection", baseUrl=None):
        try:
            base = UrlUtility.getBaseUrl(baseUrl)
            return f"{base}/api/project/{authorId}/{collectionId}/{projectId}/{pageId}?work_type={workType}"
        except Exception as e:
            lineNumber = e.__traceback__.tb_lineno
            raise Exception(f"UrlUtility:getProjectTopicApiUrl: {lineNumber}: {e}")


    @staticmethod
    def isCourseUrl(url):
        clean_url = url.split("?")[0].rstrip("/")
        parts = clean_url.split("/")
        for keyword in ["courses"]:
            if keyword in parts:
                try:
                    idx = parts.index(keyword)
                    return len(parts) == idx + 2
                except ValueError:
                    pass
        return False


    @staticmethod
    def getCollectionTopicPageUrl(topicUrl, page):
        try:
            base = str(topicUrl).split("?", 1)[0].rstrip("/")
            if UrlUtility.isCourseUrl(topicUrl):
                course_url = base
            else:
                course_url = base.rsplit("/", 1)[0]
            slug = page.get("slug") or page.get("id")
            return f"{course_url}/{slug}?showContent=true"
        except Exception as e:
            lineNumber = e.__traceback__.tb_lineno
            raise Exception(f"UrlUtility:getCollectionTopicPageUrl: {lineNumber}: {e}")
