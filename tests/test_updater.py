"""Self-update: version rules, picking the right file, checksum checks, and the script that finishes the job."""

import hashlib
import io
import json
import os

import pytest

from chromecast_audio import updater as u

BASE = u.DOWNLOAD_PREFIX + "v1.5.0/"


def release_json(**extra):
    data = {"tag_name": "v1.5.0", "html_url": u.REPO_URL + "/releases/tag/v1.5.0", "body": "notes",
            "draft": False, "prerelease": False,
            "assets": [{"name": n, "browser_download_url": BASE + n, "size": 10} for n in (
                "ChromecastAudio-x64-setup.exe", "ChromecastAudio-arm64-setup.exe", "ChromecastAudio-x64.msi",
                "ChromecastAudio-x64-portable.exe", "ChromecastAudio-arm64-portable.exe", "SHA256SUMS.txt")]}
    data.update(extra)
    return data


def test_versions_compare_numerically_not_as_text():
    assert u.parse_version("v1.4.10") == (1, 4, 10)
    assert u.is_newer("1.4.10", "1.4.9") and u.is_newer("v2.0", "1.9.9") and u.is_newer("1.5.0", "1.4.1")
    assert not u.is_newer("1.4.1", "1.4.1") and not u.is_newer("1.4", "1.4.0") and not u.is_newer("1.3.9", "1.4.0")
    assert not u.is_newer("nightly", "1.4.0") and not u.is_newer("1.5.0", "garbage")


@pytest.mark.parametrize("kind, arch, name", [("installer", "x64", "ChromecastAudio-x64-setup.exe"),
                                              ("installer", "arm64", "ChromecastAudio-arm64-setup.exe"),
                                              ("portable", "arm64", "ChromecastAudio-arm64-portable.exe")])
def test_the_file_for_this_pc_is_picked(kind, arch, name):
    rel = u.release_from_json(release_json(), kind, arch)
    assert rel.version == "1.5.0" and rel.asset_name == name and rel.asset_url == BASE + name
    assert rel.sums_url == BASE + "SHA256SUMS.txt" and rel.downloadable


def test_a_manual_copy_gets_the_page_but_no_download():
    rel = u.release_from_json(release_json(), "manual", "x64")
    assert not rel.downloadable and rel.page.startswith(u.REPO_URL)


def test_drafts_prereleases_and_odd_tags_are_ignored():
    assert u.release_from_json(release_json(draft=True), "installer", "x64") is None
    assert u.release_from_json(release_json(prerelease=True), "installer", "x64") is None
    assert u.release_from_json(release_json(tag_name="nightly"), "installer", "x64") is None
    assert u.release_from_json("not a dict", "installer", "x64") is None


def test_a_file_from_anywhere_but_this_projects_releases_is_refused():
    data = release_json()
    for a in data["assets"]:
        a["browser_download_url"] = "https://evil.example.com/" + a["name"]
    assert not u.release_from_json(data, "installer", "x64").downloadable
    data = release_json(html_url="https://evil.example.com/page")
    assert u.release_from_json(data, "installer", "x64").page == u.RELEASES_PAGE


def test_the_checksum_is_found_by_file_name():
    sums = f"{'a' * 64}  ChromecastAudio-x64-setup.exe\r\n{'B' * 64} *other.exe\n"
    assert u.expected_hash(sums, "ChromecastAudio-x64-setup.exe") == "a" * 64
    assert u.expected_hash(sums, "other.exe") == "b" * 64
    assert u.expected_hash(sums, "missing.exe") is None and u.expected_hash("junk", "x") is None


class FakeNet:
    """Stands in for urlopen: serves the checksum file and the installer from memory."""

    def __init__(self, payload=b"installer-bytes", sums_hash=None, with_sums=True):
        self.payload, self.with_sums = payload, with_sums
        self.sums_hash = sums_hash or hashlib.sha256(payload).hexdigest()
        self.asked = []

    def __call__(self, url):
        self.asked.append(url)
        if url.endswith("SHA256SUMS.txt"):
            body = f"{self.sums_hash}  ChromecastAudio-x64-setup.exe\n".encode() if self.with_sums else b"\n"
        else:
            body = self.payload
        r = io.BytesIO(body)
        r.headers = {"Content-Length": str(len(body))}
        return _Ctx(r)


