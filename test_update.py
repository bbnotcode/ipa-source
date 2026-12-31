import base64
import contextlib
import io
import plistlib
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import update as u


def ipa(bundle="org.sample.app"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("Payload/Sample.app/Info.plist", plistlib.dumps({
            "CFBundleIdentifier": bundle, "CFBundleShortVersionString": "1.1",
            "CFBundleVersion": "42"}, fmt=plistlib.FMT_BINARY))
    return data.getvalue()


class FeedTests(unittest.TestCase):
    cfg = dict(name="Demo", bundle="org.sample.app", repo="demo/demo")
    url = "https://github.com/demo/demo/releases/download/v1.1/demo.ipa"
    asset = dict(state="uploaded", name="demo.ipa", browser_download_url=url, size=len(ipa()))
    stable = dict(tag_name="v1.1", published_at="2026-01-01T12:34:56Z", draft=False,
                  prerelease=False, body="Notes", assets=[asset])

    def test_release_selection(self):
        self.assertEqual(u.github_release(self.cfg, self.stable)["url"], self.url)
        for change in (dict(draft=True), dict(assets=[]),
                       dict(assets=[self.asset] * 2),
                       dict(assets=[dict(self.asset, browser_download_url="https://other/a.ipa")])):
            with self.assertRaises(ValueError):
                u.github_release(self.cfg, dict(self.stable, **change))

    def test_prerelease_by_default(self):
        cfg = self.cfg
        beta = dict(self.stable, prerelease=True, published_at="2026-01-02T00:00:00Z")
        newer = dict(beta, published_at="2026-01-03T00:00:00Z")
        releases = [self.stable, dict(newer, draft=True), dict(newer, assets=[]), beta]
        with patch.object(u.subprocess, "check_output", return_value=u.json.dumps(releases)), \
                patch.object(u, "fetch", return_value=ipa()):
            app = u.update(cfg, {})
            self.assertEqual(app["versions"][0]["date"], beta["published_at"])
            self.assertIn("预发布版", app["versions"][0]["localizedDescription"])
        with self.assertRaises(ValueError):
            u.github_release(cfg, dict(newer, draft=True))
        with self.assertRaises(ValueError):
            u.github_release(dict(cfg, includePrereleases=False), beta)
        with patch.object(u.subprocess, "check_output",
                          side_effect=[u.json.dumps([beta] * 100),
                                       u.json.dumps([dict(newer, prerelease=False)])]):
            self.assertFalse(u.latest("demo/demo", include_prereleases=True)["prerelease"])

    def test_paused_app_is_not_checked_or_published(self):
        paused = dict(self.cfg, paused=True)
        prior = dict(bundleIdentifier=self.cfg["bundle"])
        with patch.object(u, "update") as update:
            self.assertEqual(u.build([paused], [prior]), ([], {}))
            update.assert_not_called()

    def test_alerts_persist_until_each_app_recovers(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            path = u.Path(directory) / "state.json"
            def report(**errors):
                return u.record_failures(path, errors)
            self.assertEqual(report(a="404"), ["a"])
            first = path.read_bytes()
            self.assertNotIn(b'"404"', first)
            self.assertEqual(report(a="404"), [])
            self.assertEqual(path.read_bytes(), first)
            self.assertEqual(report(a="404", b="404"), ["b"])
            self.assertEqual(report(a="500", b="404"), ["a"])
            self.assertEqual(report(a="404", b="404"), [])
            self.assertEqual(report(b="404"), [])
            self.assertEqual(report(a="404", b="404"), ["a"])
            self.assertEqual(report(), [])
            self.assertEqual(u.json.loads(path.read_text()), {})

    def test_failure_categories(self):
        def reason(tool, message, code=1):
            error = u.subprocess.CalledProcessError(code, [tool, "url"], stderr=message)
            return u.error_reason(error)
        self.assertEqual(reason("gh", b"gh: Not Found (HTTP 404)"), "gh metadata HTTP 404")
        self.assertEqual(reason("curl", b"curl: (22) The requested URL returned error: 503", 22),
                         "curl metadata HTTP 503")
        self.assertEqual(reason("curl", b"timeout after 100 ms", 28),
                         reason("curl", b"timeout after 200 ms", 28))

    def test_refresh_exit_status_and_last_good_feed(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(u, "FEED", u.Path(directory) / "apps.json"), \
                patch.object(u, "CONFIG", u.Path(directory) / "config.json"), \
                contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            state = u.FEED.parent / "state.json"
            (state.parent / "config.json").write_text(u.json.dumps([self.cfg]))
            old = dict(bundleIdentifier=self.cfg["bundle"], versions=[dict(version="1", buildNumber="3")])
            u.FEED.write_text(u.json.dumps(dict(apps=[old])))
            errors = [ValueError("mismatch"), ValueError("mismatch"), ValueError("wrong ID"),
                      ValueError("wrong ID"), old, ValueError("wrong ID")]
            with patch.object(u, "update", side_effect=errors):
                self.assertEqual([u.main(state) for _ in errors], [1, 0, 1, 0, 0, 1])
            self.assertEqual(u.json.loads(u.FEED.read_text())["apps"][0]["versions"][0]["version"], "1")

    def test_integrity(self):
        for data, release in [(ipa("wrong"), {}), (ipa(), {"digest": "sha256:bad"}),
                              (ipa(), {"size": 20}), (ipa(), {"version": "2.0"})]:
            with self.assertRaises(ValueError):
                u.inspect_ipa(data, self.cfg, release)

    def test_update_and_cache(self):
        with patch.object(u, "latest", return_value=self.stable), patch.object(
                u, "fetch", return_value=ipa()) as fetch:
            old = dict(versions=[dict(date="2025-12-01", downloadURL="old", version="1.0")])
            app = u.update(self.cfg, old)
            self.assertEqual(app["versions"][0]["version"], "1.1")
            self.assertEqual(app["versions"][0]["buildNumber"], "42")
            self.assertEqual(u.update(self.cfg, app), app)
            fetch.assert_called_once()
            with self.assertRaises(ValueError):
                u.update(self.cfg, dict(versions=[dict(date="2027-01-01")]))

    def test_missing_cached_icon_is_recreated_and_then_reused(self):
        cfg = dict(self.cfg, extractIcon=True)
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aGZsAAAAASUVORK5CYII=")
        data = io.BytesIO(ipa())
        with zipfile.ZipFile(data, "a") as archive:
            archive.writestr("Payload/Sample.app/flutter_assets/assets/images/3.0x/icon.png", png)
        blob = data.getvalue()
        release = dict(self.stable, assets=[dict(self.asset, size=len(blob))])
        info = u.github_release(cfg, release)
        version = dict(u.inspect_ipa(blob, cfg, info), date=info["date"], downloadURL=info["url"])
        image = u.extracted_icon_url(cfg)
        old = dict(iconURL=image, versions=[version])
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(u, "ICON_DIR", u.Path(directory) / "assets"), \
                patch.object(u, "latest", return_value=release), \
                patch.object(u, "fetch", return_value=blob) as fetch:
            path = u.ICON_DIR / (cfg["bundle"] + ".png")
            self.assertFalse(path.exists())
            app = u.update(cfg, old)
            self.assertEqual(path.read_bytes(), png)
            self.assertEqual(app["iconURL"], image)
            self.assertEqual(app["versions"][0]["sha256"], version["sha256"])
            self.assertEqual(u.update(cfg, app), app)
            fetch.assert_called_once_with(info["url"], u.MAX_IPA)
            path.unlink()
            with patch.object(u, "fetch", return_value=blob[:-1] + bytes([blob[-1] ^ 1])):
                with self.assertRaisesRegex(ValueError, "cached IPA integrity mismatch"):
                    u.update(cfg, app)
            self.assertFalse(path.exists())
            # When the release changes, use the already downloaded IPA, not another fetch.
            with patch.object(u, "latest", return_value=dict(release, published_at="2026-01-02T00:00:00Z")):
                u.update(cfg, app)
            self.assertEqual(path.read_bytes(), png)
            self.assertEqual(fetch.call_count, 2)

    def test_one_feed_and_cache(self):
        cfg = dict(self.cfg, provider="one")
        blob = ipa()
        item = dict(version="1.1", buildVersion="42", size=len(blob),
                    sha256=u.hashlib.sha256(blob).hexdigest(), date="2026-12-15T07:47:13Z",
                    downloadURL=u.ONE + "releases/1.1-42/One-unsigned.ipa")
        source = dict(apps=[dict(bundleIdentifier="other"),
                            dict(bundleIdentifier=cfg["bundle"], versions=[item, {}])])
        data = u.json.dumps(source).encode()
        with patch.object(u, "fetch", side_effect=[data, blob, data]) as fetch:
            apps, failures = u.build([cfg], [])
            self.assertFalse(failures)
            self.assertEqual(apps[0]["versions"][0]["buildVersion"], "42")
            self.assertEqual(u.build([cfg], apps), (apps, {}))
            self.assertEqual(fetch.call_count, 3)
        for field, value in [("downloadURL", "https://example.org/a.ipa"),
                             ("sha256", "bad"), ("size", 0)]:
            with patch.dict(item, {field: value}), self.assertRaises(ValueError):
                u.one_release(cfg, source)
        # A fixed download URL must not bypass a changed build number.
        with patch.dict(item, buildVersion="43"), \
                patch.object(u, "fetch", side_effect=[u.json.dumps(source).encode(), blob]), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(u.build([cfg], apps), (apps, {cfg["bundle"]: "ValueError: website build mismatch"}))
        with patch.dict(item, version="1.2-beta.1",
                        downloadURL=u.ONE + "releases/1.2-beta.1-42/One-unsigned.ipa"):
            self.assertTrue(u.one_release(cfg, source)["prerelease"])
        source["apps"].append(source["apps"][1])
        with self.assertRaises(ValueError):
            u.one_release(cfg, source)

    def test_one_moved_download(self):
        cfg = dict(self.cfg, provider="one")
        blob = ipa()
        item = dict(version="1.1", buildVersion="42", size=len(blob),
                    sha256=u.hashlib.sha256(blob).hexdigest(), date="2026-12-15T07:47:13Z")
        source = dict(apps=[dict(bundleIdentifier=cfg["bundle"], versions=[item])])
        for link in ("latest/One.ipa", "/files/42/ios/app.ipa", u.ONE + "v2/mobile/renamed.IPA"):
            item["downloadURL"] = link
            with patch.object(u, "fetch", side_effect=[u.json.dumps(source).encode(), blob]) as fetch:
                app = u.update(cfg, {})
                expected = link if link.startswith("https:") else u.ONE + link.lstrip("/")
                self.assertEqual(app["versions"][0]["downloadURL"], expected)
                fetch.assert_called_with(expected, u.MAX_IPA)
        for link in ("http://yu9191.pages.dev/a.ipa", "//example.org/a.ipa",
                     "https://yu9191.pages.dev@other.example/a.ipa", "other.zip",
                     "https://yu9191.pages.dev.example/a.ipa", "a.ipa#fragment"):
            item["downloadURL"] = link
            with self.assertRaises(ValueError):
                u.one_release(cfg, source)

    def test_avplay(self):
        page = ('当前版本: 1.1<br>更新时间: 2026-12-01 '
                '<a href="https://dl.javrocket.top/v1.1/AvPlay-1.1.ipa">iOS</a>')
        self.assertEqual(u.av_release(page)["version"], "1.1")
        self.assertTrue(u.av_release(page.replace("1.1", "1.2-rc1"))["prerelease"])
        with self.assertRaises(ValueError):
            u.av_release(page.replace("dl.javrocket.top", "other.example"))

    def test_avplay_build_directory(self):
        url = "https://dl.javrocket.top/v2.3.3/2030303/AvPlay-2.3.3.ipa"
        page = ('当前版本: 2.3.3<br />更新时间: 2026-12-16</p>'
                f'<a href="{url[:-3]}apk">Android</a>'
                f'<a href="{url.replace("2.3.3", "2.3.2")}">Old</a>'
                f'iOS: <a href="{url}">点击下载</a>')
        release = u.av_release(page)
        self.assertEqual(release["url"], url)
        self.assertEqual(release["build"], "2030303")
        with self.assertRaisesRegex(ValueError, "build mismatch"):
            u.inspect_ipa(ipa(), self.cfg, dict(version="1.1", build=release["build"]))
        for other in ("http://dl.javrocket.top", "https://dl.javrocket.top.example",
                      "https://dl.javrocket.top@other.example"):
            with self.assertRaises(ValueError):
                u.av_release(page.replace("https://dl.javrocket.top", other))
        with self.assertRaises(ValueError):
            u.av_release(page + f'<a href="{url.replace("2030303", "2030304")}">2</a>')
        moved = page.replace("2030303/", "ios/files/")
        self.assertIn("ios/files/", u.av_release(moved)["url"])

    def test_failure_isolation(self):
        old = dict(bundleIdentifier=self.cfg["bundle"], versions=[dict(version="1", buildNumber="1.2")])
        other = dict(name="Second", bundle="second")
        new = dict(bundleIdentifier="second", versions=[dict(version="2", buildNumber="3")])
        with patch.object(u, "update", side_effect=[ValueError("wrong IPA"), new]), \
                contextlib.redirect_stderr(io.StringIO()):
            apps, failures = u.build([self.cfg, other], [old])
        self.assertEqual(failures, {self.cfg["bundle"]: "ValueError: wrong IPA"})
        self.assertEqual([a["bundleIdentifier"] for a in apps], [self.cfg["bundle"], "second"])
        for app, build in zip(apps, ["1.2", "3"]):
            version = app["versions"][0]
            self.assertEqual(version["buildNumber"], build)
            self.assertEqual(version["buildVersion"], build)

    def test_legacy_release_line(self):
        releases = [dict(self.stable, tag_name="v5.2.1+261211"),
                    dict(self.stable, tag_name="v1.2.0", prerelease=True),
                    dict(self.stable, tag_name="v1.1.1", assets=[]),
                    dict(self.stable, tag_name="v1.1.0+10"),
                    dict(self.stable, tag_name="v1.0.2+6")]
        with patch.object(u.subprocess, "check_output", return_value=u.json.dumps(releases)):
            self.assertEqual(u.latest("demo/demo", "v1.", False)["tag_name"], "v1.1.0+10")
            self.assertEqual(u.latest("demo/demo", "v1.")["tag_name"], "v1.2.0")
            with self.assertRaises(ValueError):
                u.latest("demo/demo", "v2.")
