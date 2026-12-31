"""Build the LiveContainer source. No IPA is extracted to disk or executed."""
import argparse
import datetime as dt
import hashlib
import io
import json
import plistlib
import re
import subprocess
import sys
import time
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

FEED = Path("apps.json")
CONFIG = Path("apps.config.json")
ICON_DIR = Path("assets")
HOME = "https://github.com/bbnotcode/ipa-source"
AV = "https://javrocket.top/"
ONE = "https://yu9191.pages.dev/"
MAX_IPA = 300 * 1024 * 1024
SITE_VERSION = r"[0-9]+(?:\.[0-9]+)*(?:[-.]?(?:alpha|beta|preview|rc|dev|test|nightly)[0-9.-]*)?"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fetch(url, limit=4 * 1024 * 1024):
    return subprocess.check_output([
        "curl", "--fail", "--silent", "--show-error", "--location",
        "--proto", "=https", "--retry", "2", "--connect-timeout", "12",
        "--max-time", "90", "--max-filesize", str(limit), url
    ], stderr=subprocess.PIPE)


def latest(repo, prefix=None, include_prereleases=True, asset=".*"):
    for attempt in range(3):
        try:
            if prefix or include_prereleases:
                return latest_matching(repo, prefix or "", include_prereleases, asset)
            return json.loads(subprocess.check_output(
                ["gh", "api", f"repos/{repo}/releases/latest"], stderr=subprocess.PIPE))
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def matching_ipas(item, asset):
    return [a for a in item["assets"] if a["state"] == "uploaded"
            and a["name"].lower().endswith(".ipa") and re.fullmatch(asset, a["name"], re.I)]


def latest_matching(repo, prefix, include_prereleases, asset):
    """Select by publication time, even if tags were created out of order."""
    page = 1
    best = None
    while True:
        path = f"repos/{repo}/releases?per_page=100&page={page}"
        releases = json.loads(subprocess.check_output(["gh", "api", path], stderr=subprocess.PIPE))
        for item in releases:
            if (not item["draft"] and item["tag_name"].startswith(prefix)
                    and (include_prereleases or not item["prerelease"])
                    and matching_ipas(item, asset)):
                if best is None or item["published_at"] > best["published_at"]:
                    best = item
        if len(releases) < 100:
            require(best is not None, f"no eligible IPA release for {repo} {prefix}")
            return best
        page += 1


def github_release(cfg, data):
    repo = cfg["repo"]
    require(not data["draft"] and (not data["prerelease"] or cfg.get("includePrereleases", True)),
            "release excluded by policy")
    files = matching_ipas(data, cfg.get("asset", ".*"))
    require(len(files) == 1, f"expected one matching IPA, found {len(files)}")
    asset = files[0]
    url = asset["browser_download_url"]
    require(url.startswith(f"https://github.com/{repo}/releases/download/")
            and url.lower().endswith(".ipa"), "unexpected download location")
    return dict(url=url, date=data["published_at"], size=asset["size"],
                digest=asset.get("digest"), tag=data["tag_name"], prerelease=data["prerelease"],
                notes=(data.get("body") or "").strip()[:4000] or data["html_url"])


class AvLinks(HTMLParser):
    def __init__(self, version):
        super().__init__()
        self.filename = f"AvPlay-{version}.ipa"
        self.urls = set()

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag != "a" or not href:
            return
        parsed = urlsplit(href)
        if (parsed.scheme == "https" and parsed.netloc == "dl.javrocket.top"
                and parsed.path.rsplit("/", 1)[-1] == self.filename):
            self.urls.add(href)


def av_release(page):
    day = re.search(r"更新时间\s*[:：]\s*([0-9-]+)", page)
    version = re.search(rf"当前版本\s*[:：]\s*({SITE_VERSION})(?=[\s<]|$)", page, re.I)
    require(day and version, "AvPlay metadata missing")
    date = dt.date.fromisoformat(day[1])
    links = AvLinks(version[1])
    links.feed(page)
    links.close()
    require(len(links.urls) == 1, "expected one AvPlay iOS link for the current version")
    url = links.urls.pop()
    release = dict(url=url, date=f"{date}T00:00:00Z", notes=AV, version=version[1],
                   prerelease=bool(re.search("[a-z]", version[1], re.I)))
    build = re.search(rf"/v{re.escape(version[1])}/([0-9]+)/[^/]+$", urlsplit(url).path)
    if build:
        release["build"] = build[1]
    return release