class _Ctx:
    def __init__(self, r):
        self.r = r
        self.headers = r.headers

    def read(self, n=-1):
        return self.r.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def rel():
    return u.release_from_json(release_json(), "installer", "x64")


def test_a_good_download_is_kept(monkeypatch, tmp_path, rel):
    monkeypatch.setattr(u, "_open", FakeNet())
    seen = []
    path = u.download(rel, str(tmp_path), seen.append)
    assert open(path, "rb").read() == b"installer-bytes" and seen[-1] == 1.0
    assert not os.path.exists(path + ".part")


def test_a_download_that_does_not_match_is_thrown_away(monkeypatch, tmp_path, rel):
    monkeypatch.setattr(u, "_open", FakeNet(sums_hash="0" * 64))
    with pytest.raises(u.UpdateError, match="checksum"):
        u.download(rel, str(tmp_path))
    assert os.listdir(tmp_path) == []


def test_no_checksum_means_no_install(monkeypatch, tmp_path, rel):
    monkeypatch.setattr(u, "_open", FakeNet(with_sums=False))
    with pytest.raises(u.UpdateError):
        u.download(rel, str(tmp_path))


def test_a_file_already_fetched_and_intact_is_not_downloaded_again(monkeypatch, tmp_path, rel):
    net = FakeNet()
    monkeypatch.setattr(u, "_open", net)
    first = u.download(rel, str(tmp_path))
    net.asked.clear()
    assert u.download(rel, str(tmp_path)) == first
    assert all(x.endswith("SHA256SUMS.txt") for x in net.asked)


def test_old_downloads_are_cleaned_up(tmp_path):
    for n in ("1.4.0-old.exe", "x.exe.part", "keep.exe", "notes.txt"):
        (tmp_path / n).write_text("x")
    u.prune(str(tmp_path), keep=str(tmp_path / "keep.exe"))
    assert sorted(os.listdir(tmp_path)) == ["keep.exe", "notes.txt"]


def test_the_installer_script_runs_silently_waits_for_us_and_reopens_the_app():
    s = u.build_script("installer", r"C:\u\setup.exe", r"C:\App\Chromecast Audio.exe", True, keep_startup=False,
                       tray=True, wait_pid=1234)
    assert '"C:\\u\\setup.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /MERGETASKS="!startup"' in s
    assert 'PID eq 1234' in s and s.index("PID eq 1234") < s.index("/VERYSILENT")
    assert 'start "" "C:\\App\\Chromecast Audio.exe" --tray' in s and s.index("/VERYSILENT") < s.index("start ")
    assert s.rstrip().endswith('del /f /q "%~f0"')                     # it tidies itself away


def test_a_closed_app_is_not_reopened_and_startup_is_kept_as_chosen():
    s = u.build_script("installer", r"C:\u\setup.exe", r"C:\App\a.exe", False, keep_startup=True)
    assert "start " not in s.replace("/restart", "") and '/MERGETASKS="startup"' in s


def test_the_portable_script_swaps_the_file_once_the_old_one_lets_go():
    s = u.build_script("portable", r"C:\u\new.exe", r"C:\Tools\app.exe", True, tray=False)
    assert 'move /y "C:\\u\\new.exe" "C:\\Tools\\app.exe"' in s and "goto again" in s
    assert s.rstrip().splitlines()[-2] == 'start "" "C:\\Tools\\app.exe"'


def test_percent_signs_in_a_path_cannot_expand_in_the_script():
    assert "50%%" in u.build_script("installer", r"C:\50%\setup.exe", r"C:\a.exe", False)


def test_a_manual_copy_cannot_apply_an_update():
    with pytest.raises(u.UpdateError):
        u.build_script("manual", "a", "b", True)


