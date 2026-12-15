"""Build the LiveContainer source. No IPA is extracted to disk or executed."""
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
from pathlib import Path
from urllib.parse import quote

FEED = Path("apps.json")
HOME = "https://github.com/bbnotcode/ipa-source"
AV = "https://javrocket.top/"
ONE = "https://yu9191.pages.dev/"
MAX_IPA = 300 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fetch(url, limit=4 * 1024 * 1024):
    return subprocess.check_output([
        "curl", "--fail", "--silent", "--show-error", "--location",
        "--proto", "=https", "--retry", "2", "--connect-timeout", "12",
        "--max-time", "90", "--max-filesize", str(limit), url
    ])


def latest(repo, prefix=None, include_prereleases=False):
    for attempt in range(3):
        try:
            if prefix or include_prereleases:
                return latest_matching(repo, prefix or "", include_prereleases)
            return json.loads(subprocess.check_output(
                ["gh", "api", f"repos/{repo}/releases/latest"]))
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def latest_matching(repo, prefix, include_prereleases):
    """Select by publication time, even if tags were created out of order."""
    page = 1
    best = None
    while True:
        path = f"repos/{repo}/releases?per_page=100&page={page}"
        releases = json.loads(subprocess.check_output(["gh", "api", path]))
        for item in releases:
            if (not item["draft"] and item["tag_name"].startswith(prefix)
                    and (include_prereleases or not item["prerelease"]) and any(
                        a["state"] == "uploaded" and a["name"].lower().endswith(".ipa")
                        for a in item["assets"])):
                if best is None or item["published_at"] > best["published_at"]:
                    best = item
        if len(releases) < 100:
            require(best is not None, f"no eligible IPA release for {repo} {prefix}")
            return best
        page += 1


def github_release(cfg, data):
    repo = cfg["repo"]
    require(not data["draft"] and (not data["prerelease"] or cfg.get("includePrereleases")),
            "release excluded by policy")
    files = [asset for asset in data["assets"] if asset["state"] == "uploaded"
             and asset["name"].lower().endswith(".ipa")
             and re.fullmatch(cfg.get("asset", ".*"), asset["name"], re.I)]
    require(len(files) == 1, f"expected one matching IPA, found {len(files)}")
    asset = files[0]
    url = asset["browser_download_url"]
    require(url.startswith(f"https://github.com/{repo}/releases/download/")
            and url.lower().endswith(".ipa"), "unexpected download location")
    return dict(url=url, date=data["published_at"], size=asset["size"],
                digest=asset.get("digest"), tag=data["tag_name"], prerelease=data["prerelease"],
                notes=(data.get("body") or "").strip()[:4000] or data["html_url"])


def av_release(page):
    day = re.search(r"更新时间\s*[:：]\s*([0-9-]+)", page)
    version = re.search(r"当前版本\s*[:：]\s*(\d+(?:\.\d+)+)", page)
    require(day and version, "AvPlay metadata missing")
    date = dt.date.fromisoformat(day[1])
    url = f"https://dl.javrocket.top/v{version[1]}/AvPlay-{version[1]}.ipa"
    require(url in re.findall(r"""href=["']([^"']+)["']""", page), "AvPlay link changed")
    return dict(url=url, date=f"{date}T00:00:00Z", notes=AV, version=version[1])


def one_release(cfg, source):
    matches = [a for a in source["apps"] if a["bundleIdentifier"] == cfg["bundle"]]
    require(len(matches) == 1, "expected exactly one One app")
    # The installation page uses the first entry as the current release.
    item = matches[0]["versions"][0]
    version, build = item["version"], str(item["buildVersion"])
    require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version) and build.isascii()
            and build.isdigit(), "unexpected One version or build")
    url = f"{ONE}releases/{version}-{build}/One-unsigned.ipa"
    require(item["downloadURL"] == url, "unexpected One download URL")
    require(re.fullmatch(r"[0-9a-f]{64}", item["sha256"]), "invalid One SHA-256")
    require(0 < item["size"] <= MAX_IPA, "invalid One IPA size")
    return dict(url=url, date=item["date"], version=version, build=build,
                size=item["size"], digest="sha256:" + item["sha256"],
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
        url = f"https://raw.githubusercontent.com/{repo}/{quote(release['tag'], safe='')}/{path}"
        try:
            if fetch(url).startswith(b"\x89PNG\r\n\x1a\n"):
                return url
        except subprocess.CalledProcessError:
            continue
    return old.get("iconURL") or "https://github.com/" + repo.split("/")[0] + ".png"


def update(cfg, old):
    if cfg.get("provider") == "one":
        release = one_release(cfg, json.loads(fetch(ONE + "altsource.json")))
        author = "ios151"
    elif cfg.get("provider") == "avplay":
        release = av_release(fetch(AV).decode())
        author = "javrocket.top"
    else:
        release = github_release(cfg, latest(cfg["repo"], cfg.get("tagPrefix"),
                                             cfg.get("includePrereleases", False)))
        author = cfg["repo"].split("/")[0]
    last = old["versions"][0] if old else {}
    stamp = release["date"]
    dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    require(stamp >= last.get("date", ""), "upstream date moved backwards")
    if (last.get("downloadURL") == release["url"] and last.get("date") == stamp
            and last.get("sha256") and release.get("size", last["size"]) == last["size"]
            and (not release.get("digest") or release["digest"] == "sha256:" + last["sha256"])):
        version = last.copy()
        image = old["iconURL"]
    else:
        version = inspect_ipa(fetch(release["url"], MAX_IPA), cfg, release)
        image = icon(cfg, release, old)
    if release.get("prerelease"):
        release["notes"] = "【预发布版】\n" + release["notes"]
    version.update(date=stamp, downloadURL=release["url"], localizedDescription=release["notes"])
    name = cfg["name"]
    return dict(name=name, bundleIdentifier=cfg["bundle"], developerName=author,
                subtitle=f"{stamp[:10]} · {author}", iconURL=image,
                localizedDescription=release["notes"], versions=[version])


def build(config, previous):
    require(config and len({c["bundle"] for c in config}) == len(config), "invalid config")
    old = {a["bundleIdentifier"]: a for a in previous}
    apps, failures = [], []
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
            print(f"{cfg['name']} failed: {exc}", file=sys.stderr)
            failures.append(cfg["name"])
            if not before:
                continue
            app = before
        # LCAppUpdater expects buildVersion, including on cached and fallback entries.
        for version in app["versions"]:
            version["buildVersion"] = version["buildNumber"]
        apps.append(app)
    return apps, failures


def main():
    config = json.loads(Path("apps.config.json").read_text())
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
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