def one_release(cfg, source):
    matches = [a for a in source["apps"] if a["bundleIdentifier"] == cfg["bundle"]]
    require(len(matches) == 1, "expected exactly one One app")
    # The installation page uses the first entry as the current release.
    item = matches[0]["versions"][0]
    version, build = item["version"], str(item["buildVersion"])
    require(re.fullmatch(SITE_VERSION, version, re.I) and build.isascii()
            and build.isdigit(), "unexpected One version or build")
    # Allow the publisher to reorganize files without trusting a different host.
    url = urljoin(ONE, item["downloadURL"])
    parsed = urlsplit(url)
    require(parsed.scheme == "https" and parsed.netloc == urlsplit(ONE).netloc
            and parsed.path.lower().endswith(".ipa") and not parsed.fragment
            and not re.search(r"[\s\\{}\[\]]", url), "unexpected One download URL")
    require(re.fullmatch(r"[0-9a-f]{64}", item["sha256"]), "invalid One SHA-256")
    require(0 < item["size"] <= MAX_IPA, "invalid One IPA size")
    return dict(url=url, date=item["date"], version=version, build=build,
                size=item["size"], digest="sha256:" + item["sha256"],
                prerelease=bool(item.get("isBeta") or item.get("prerelease")
                                or re.search("[a-z]", version, re.I)),
                notes=(item.get("localizedDescription") or "").strip()[:4000] or ONE)


def inspect_ipa(blob, cfg, release):
    if "size" in release:
        require(len(blob) == release["size"], "file size mismatch")
    sha = hashlib.sha256(blob).hexdigest()
    if release.get("digest"):
        require(release["digest"] == "sha256:" + sha, "asset digest mismatch")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        infos = [f for f in archive.infolist()
                 if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", f.filename)]
        require(len(infos) == 1 and infos[0].file_size < 2_000_000, "invalid app manifest")
        info = plistlib.loads(archive.read(infos[0]))
    require(info["CFBundleIdentifier"] == cfg["bundle"], "bundle ID changed")
    version = str(info["CFBundleShortVersionString"])
    build = str(info["CFBundleVersion"])
    require(version.strip() and build.strip(), "missing version")
    require(release.get("version", version) == version, "website version mismatch")
    require(release.get("build", build) == build, "website build mismatch")
    result = dict(version=version, buildNumber=build, size=len(blob), sha256=sha)
    if info.get("MinimumOSVersion"):
        result["minOSVersion"] = str(info["MinimumOSVersion"])
    return result


def icon(cfg, release, old):
    if cfg.get("provider") == "one":
        return ONE + "icon.png"
    if cfg.get("provider") == "avplay":
        return AV + "art/app_icon.png"
    repo = cfg["repo"]
    for path in cfg.get("icons", []):
        url = path if path.startswith("https://") else f"https://raw.githubusercontent.com/{repo}/{quote(release['tag'], safe='')}/{path}"
        try:
            if fetch(url).startswith(b"\x89PNG\r\n\x1a\n"):
                return url
        except subprocess.CalledProcessError:
            continue
    return old.get("iconURL") or "https://github.com/" + repo.split("/")[0] + ".png"


def extracted_icon_url(cfg):
    return ("https://raw.githubusercontent.com/bbnotcode/ipa-source"
            "/main/assets/" + cfg["bundle"] + ".png")


def extract_icon(blob, cfg):
    """Save the app icon from the IPA into assets/ and return its raw URL."""
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            names = [f.filename for f in archive.infolist()
                     if re.search(r"flutter_assets/assets/images/(3\.0x/)?icon\.png$", f.filename)
                     or re.fullmatch(r"Payload/[^/]+\.app/AppIcon[^/]*\.png", f.filename)]
            names.sort(key=lambda n: archive.getinfo(n).file_size, reverse=True)
            for name in names:
                data = archive.read(name)
                # Skip Apple-crushed (CgBI) PNGs; browsers cannot render them.
                if data.startswith(b"\x89PNG\r\n\x1a\n") and b"CgBI" not in data[:64]:
                    ICON_DIR.mkdir(exist_ok=True)
                    (ICON_DIR / (cfg["bundle"] + ".png")).write_bytes(data)
                    return extracted_icon_url(cfg)
    except Exception:
        pass
    return None


def update(cfg, old):
    if cfg.get("provider") == "one":
        release = one_release(cfg, json.loads(fetch(ONE + "altsource.json")))
        author = "ios151"
    elif cfg.get("provider") == "avplay":
        release = av_release(fetch(AV).decode())
        author = "javrocket.top"
    else:
        release = github_release(cfg, latest(cfg["repo"], cfg.get("tagPrefix"),
                                             cfg.get("includePrereleases", True),
                                             cfg.get("asset", ".*")))
        author = cfg["repo"].split("/")[0]
    last = old["versions"][0] if old else {}
    stamp = release["date"]
    dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    require(stamp >= last.get("date", ""), "upstream date moved backwards")
    blob = None
    if (last.get("downloadURL") == release["url"] and last.get("date") == stamp
            and release.get("version", last.get("version")) == last.get("version")
            and release.get("build", last.get("buildNumber")) == last.get("buildNumber")
            and last.get("sha256") and release.get("size", last["size"]) == last["size"]
            and (not release.get("digest") or release["digest"] == "sha256:" + last["sha256"])):
        version = last.copy()
        image = old["iconURL"]
        if image.startswith("data:") or image == "https://github.com/" + cfg.get("repo", "").split("/")[0] + ".png":
            image = icon(cfg, release, old)
            if (image == old["iconURL"] or image.startswith("data:")) and cfg.get("extractIcon"):
                image = extract_icon(fetch(release["url"], MAX_IPA), cfg) or image
    else:
        blob = fetch(release["url"], MAX_IPA)
        version = inspect_ipa(blob, cfg, release)
        image = icon(cfg, release, old)
        if image == "https://github.com/" + cfg.get("repo", "").split("/")[0] + ".png":
            image = extract_icon(blob, cfg) or image
    # A cached URL does not prove the corresponding file was published.
    if (cfg.get("extractIcon") and image == extracted_icon_url(cfg)
            and not (ICON_DIR / (cfg["bundle"] + ".png")).is_file()):
        if blob is None:
            blob = fetch(release["url"], MAX_IPA)
            require(len(blob) == version["size"] and hashlib.sha256(blob).hexdigest() == version["sha256"],
                    "cached IPA integrity mismatch")
        require(extract_icon(blob, cfg) == image, "missing extracted app icon")
    if release.get("prerelease"):
        release["notes"] = "【预发布版】\n" + release["notes"]
    version.update(date=stamp, downloadURL=release["url"], localizedDescription=release["notes"])
    name = cfg["name"]
    return dict(name=name, bundleIdentifier=cfg["bundle"], developerName=author,
                subtitle=f"{stamp[:10]} · {author}", iconURL=image,
                localizedDescription=release["notes"], versions=[version])


def error_reason(exc):
    """Ignore changing command arguments, progress counters and request IDs."""
    if isinstance(exc, subprocess.CalledProcessError):
        tool = exc.cmd[0]
        detail = (exc.stderr or b"").decode(errors="replace")
        status = re.findall(r"(?:HTTP(?:/\S+)?\s+|returned error:\s*)([1-5]\d\d)\b", detail, re.I)
        target = "IPA" if exc.cmd[-1].lower().endswith(".ipa") else "metadata"
        code = f"HTTP {status[-1]}" if status else f"exit {exc.returncode}"
        return f"{tool} {target} {code}"
    if isinstance(exc, json.JSONDecodeError):
        return f"JSON: {exc.msg}"
    return f"{type(exc).__name__}: {exc}"


def record_failures(path, failures):
    """Remember every distinct failure until this app next succeeds or is paused."""
    prior = json.loads(path.read_text()) if path.exists() else {}
    active, fresh = {}, []
    for bundle, reason in failures.items():
        known = set(prior.get(bundle, []))
        key = hashlib.sha256(reason.encode()).hexdigest()
        if key not in known:
            fresh.append(bundle)
        else:
            print(f"::warning::{bundle} still failing. Already reported, retrying next run.")
        active[bundle] = sorted(known | {key})
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(active, sort_keys=True, indent=2) + "\n")
    temporary.replace(path)
    return fresh