def test_launching_writes_the_script_and_starts_it_detached(monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(u.subprocess, "Popen", lambda *a, **k: started.append((a, k)))
    pkg = tmp_path / "setup.exe"
    pkg.write_bytes(b"x")
    u.launch_update("installer", str(pkg), True, exe=r"C:\App\a.exe", wait_pid=7)
    (args, kw), = started
    assert args[0][:3] == ["cmd.exe", "/d", "/c"] and args[0][3].endswith("apply-update.cmd")
    assert kw["creationflags"] & 0x08000000 and not kw["creationflags"] & 0x8 and os.path.exists(args[0][3])


def wait_done(up, timeout=5):
    import time

    t = time.time()
    while up.busy and time.time() - t < timeout:
        time.sleep(0.01)


def test_the_worker_reports_each_step_and_stages_the_file(monkeypatch, tmp_path):
    rel = u.release_from_json(release_json(), "installer", "x64")
    monkeypatch.setattr(u, "fetch_latest", lambda kind=None, architecture=None: rel)
    monkeypatch.setattr(u, "_open", FakeNet())
    events = []
    up = u.Updater(lambda stage, **d: events.append(stage), folder=str(tmp_path), kind="installer", current="1.4.1")
    assert up.check(download=True)
    wait_done(up)
    assert events[0] == "checking" and "available" in events and events[-1] == "ready" and up.ready
    assert "downloading" in events


def test_up_to_date_and_offline_are_quiet(monkeypatch, tmp_path):
    rel = u.release_from_json(release_json(), "installer", "x64")
    events = []
    up = u.Updater(lambda stage, **d: events.append((stage, d)), folder=str(tmp_path), kind="installer", current="1.5.0")
    monkeypatch.setattr(u, "fetch_latest", lambda kind=None, architecture=None: rel)
    up.check(download=True)
    wait_done(up)
    assert events[-1][0] == "current" and not up.ready

    def offline(kind=None, architecture=None):
        raise OSError("no network")

    events.clear()
    monkeypatch.setattr(u, "fetch_latest", offline)
    up.check(download=True)
    wait_done(up)
    assert events[-1][0] == "error" and "internet" in events[-1][1]["message"]


def test_a_check_does_not_start_while_one_is_running():
    up = u.Updater(lambda *a, **k: None, kind="installer")
    up.busy = True
    assert up.check(download=True) is False


def test_a_manual_copy_never_downloads(monkeypatch, tmp_path):
    rel = u.release_from_json(release_json(), "manual", "x64")
    monkeypatch.setattr(u, "fetch_latest", lambda kind=None, architecture=None: rel)
    events = []
    up = u.Updater(lambda stage, **d: events.append(stage), folder=str(tmp_path), kind="manual", current="1.4.1")
    up.check(download=True)
    wait_done(up)
    assert events[-1] == "available" and not up.ready and not up.apply(relaunch=True)


def test_how_this_copy_was_installed(monkeypatch, tmp_path):
    assert u.install_kind() == "manual"                                # running from source
    exe = tmp_path / "Chromecast Audio.exe"
    exe.write_bytes(b"x")
    monkeypatch.setattr(u.sys, "frozen", True, raising=False)
    monkeypatch.setattr(u.sys, "executable", str(exe))
    monkeypatch.setattr(u.sys, "_MEIPASS", str(tmp_path / "_internal"), raising=False)
    assert u.install_kind() == "manual"                                # a one-folder build without our uninstaller
    (tmp_path / "unins000.exe").write_bytes(b"x")
    assert u.install_kind() == "installer"
    (tmp_path / "unins000.exe").unlink()
    monkeypatch.setattr(u.sys, "_MEIPASS", str(tmp_path.parent / "elsewhere" / "_MEI123"), raising=False)
    assert u.install_kind() == "portable"                              # unpacks itself to a temp folder


def test_the_latest_release_json_round_trips(monkeypatch):
    payload = json.dumps(release_json()).encode()
    monkeypatch.setattr(u, "_open", lambda url: _Ctx(type("R", (io.BytesIO,), {"headers": {}})(payload)))
    rel = u.fetch_latest("installer", "arm64")
    assert rel.asset_name == "ChromecastAudio-arm64-setup.exe"
