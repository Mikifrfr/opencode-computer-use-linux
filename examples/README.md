# Examples

Code Mode scripts and test pages for the `desktop.*` tools. They work with the OpenCode Computer Use plugin on the platform's fixture/apps noted below.

- **`three-apps.js`** — **Windows-only** Code Mode example that drives three Windows apps in one call: Notepad (launch, position, type, verify through UI Automation, close), Calculator (`7 × 8 = 56` via semantic `InvokePattern` buttons, verified through UIA), and Paint (repeated real mouse-drag strokes drawing a simple house scene, then close). It expects a 1920×1080 layout with apps placed in a 1080 px area starting at x=840, and Polish-localized Calculator/Paint controls; adjust `OX` and the button names for other layouts or locales.
- **`fixture-test.js`** — feature test that works against both deterministic fixture apps: the Windows WPF fixture (`test/CuaFixtureApp`) and the Linux GTK fixture (`test/linux_fixture`). It targets the window title substring `"CUA Fixture App"`, which matches on both platforms, and exercises semantic set-value, toggle, selection, invoke, an async wait, a modal dialog, a click-text/OCR step, password-field blocking, and emergency stop/resume. When writing your own scripts, target the fixture by app identity `cuafixtureapp.exe` on Windows or `cua-fixture` on Linux (the title substring `CUA Fixture App` works on both).
  - Windows: build and start `test/CuaFixtureApp` (`dotnet build test/CuaFixtureApp/CuaFixtureApp.csproj -c Release`, then run `test\CuaFixtureApp\bin\Release\net8.0-windows\CuaFixtureApp.exe`).
  - Linux: start the fixture with `./test/linux_fixture/cua-fixture` (or `python3 test/linux_fixture/cua_fixture.py`). It needs GTK 3 (`python3-gi`, `gir1.2-gtk-3.0`) and exposes the same control names: `Name`, `Enable feature`, `First item`/`Second item`/`Third item`, `Apply`, `Open dialog`, `Dialog OK`, `Reset`, `Secret password`, and `Fixture OCR 8642`. If `tesseract` is not installed, the `click_text` step still succeeds through the visible text label's semantic node (via mouse fallback) instead of OCR.
- **`minesweeper.html`** — an accessible local Minesweeper page for UI automation testing. Every tile is a real `<button>` whose `aria-label` describes its state (`Row 4 Column 5 hidden`, `revealed 2`, `revealed blank`, `flagged`), so it can be read through accessibility (UI Automation on Windows, browser AT-SPI on Linux) and played with ordinary clicks and right-clicks. First click is always safe, right-click toggles flags, and `?seed=123` gives a deterministic board. Open it in Chrome, Chromium, Edge, or Firefox, optionally in app mode.

  Windows (Chrome/Edge):

  ```powershell
  & "C:\Program Files\Google\Chrome\Application\chrome.exe" --force-renderer-accessibility `
    --user-data-dir="$env:TEMP\ms-chrome" --app="file:///C:/path/to/minesweeper.html?seed=123" `
    --window-size=1080,1080 --window-position=840,0
  ```

  Linux (Chrome/Chromium):

  ```bash
  google-chrome --force-renderer-accessibility \
    --user-data-dir="${TMPDIR:-/tmp}/ms-chrome" --app="file:///path/to/minesweeper.html?seed=123" \
    --window-size=1080,1080 --window-position=840,0
  # or: chromium ... (same flags)
  ```

  Linux (Firefox):

  ```bash
  firefox --new-window "file:///path/to/minesweeper.html?seed=123"
  ```

  Firefox does not honor Chrome's `--window-position` flags; use `desktop.window({ action: "set_bounds", target: "firefox", ... })` if you need a specific layout. On Linux, tesseract is optional — the tile labels are real accessible button names, so `ax`/`auto` observation and `click_text` work without OCR.
