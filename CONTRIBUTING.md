# Contributing to Chromecast Audio for Windows

Thanks for helping! Bug reports, device test results ("works with my Nest Audio / LG TV / …"),
documentation fixes and pull requests are all welcome.

## Reporting a bug

Open a [bug report](https://github.com/saivaibhavv/Chrome-Cast-For-Windows/issues/new/choose) and include:

- App version (window footer) and download type (setup / MSI / portable, x64 / ARM64)
- Windows version and your speaker model
- What happened and what you expected
- The log file: `%APPDATA%\ChromecastAudio\app.log` (it holds no personal data beyond device names; check before posting)

## Development setup

```powershell
git clone https://github.com/saivaibhavv/Chrome-Cast-For-Windows.git
cd Chrome-Cast-For-Windows
python -m venv .venv; .venv\Scripts\activate
pip install -r requirements-dev.txt
python app.py --debug        # run the app
python -m pytest             # run tests
python -m ruff check .       # lint
```

To run a second copy next to an installed one without touching its settings, point it at
another folder: `$env:CHROMECAST_AUDIO_HOME = "$env:TEMP\cca-dev"`.

## Pull requests

1. Fork and create a branch from `main` (`feature/…` or `fix/…`).
2. Keep changes focused; add or update tests in `tests/` for protocol or logic changes.
3. Make sure `ruff check .` and `pytest` pass. CI runs both on x64 and ARM64.
4. Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).
5. Describe what changed and how you tested it (ideally on a real speaker).

## Protocol notes

The Cast Streaming implementation follows Google's
[Open Screen](https://chromium.googlesource.com/openscreen/+/refs/heads/main/cast/streaming/)
library. When changing packet formats, link the relevant Open Screen source in your PR.

## Releasing (maintainers)

1. Bump `__version__` in `chromecast_audio/__init__.py` and move **Unreleased** notes in `CHANGELOG.md` to the new version.
2. Commit, then tag and push: `git tag v1.2.0 && git push origin v1.2.0`.
3. The **Release** workflow builds the setup.exe, MSI and portable exe for x64 and ARM64 and publishes the GitHub Release.

By contributing you agree that your contributions are licensed under the [MIT License](LICENSE).
Please follow our [Code of Conduct](CODE_OF_CONDUCT.md).