def build(config, previous):
    require(config and len({c["bundle"] for c in config}) == len(config), "invalid config")
    old = {a["bundleIdentifier"]: a for a in previous}
    apps, failures = [], {}
    for cfg in config:
        if cfg.get("paused"):
            print(cfg["name"], "paused", flush=True)
            continue
        before = old.get(cfg["bundle"], {})
        try:
            app = update(cfg, before)
            v = app["versions"][0]
            print(cfg["name"], v["version"], v["buildNumber"], flush=True)
        except Exception as exc:
            reason = error_reason(exc)
            print(f"{cfg['name']} failed: {reason}", file=sys.stderr)
            failures[cfg["bundle"]] = reason
            if not before:
                continue
            app = before
        # LCAppUpdater expects buildVersion, including on cached and fallback entries.
        for version in app["versions"]:
            version["buildVersion"] = version["buildNumber"]
        apps.append(app)
    return apps, failures


def main(alert_state=None):
    config = json.loads(CONFIG.read_text())
    previous = json.loads(FEED.read_text())["apps"] if FEED.exists() else []
    apps, failures = build(config, previous)
    if apps:
        feed = dict(name="IPA 更新站", identifier="io.github.bbnotcode.ipa-source",
                    iconURL="https://avatars.githubusercontent.com/u/102341740?v=4",
                    subtitle="自动检查 · 上游直链", website=HOME, tintColor="#2765C7",
                    description="每 6 小时检查上游发布。版本号和构建号来自 IPA 内的应用信息。",
                    apps=apps, news=[])
        temporary = FEED.with_suffix(".tmp")
        temporary.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n")
        temporary.replace(FEED)
    if alert_state is not None:
        fresh = record_failures(alert_state, failures)
        if fresh:
            print("New upstream failures:", ", ".join(fresh), file=sys.stderr)
        return 1 if fresh else 0
    return 1 if failures else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--alert-state", type=Path, help="Persist unresolved errors for scheduled runs")
    sys.exit(main(parser.parse_args().alert_state))
