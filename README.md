# OpenCode Computer Use - Linux

Native, low-latency desktop interaction for [OpenCode](https://opencode.ai) V2 on **Linux**. An OpenCode server plugin exposes seven semantic `desktop.*` tools backed by a persistent Python helper: AT-SPI accessibility trees, X11/XWayland and native Wayland/COSMIC window control and capture, annotated screenshots, optional Tesseract OCR, real `/dev/uinput` mouse/keyboard input with smooth eased pointer gliding, incremental visual diffs, app-scoped permissions, sensitive-data redaction, and emergency stop.

This repository is the Linux port of [`opencode-computer-use`](https://github.com/Mikifrfr/opencode-computer-use). The original Windows helper, WPF fixture, and packaging scripts are kept in the tree for protocol parity, but Linux is the primary target of this repository; installation is source-checkout based.

**Install (Linux, source checkout, OpenCode 2.5+):**

```sh
git clone https://github.com/Mikifrfr/opencode-computer-use-linux.git
cd opencode-computer-use-linux
bash scripts/install.sh
```

The Linux port is installed from a source checkout; the npm package is not published for Linux. See [Requirements](#requirements) and [Installation](#installation) for details, and [Windows upstream reference](#windows-upstream-reference) for the inherited Windows implementation.

## Features

- **Semantic-first perception and action.** Read accessibility trees with stable `#N` element IDs, act through accessibility patterns/actions first, and get an automatic verification delta after every action. On Windows these are UI Automation patterns (`InvokePattern`, `ValuePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ScrollPattern`); on Linux they are AT-SPI actions, EditableText, Selection, and state/action interfaces. Real mouse/keyboard input is the fallback.
- **Works when accessibility is sparse.** Annotated screenshots, OCR (Windows OCR on Windows; optional `tesseract` CLI on Linux), `vision`/`both`/`ocr` modes, and `click_text` fall back gracefully for canvas, custom-drawn, and sparse-AX apps.
- **Incremental observations.** Repeated observations return only added/changed/removed elements, OCR deltas, and a cropped diff image around the largest changed region — or a compact "no changes" line with no image.
- **Real input and window control.** Windows: `SendInput` Unicode/typing, keyboard chords, mouse clicks, drags, wheel scrolling, clipboard-assisted paste with full clipboard snapshot/restore, and window focus/move/resize/bounds/close. Linux: `/dev/uinput` virtual keyboard/pointer with smooth eased pointer gliding (`pointerMoveMs`, default 200ms), compositor cursor-position feedback for exact multi-monitor coordinates, XTest fallback on native X11, AT-SPI semantic actions, COSMIC/Wayland toplevel actions and capture through the `cua-wl` sidecar, clipboard-assisted paste via `wl-clipboard`, and window focus/minimize/maximize/restore/close plus move/resize/bounds (X11 direct geometry; native Wayland via titlebar/corner drags with cursor-verified precision).
- **App-scoped policy and OpenCode approvals.** `allow` / `ask` / `deny` per app identity, live-reloaded from JSON. `ask` apps go through OpenCode's `ctx.permission.assert` (`desktop_use`), supporting Allow once / Allow always / Reject.
- **Sensitive-data protection in depth.** Password fields are masked, blacked out, and blocked for typing; secret patterns and Luhn-valid card numbers are redacted from accessibility/OCR text and screenshots; logs never contain typed text or values.
- **User-in-control safety.** Emergency stop persists across helper restarts (`desktop.control({action:"stop"})` on any platform, CLI `estop` on Linux, global hotkey `Ctrl+Alt+Shift+F12` on Windows). Windows also has a visible topmost click-through HUD/amber target border and a physical-input takeover guard (`USER_ACTIVE`).
- **Low-latency persistent helper.** On Windows, one framework-dependent .NET 8 process with a loopback HTTP JSON-RPC server, pooled/cached UIA worker, and no per-call PowerShell startup. On Linux, one persistent Python daemon (`helper/linux/desktop-helper`) speaking the same loopback HTTP JSON-RPC protocol with `X-CUA-Token`.
- **Self-contained Windows package.** The npm package ships the compiled Windows helper, server plugin, and agent skill. On Linux the helper, sidecar, scripts, and skill live in the source checkout and are registered locally.

## Requirements

### Linux

- A Linux desktop session (X11, XWayland, or Wayland; COSMIC toplevel support via the optional `cua-wl` sidecar)
- [OpenCode](https://opencode.ai/docs) V2.5 or newer on `PATH` (`opencode --version`)
- Python 3.10+
- PyGObject and introspection libraries: AT-SPI 2.0 (`gir1.2-atspi-2.0`), GTK 3 (`gir1.2-gtk-3.0`), GdkPixbuf (`gir1.2-gdkpixbuf-2.0`), Pango/PangoCairo (`gir1.2-pango-1.0`), and python-cairo (`python3-cairo`)
- Accessibility bus: `at-spi2-core` + D-Bus (usually already running on desktop systems)
- Optional Wayland sidecar build: `libwayland-dev` (wayland-client headers), `gcc`, `pkg-config` (CI also installs `libxkbcommon-dev`); without them `cua-wl` is skipped and the helper still works for X11/AT-SPI
- Write access to `/dev/uinput` for virtual keyboard/pointer injection on Wayland/XWayland and X11 (usually granted to the active seat user by udev ACLs; check with `test -w /dev/uinput`). On native X11 sessions the helper falls back to XTest when uinput is unavailable; on Wayland without uinput only text fallbacks (`wtype`/clipboard) remain and pointer actions return `INPUT_FAILED`
- Optional OCR: `tesseract` CLI and language data (`tesseract-ocr` plus e.g. `tesseract-data-eng` / `tesseract-data-pol`); without it OCR modes return no OCR text
- Optional Wayland clipboard/text helpers: `wl-clipboard` (`wl-copy`/`wl-paste`) and `wtype`; without clipboard support long text falls back to typing
- `xdotool` is **not** required

On Debian/Ubuntu, the runtime and build packages are typically:

```sh
sudo apt install python3 python3-gi gir1.2-atspi-2.0 gir1.2-gtk-3.0 \
  gir1.2-gdkpixbuf-2.0 python3-cairo gir1.2-pango-1.0 at-spi2-core \
  libwayland-dev libxkbcommon-dev gcc pkg-config \
  wl-clipboard tesseract-ocr
```

### Windows (upstream reference)

The Windows helper, WPF fixture, and installer live in the upstream [`opencode-computer-use`](https://github.com/Mikifrfr/opencode-computer-use) repository; the files are kept here for protocol parity and shared tests.

- Windows 11 x64
- [OpenCode](https://opencode.ai/docs) V2.5 or newer on `PATH` (`opencode --version`)
- .NET 8 Desktop Runtime for the bundled helper — the installer checks for it and offers a winget install when it is missing (`winget install --id Microsoft.DotNet.DesktopRuntime.8 -e`)
- Windows OCR language resources for your UI language (the helper uses the installed `Windows.Media.Ocr` recognizer)
- Python 3.10+ only for the optional benchmark and fixture tooling (`test/benchmark.py` uses only the standard library)

## Installation

### Linux (source checkout)

```sh
git clone https://github.com/Mikifrfr/opencode-computer-use-linux.git
cd opencode-computer-use-linux
bash scripts/install.sh
```

`scripts/install.sh` is idempotent and:

1. Verifies `python3` (3.10+) and checks `opencode --version` when `opencode` is on `PATH`.
2. Builds the optional Wayland sidecar `helper/linux/cua-wl/cua-wl` via `scripts/build-helper-linux.sh` (best effort; skips cleanly when `gcc`, `pkg-config`, or wayland-client headers are missing).
3. Runs `helper/linux/desktop-helper install-policy` when the launcher exists (existing policy is kept; non-fatal on headless setups).
4. Registers this checkout's absolute path in the global OpenCode config `plugins` array and adds `{ "action": "desktop_use", "resource": "*", "effect": "ask" }` to `permissions` when no `desktop_use` rule is configured yet. JSONC comments and formatting are preserved. It prefers `node` + the repo's `jsonc-parser` dependency via `scripts/install.mjs`; when `node_modules/jsonc-parser` is not installed it falls back to an embedded Python JSONC-preserving editor, so no `npm install` is required for the shell installer.
5. Checks `helper/linux/desktop-helper version` and prints dependency hints unless `--no-runtime` is passed.

On Linux the installer does **not** run `opencode plugin add @mikifrfr/opencode-computer-use-linux@latest` (the package is not published for Linux yet). Registering the local checkout in `plugins` uses the same OpenCode plugin loading path that a published package would use.

Options are shared with the Windows installer:

| Flag | Effect |
| --- | --- |
| `-n`, `--dry-run` | Print the steps without changing anything |
| `-y`, `--yes` | Assume yes (Windows: install .NET runtime with winget; Linux: accepted for parity, no prompts) |
| `--no-runtime` | Skip the DesktopHelper runtime/version check |
| `-h`, `--help` | Show usage |

You can also run `node scripts/install.mjs` directly from the checkout if `node_modules` is installed (`npm install` / `bun install`), or run `bash scripts/install.sh`. OpenCode applies plugin and configuration changes live; if the desktop tools are not listed yet, run `/reload` in the TUI (or `opencode reload`). The plugin registers its `computer-use` skill directly, so nothing needs to be copied into `~/.config/opencode/skills/`.

#### Manual Linux install

If you prefer not to run the installer, add this checkout to your global `~/.config/opencode/opencode.json(c)`:

```jsonc
{
  "plugins": [
    "/absolute/path/to/opencode-computer-use-linux"
  ],
  "permissions": [
    { "action": "desktop_use", "resource": "*", "effect": "ask" }
  ]
}
```

Then build/install the helper pieces from the checkout:

```sh
bash scripts/build-helper-linux.sh              # optional Wayland sidecar (best effort)
helper/linux/desktop-helper install-policy      # default app policy if missing
helper/linux/desktop-helper version             # prints 1.0.0 when the Python helper loads
```

The `desktop_use` rule is required: OpenCode's base permission policy allows unmatched actions, so without it the helper's per-app approval requests would resolve silently. With the rule, every action on an app that is not pre-approved prompts with **Allow once / Allow always / Reject**. The plugin's bundled policy still applies its own `allow` / `ask` / `deny` rules first.

The helper creates the default policy at `${XDG_CONFIG_HOME:-~/.config}/opencode/computer-use/policy.json` and keeps runtime state in `${XDG_DATA_HOME:-~/.local/share}/opencode-computer-use/` (`token`, `audit.jsonl`, `helper.log`, and the `HALT` flag). Runtime-state and policy directory names stay `opencode-computer-use` for compatibility with existing setups. `OPENCODE_CUA_STATE_DIR`, `OPENCODE_CUA_POLICY`, `OPENCODE_CUA_PORT`, and `OPENCODE_CUA_HELPER` override the defaults.

#### Verify Linux

```sh
# Helper CLI (ensure auto-starts the daemon on first use)
helper/linux/desktop-helper version
helper/linux/desktop-helper status
helper/linux/desktop-helper ensure

# In OpenCode (Code Mode):
#   tools.desktop.control({ action: "status" })
#   tools.desktop.windows()
```

For a packaged layout, `bin/DesktopHelper` is preferred when present; in a source checkout the plugin uses `helper/linux/desktop-helper`. The first tool call starts the persistent helper if it is not already running.

### Windows (upstream reference)

Windows installation and npm packaging are maintained in the original [`opencode-computer-use`](https://github.com/Mikifrfr/opencode-computer-use) repository (`npx @mikifrfr/opencode-computer-use`). The C# helper under `helper/`, the WPF fixture under `test/CuaFixtureApp/`, and the Windows installer scripts are kept in this tree so the shared plugin, wire protocol, and tests stay in parity. On Windows the helper uses the same policy and state paths as before (`~/.config/opencode/computer-use/policy.json` and `%LOCALAPPDATA%\opencode-computer-use\`).

## Tools

All seven tools are registered in the `desktop` namespace and are available in Code Mode as `tools.desktop.*` (or as `desktop_*` tools when Code Mode is disabled). The schema is identical across Linux and Windows.

| Tool | Purpose |
| --- | --- |
| `desktop.windows` | List visible top-level windows, handles/IDs, app identities, bounds, policy effect, monitors and cursor. Windows handles are HWNDs; Linux IDs are X11/Wayland/AT-SPI window identifiers. Titles/bounds of ask/deny apps are hidden. |
| `desktop.launch` | Policy-checked launch of an app alias, command/executable name, or absolute path; waits for the real main window and observes it. Linux accepts names like `firefox` and `cosmic-edit`; Windows accepts aliases like `notepad`, `paint`, `calculator`, `settings`, `firefox`, `edge`, `chrome`, `explorer` or an `.exe` and resolves UWP `ApplicationFrameHost.exe` hosts to the real app exe (e.g. `CalculatorApp.exe`). |
| `desktop.observe` | Perception: `auto` (accessibility tree + screenshot, OCR fallback when AX is sparse), `ax`, `vision` (screenshot + OCR), `both`, or `ocr`. Incremental by default: stateful element IDs (`#N`), semantic deltas, OCR deltas, and cropped diff images. Supports `region`, `full`, `includeScreenshot`, `annotate`, `maxWidth`, `diff`, `textLimit`. |
| `desktop.act` | Semantic-first actions (element IDs): `click`, `double_click`, `right_click`, `middle_click`, `hover`, `drag`, `scroll`, `type`, `set_value`, `key`, `invoke`, `toggle`, `select`, `expand`, `collapse`, `focus`, `scroll_into_view`, `click_text`. Every call returns an automatic verification delta/image (unless `observe:false`). Reports which mechanism (`via`) was used. |
| `desktop.window` | `focus`, `minimize`, `maximize`, `restore`, `move`, `resize`, `set_bounds`, `close` with verification and auto-follow of dialogs where supported. Wayland compositors may restrict some operations. |
| `desktop.wait` | Poll for `text` (accessibility tree, optional OCR), `window`, `focus`, `change` (pixel diff), or `time`; then verify. Emergency stop interrupts waits. |
| `desktop.control` | `status`, `stop` (emergency stop), `resume`, `release` (hide indicator), `policy`. |

### Interaction flow

```
desktop.windows / desktop.launch        orient, discover or start the app
desktop.observe (element tree + image)  semantic IDs and visual context
desktop.act element=N ...               accessibility action first, mouse/keyboard fallback, auto-observe delta
desktop.wait for=text ...               only for async work; no polling loops needed
desktop.observe full=true / vision      only when structure changed or AX is insufficient
```

Screenshot labels (`#N`) match the semantic element IDs. Coordinates are virtual-desktop pixels (multi-monitor, negative coordinates supported); Linux AT-SPI window-relative extents are converted to the helper's coordinates for you. Diff images show the largest connected changed region; the text header reports the number of changed regions and exact changed percentage, and the semantic tree delta lists all changes.

The agent playbook is registered as the `computer-use` skill and its source lives at [`skill/SKILL.md`](skill/SKILL.md).

## Architecture

```
OpenCode session (Code Mode / direct tool)
   │  @opencode/plugin server plugin (src/index.ts)
   │  - registers the desktop.* tools, desktop namespace, and computer-use skill
   │  - converts helper image payloads to OpenCode `file` content (data:image/jpeg;base64,...)
   │  - on APPROVAL_REQUIRED calls ctx.permission.assert(action="desktop_use", resources=[app], save=[app])
   ▼
Loopback JSON-RPC (127.0.0.1:47839, X-CUA-Token, no browser origins)
   ├─ Windows: persistent C# helper (bin/DesktopHelper.exe, .NET 8)
   └─ Linux:   persistent Python daemon (helper/linux/desktop-helper, or bin/DesktopHelper in a packaged layout)
```

### Linux helper

```
Python daemon (helper/linux/desktop-helper; Python shebang launcher)
   ├─ AT-SPI accessibility (PyGObject Atspi) — tree, roles/states, actions, EditableText, Selection
   ├─ X11 backend — window enumeration, bounds, focus/activation, capture, XTest input fallback
   ├─ Wayland sidecar helper/linux/cua-wl/cua-wl (C, optional, built with gcc + wayland-client)
   │    ├─ toplevel enumeration/actions via ext-foreign-toplevel-list-v1 +
   │    │  cosmic-toplevel-info-unstable-v1 / cosmic-toplevel-management-unstable-v1
   │    ├─ output/toplevel capture via ext-image-copy-capture-v1 + wl_shm
   │    └─ cursor-position tracking via pointer cursor capture sessions
   ├─ Input — /dev/uinput virtual keyboard + pointer (Wayland/XWayland/X11) with exact
   │  cursor-position feedback; XTest on native X11; wtype/wl-clipboard text fallbacks
   ├─ OCR — tesseract CLI (TSV word boxes) when installed
   ├─ Policy + audit (live-reloaded JSON, secret/password/card redaction, redacted JSONL audit log, metrics)
   └─ State dir (token, HALT flag, helper.log, audit.jsonl)
```

Key Linux implementation choices:

- **One persistent Python daemon.** No per-call Python startup; the helper speaks the same loopback HTTP JSON-RPC protocol and CLI (`serve`, `ensure`, `call`, `status`, `estop`, `resume`, `policy`, `release`, `install-policy`, `version`) as the Windows helper, using `X-CUA-Token` from `StateDir/token`.
- **AT-SPI first.** Semantic actions use AT-SPI actions, EditableText, Selection, and component interfaces before falling back to synthetic input. AT-SPI trees work over X11/XWayland/Wayland, though how much an app exposes depends on its toolkit/accessibility bridge.
- **X11/XWayland backend.** Window enumeration, geometry, focus/activation, move/resize/bounds, screenshots, and real mouse/keyboard input work for X11 windows (including XWayland apps). It uses atomic X11 property reads with an error handler so invalid windows never crash the daemon. Native Wayland geometry changes use the same virtual pointer: a titlebar drag moves the window and a bottom-right corner drag resizes it, then the new bounds are verified against compositor geometry.
- **COSMIC/Wayland sidecar (`cua-wl`).** A small dependency-light C program (wayland-client + wl_shm) that speaks a line-oriented protocol over stdin/stdout; it implements output/toplevel listing, toplevel actions, output/toplevel capture, and cursor-position tracking via `ext-image-copy-capture` pointer cursor sessions. The helper skips it cleanly when it is not built or the compositor does not advertise the protocols.
- **Input injection.** On Wayland/COSMIC and X11 the helper creates virtual input devices through `/dev/uinput`: a keyboard (all key codes, characters mapped through the active XKB keymap with clipboard paste for unsupported Unicode) and a pointer (relative motion, buttons, wheel, drag). Pointer moves glide smoothly along an eased, subtly curved path (distance-scaled duration up to policy `pointerMoveMs`, default 200ms; set `pointerMoveMs: 0` to disable smoothing) and are verified against the compositor cursor position so coordinate clicks land exactly across multiple monitors/outputs. Smooth gliding also applies before drags (window titlebar/corner drags, region selections) and to XTest on native X11. The virtual devices are warmed up at daemon start. Native X11 sessions fall back to XTest when `/dev/uinput` is not writable.
- **OCR via tesseract.** When `tesseract` is installed, the helper writes a PPM screenshot and parses tesseract's TSV word boxes into lines/words with screen coordinates (language auto-selected from locale with `eng` fallback; override with `OPENCODE_CUA_OCR_LANG`). Without tesseract, `vision`/`ocr` return no OCR text and the helper relies on AT-SPI + screenshots.
- **Clipboard/text.** Long-text paste uses `wl-clipboard` (`wl-copy`/`wl-paste`) when available and the clipboard holds text only; otherwise it falls back to typing. `wtype` is an optional text fallback when `/dev/uinput` is unavailable.

### Windows helper

```
Persistent C# helper (bin/DesktopHelper.exe, .NET 8)
   ├─ UIA service (MTA STA worker, CacheRequest, 5s traversal timeout + worker replacement)
   ├─ Vision pipeline (GDI BitBlt / PrintWindow, 48px-cell pixel diff, connected clusters, annotation, redaction, JPEG)
   ├─ Windows.Media.Ocr (WinRT, installed recognizer; serialized, async)
   ├─ Input (SendInput Unicode/scan-code keys, mouse, wheel, drag, clipboard-assisted paste with full clipboard snapshot/restore)
   ├─ Window manager (EnumWindows, DWM frame bounds, foreground activation, DWM/UWP host resolution)
   ├─ Overlay thread (WinForms HUD + target border, topmost/click-through/no-activate, WDA_EXCLUDEFROMCAPTURE, global hotkey, low-level physical-input hooks)
   └─ Policy + audit (live-reloaded JSON, secret/password/card redaction, redacted JSONL audit log, metrics)
```

Key Windows implementation choices:

- **One persistent native process.** No per-call PowerShell/UIA/Python startup. The helper is a framework-dependent .NET 8 executable with a small dependency footprint; its loopback HTTP server uses a raw `TcpListener`, no admin URL ACL or proxy.
- **UI Automation first with cache.** `CacheRequest` fetches properties and pattern objects in one traversal. `InvokePattern`, `ValuePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ScrollPattern` and `Focus` are used before synthetic input. TextPattern reads documents (Notepad) whose text is not exposed via ValuePattern.
- **Modal-safe Invoke.** `InvokePattern.Invoke` can block in the provider UI thread when a button opens a modal dialog. Invoke uses a short 800ms timeout and treats timeout as "dispatched"; the worker is replaced and the automatic observation follows the new foreground dialog.
- **Incremental perception.** Each session/window keeps the previous element signatures and BGRA pixels. Observations return added/changed/removed elements and OCR deltas; unchanged observations return a one-line text result with no image. Pixel diffs are clustered; a crop around the largest changed region (with padding) is returned instead of the full window, while the semantic delta carries all changes.
- **No overlay artifacts.** GDI `CopyFromScreen` still captures layered windows even with `WDA_EXCLUDEFROMCAPTURE`, so the HUD/border are synchronously hidden only for the capture (300ms guard) and restored immediately after. Full-window `BitBlt` `CAPTUREBLT` enum validation issues are avoided.
- **Sensitive data protection in depth.**
  - Password fields (`IsPassword`) never expose their value; text is replaced and the region is blacked out in screenshots.
  - Secret patterns (API keys, cloud keys, JWTs, private keys, bearer tokens, credential assignments, Luhn-valid card numbers) are redacted in UIA values/names and OCR text, including common OCR confusions (`:`/`=`/em dash). Matching elements/OCR lines are blacked out in output images.
  - Typing into password fields is blocked (`PASSWORD_FIELD_BLOCKED`) and typing secret-looking strings is blocked (`SECRET_BLOCKED`).
  - Typed text, element values, keys, and window titles are never written to the audit log. Logs contain only methods, actions, app names, durations, and error codes.
  - Long text paste snapshots **all HGLOBAL clipboard formats** (including shell file lists), sets Unicode text, pastes, and restores the snapshot. If the clipboard holds non-snapshot-able formats, it falls back to paced Unicode typing. `protect.useClipboardForLongText` can disable this path.
- **Emergency stop.** Global hotkey `Ctrl+Alt+Shift+F12` (fallbacks F11/F10 if registration fails), `desktop.control(action="stop")`, or `DesktopHelper.exe estop` all set an atomic halt flag, release held inputs, replace the indicator with a red STOPPED banner, and persist a `HALT` file across helper restarts. `/stop` is handled outside the action gate so it interrupts long waits. All tools except control/status fail with `HALTED` until `desktop.control(action="resume")`.
- **Visible activity indicator.** A topmost, click-through, non-activating HUD (pulse dot, active app/action, hotkey reminder) appears on the target monitor for every observation/action and lingers for 1.8s; an amber border tracks the target window while input is active. Both are `WDA_EXCLUDEFROMCAPTURE` and excluded from captures.
- **Human takeover guard.** Low-level keyboard/mouse hooks ignore injected events and record physical activity. If physical input occurred within the last 650ms, input actions fail with `USER_ACTIVE` rather than fighting the user.
- **UWP host resolution.** Top-level `ApplicationFrameHost.exe` windows are mapped via their child `Windows.UI.Core.CoreWindow` to the real app exe for policy, launch matching, and approval (Calculator, Settings, etc.).

## Policy and permissions

`${XDG_CONFIG_HOME:-~/.config}/opencode/computer-use/policy.json` (on Windows `~/.config/opencode/computer-use/policy.json`; override with `OPENCODE_CUA_POLICY`) is reloaded on every call. If the file is missing, the helper creates and uses the defaults; [`policy.example.json`](policy.example.json) shows the generated Linux default policy.

- `defaultEffect`: `ask` for apps not listed. `apps` maps executable/app identities to `allow`, `ask`, or `deny` with optional `observe`/`input` booleans and a `reason`.
- Denied apps always win. On Windows the default policy allows `notepad.exe`, `calculatorapp.exe`, `mspaint.exe`, `firefox.exe`, `msedge.exe`, `chrome.exe`, `systemsettings.exe`, and the local test fixture `cuafixtureapp.exe`; `explorer.exe` asks; password managers, shells/terminals, `opencode.exe`, registry/credential UI tools are denied.
- On Linux the helper uses Linux process/app identities (for example `firefox`, `cosmic-edit`, and the local test fixture `cua-fixture`); terminals/shells, OpenCode itself, and password managers are denied, and unknown apps ask by default. Edit `apps` with the Linux app identities you use.
- For an `ask` app, the helper returns `APPROVAL_REQUIRED {app, capability}`. The plugin calls `ctx.permission.assert({action:"desktop_use", resources:[app], save:[app], ...})`. With the global rule `{ "action": "desktop_use", "resource": "*", "effect": "ask" }` in place, OpenCode prompts. **Allow once** retries only that call; **Allow always** stores a saved allow rule; **Reject** aborts without side effects.
- `pointerMoveMs` (default `200`, clamped `0..1500`, Linux): maximum duration of the smooth eased pointer glide between positions; short moves finish faster, and `0` makes pointer moves instant.
- Editing the policy file takes effect immediately. A parse error keeps the last good policy and reports `lastError`.

Protection flags under `protect`:

```json
{
  "redactSecretsInOutput": true,
  "blockPasswordFields": true,
  "blockSecretTyping": true,
  "redactTypedTextInLogs": true,
  "redactScreenshotRegions": true,
  "redactEmails": false,
  "useClipboardForLongText": true
}
```

## Emergency stop and status

- **Windows user hotkey:** press **Ctrl+Alt+Shift+F12** at any time, even during a hung/blocking call.
- **Linux:** there is no guaranteed global emergency hotkey on Wayland; use the tool or CLI below (the halt persists across helper restarts via the state dir `HALT` flag).
- **Agent/tools:** `tools.desktop.control({action:"stop"})`, then after resolving the cause `tools.desktop.control({action:"resume"})`.
- **CLI (Linux):** `helper/linux/desktop-helper status | estop | resume | release | policy`.
- **CLI (Windows):** `DesktopHelper.exe status | resume | estop | release` (in `bin\` for a source checkout, or inside the installed package's `bin\` in OpenCode's plugin cache).
- `desktop.control({action:"status"})` reports armed/halted state, indicator/capture-exclusion, hotkey/hooks, OCR language, policy summary and rolling latency metrics (fields vary where a platform feature does not apply).

## Examples

The [`examples/`](examples/README.md) directory contains runnable Code Mode scripts and a test page:

- [`three-apps.js`](examples/three-apps.js) — **Windows-only**: drives Notepad, Calculator, and Paint in one call: launch, position, type and verify through UIA, invoke semantic buttons, draw with repeated real mouse-drag strokes, and close cleanly.
- [`fixture-test.js`](examples/fixture-test.js) — cross-platform feature test against `"CUA Fixture App"` (Windows WPF fixture `test/CuaFixtureApp` or Linux GTK fixture `test/linux_fixture`): set-value, toggle, selection, invoke, an async wait, a modal dialog, a click-text/OCR step, password-field blocking, and emergency stop/resume.
- [`minesweeper.html`](examples/minesweeper.html) — an accessible local Minesweeper page for UI automation testing. Tiles are real buttons with descriptive `aria-label` states, first click is safe, right-click flags, and `?seed=123` gives a deterministic board. Launch instructions for Chrome/Chromium/Edge and Firefox on Windows and Linux are in [`examples/README.md`](examples/README.md).

On Linux, start the GTK fixture with `./test/linux_fixture/cua-fixture` (or `python3 test/linux_fixture/cua_fixture.py`); the launcher sets the app identity to `cua-fixture`, and the window title is `"CUA Fixture App"` so title-substring targets work on both platforms. The fixture's `Fixture OCR 8642` text is a visible clickable label that is also exposed semantically, so `click_text` works without Tesseract; with Tesseract installed, OCR can read it too.

## Research and what was reused

Existing implementations were reviewed before writing components:

- **Windows-MCP (CursorTouch)** — Windows MCP server using UI Automation, screenshot backends (dxcam/mss/Pillow), UIA provider timeouts and excluded processes, desktop ownership/indicator, physical takeover, and an existing MCP client UI. We reused the ideas of UIA-first snapshots with capped trees, provider timeouts, visible ownership indication, and physical takeover, but implemented a native persistent helper and OpenCode-native tools/permissions instead of a Python MCP server. <https://github.com/CursorTouch/Windows-MCP>
- **Microsoft UFO² / UFO³** — HostAgent + AppAgent split, Windows UIA + Win32 + COM hybrid actions, speculative multi-actions, hybrid control detection. We reused hybrid semantic + native input and a single agent-facing observation/action loop without a second LLM orchestrator. <https://github.com/microsoft/UFO>
- **UI-TARS Desktop (ByteDance)** — vision-language grounding over screenshots. We kept a pure-pixel fallback (`vision` mode) and OCR text localization (`click_text`) while preferring accessibility semantics when available. <https://github.com/bytedance/UI-TARS-desktop>
- **FlaUI / pywinauto** — .NET and Python UI Automation wrappers. We used the built-in managed `System.Windows.Automation` client with `CacheRequest` and `TryGetCachedPattern` rather than adding a third-party wrapper, and a custom timeout worker to survive hung providers. <https://github.com/FlaUI/FlaUI>
- **OpenCode V2** — server plugin API (`Plugin.define`, `ctx.tool.transform`, `ctx.skill.transform`, `ctx.permission.assert`), tool content normalization (`type:"file"` with a `data:` URI is normalized into an image block), config/plugin discovery rules, npm package plugin caching. <https://opencode.ai/docs/build/plugins/server>, <https://opencode.ai/docs/plugins>
- **Linux platform components** — AT-SPI 2 (via PyGObject/Atspi), X11/XTest, Linux `/dev/uinput` virtual input devices, `cua-wl` with COSMIC/ext Wayland protocol XML definitions, `wl-clipboard`/`wtype` fallbacks, and the Tesseract CLI.
- **Windows platform components reused** — `Windows.Media.Ocr`, `Windows.UI.Automation` (managed UIA), `SendInput`, GDI `BitBlt`/`PrintWindow`, DWM frame bounds, WinForms layered forms, Win32 clipboard and `RegisterHotKey`.

The solution is self-contained: it does not wrap an existing automation framework at runtime.

## Verification and benchmarks

Test assets:

- `test/CuaFixtureApp` — deterministic WPF app (Windows) with a value text box, toggle, combo box, list, password box, fake API-key label, async Apply, modal dialog, and an OCR-only bitmap.
- `test/linux_fixture/` — deterministic GTK3 fixture (`cua_fixture.py` + executable `cua-fixture` launcher) mirroring the WPF app for Linux: `Name` entry, status label, `Enable feature` checkbox, `Choice` combo, `First item`/`Second item`/`Third item` list box with selection, `Secret password` password entry, fake API-key label, `Apply`/`Open dialog`/`Reset` buttons, async Apply with progress bar, modal `Fixture Dialog` with `Dialog OK`, footer label, and clickable `Fixture OCR 8642` text label. The launcher sets `argv[0]` to `cua-fixture` (app identity) and the window title is `CUA Fixture App`.
- `test/web_fixture.html` — Firefox page with an accessible form, canvas-only text, a hidden panel containing a secret-looking assignment, and an 1800px scroll tail.
- `test/benchmark.py` and `test/cua_client.py` — platform-aware direct helper RPC benchmark and small Python client used for tests/rehearsals. On Linux `benchmark.py` uses `helper/linux/desktop-helper`, launches `test/linux_fixture/cua-fixture`, and targets `cua-fixture`; on Windows it uses the existing `bin/DesktopHelper.exe` and WPF fixture paths. RPC params are snake_case on the wire and are accepted by the Linux helper too; the results schema is unchanged.
- `test/installer.test.mjs` — unit tests for the installer's argument parsing, config discovery, JSONC permission-rule/plugins-array editing, and helper runtime checks.

### Linux fixture benchmark

Start a desktop session with an accessibility bus (or CI uses `xvfb-run` + `dbus-run-session`), build/start the helper as needed, then run:

```sh
python3 test/benchmark.py
```

The script calls `helper/linux/desktop-helper ensure`, launches `test/linux_fixture/cua-fixture` through the helper, and records latency, incremental image bytes/pixels, semantic-vs-coordinate click, and reliability metrics to `test/benchmark_results.json` using the same schema as Windows. The checked-in `test/benchmark_results.json` now holds the Linux result below; the original Windows reference numbers are retained beneath it for comparison.

### Linux benchmark results

Measured live on CachyOS, COSMIC/Wayland with XWayland, 3440x1440 + 1920x1080, GTK fixture `cua-fixture` (`python3 test/benchmark.py`):

| Metric | Result |
| --- | --- |
| Full fixture screenshot | **38,917 bytes**, 800x709 JPEG |
| No-change observe (AT-SPI + capture + diff) | mean **51.9ms**, p50 **51ms**, p95 **56ms**; **0/30** false changes, **0/30** images returned |
| Semantic action core latency (`actMs`) | mean **0.32ms**, p50 **0.2ms**, p95 **1.3ms** |
| Action + settle + automatic delta observation | mean **190.7ms**, p50 **144ms**, p95 **352ms** |
| Per pattern `actMs` (p50 / p95) | ValuePattern 0.3/0.4ms · TogglePattern 0.1/0.2ms · SelectionItemPattern 0.2/0.5ms · InvokePattern 0.3/1.9ms |
| Incremental image size vs full screenshot | mean **6.8KB** vs **38.9KB** full — **82.5% fewer JPEG bytes** |
| Incremental image pixels vs full screenshot | mean **33,264px** vs **567,200px** full — **94.1% fewer pixels** |
| Semantic `InvokePattern` vs coordinate mouse click (same button) | p50 **0.3ms** vs **62.4ms** (~208× faster) |
| `wait_for text` after 450ms async worker | all satisfied, mean 374ms |
| Reliability | **60/60** actions succeeded and **60/60** verification checks passed |

`invoke` actions include a short bounded wait (up to 140ms) for newly appeared dialog windows so modal dialogs are auto-followed; that is why `invoke` totalMs is higher than the other patterns. Pointer moves glide smoothly by default (up to `pointerMoveMs`); coordinate clicks in this run started from a pointer already near the button, so the measured click was fast — moving from elsewhere adds the smooth glide duration.

### Windows reference benchmark results

Automated benchmark (`test/benchmark_results.json`, helper RPC path, 12 cycles, 30 no-change observations; measured on Windows 11, 3440×1440 + 1920×1080, OpenCode 2.5.x helper — **Windows reference, not a Linux measurement**):

| Metric | Result |
| --- | --- |
| No-change observe (UIA + capture + diff) | mean **125.8ms**, p50 **123ms**, p95 **145ms**; **0/30** false changes, **0/30** images returned |
| Semantic action core latency (`actMs`) | mean **8.2ms**, p50 **6.2ms**, p95 **13.8ms** |
| Action + settle + automatic delta observation | mean **201.4ms**, p50 **200ms**, p95 **215ms** |
| Per pattern `actMs` (p50 / p95) | ValuePattern 9.6/34ms · TogglePattern 11.7/13.8ms · SelectionItemPattern 5.5/6.9ms · InvokePattern 4.5/5.9ms |
| Incremental image size vs full screenshot | mean **6.0KB** vs **55.3KB** full — **89.1% fewer JPEG bytes** |
| Incremental image pixels vs full screenshot | mean **44,182px** vs **550,498px** full — **92.0% fewer pixels** |
| Semantic `InvokePattern` vs coordinate mouse click (same button) | p50 **11.3ms** vs **49.2ms** (~4.3× faster) |
| `wait_for text` after 450ms async worker | all satisfied, mean 572ms (polling overhead ~120ms) |
| Reliability | **60/60** actions succeeded and **60/60** verification checks passed |

Real-application tests performed on the development machine (Windows 11, 3440×1440 + 1920×1080 monitors, Polish UI locale):

- **Notepad (Windows 11 WinUI)** — launch 1.06s; AX observe 181–265ms; ValuePattern `set_value` act 4.1ms and full action+delta 145ms; Unicode typing (33 chars ~0.77s act) verified exact; 174-char clipboard-assisted paste 0.40–0.43s act, verified exact, and the pre-existing clipboard file list was restored intact; Ctrl+W save prompt handled with `click_text("Nie zapisuj")`; original tabs remained unmodified.
- **Firefox Developer Edition** — new-window launch with local test page fixed to ignore Firefox's transient 136×39 splash window; web content exposed through UIA (edit ValuePattern, Invoke buttons, text changes, scroll); UIA + annotated screenshot observe 133–257ms; vision OCR 94ms/11 lines and 148ms/19 lines; canvas-only text ("Canvas Only Text 9876") found by OCR and clicked with `click_text` (canvas handler reported coordinates); scrolling 1800px via wheel reached "Bottom Marker 31415" and `wait_for text` succeeded; bare `token=` text redacted in UIA; save prompt and window close tested.
- **Paint (WinUI)** — launch+observe 354ms (129 elements); drag drew a diagonal line and auto-diff verified; settled re-observe 132ms reported no changes; close produced an in-window save prompt, handled by `click_text("Nie zapisuj")`.
- **Calculator (UWP)** — launch via `ApplicationFrameHost` host resolved to `CalculatorApp.exe` (990ms); localized UIA buttons invoked semantically (`7 + 8 =`), history item verified; closed cleanly via WM_CLOSE.
- **OpenCode integration** — tools listed in the live Code Mode catalog; `tools.desktop.observe/act/window/launch/wait/control` executed through Code Mode with image attachments; denied app returned `APP_DENIED`; secret typing returned `SECRET_BLOCKED`; permission `ask` flow allowed-once via the official permission API and independently rejected via the official API (no saved rule left behind).
- **Multi-app workflow** — a single agent run executed `examples/three-apps.js` in one Code Mode call: Notepad typed and UIA-verified, Calculator evaluated `7 × 8 = 56` via semantic invoke, Paint accepted 71 real mouse-drag strokes, and all three apps closed cleanly.
- **Packaging** — the upstream Windows `npx` installer flow was exercised end-to-end against a local npm registry: `opencode plugin add @mikifrfr/opencode-computer-use@latest` installs from the packed tarball, preserves JSONC config, adds the approval rule, and OpenCode loads the package from its cache with the `computer-use` skill active and the bundled helper running. The Linux installer is source-checkout based (`bash scripts/install.sh`).
- **Safety** — `/stop` during a 6s wait interrupted it in 37ms (stop endpoint 17ms); global hotkey simulated via injected Ctrl+Alt+Shift+F12 halted automation; all subsequent calls returned `HALTED`; resume re-armed and restored the HUD; indicator window enumeration verified HUD 740×44 and target border 1916×1041 visible after hover, hidden after 2.4s linger, and excluded from capture; `WDA_EXCLUDEFROMCAPTURE=0x11` set; indicator artifacts no longer appear in screenshots.
- **Sensitive data** — fake API-key label redacted in AX and blacked out in screenshots; password field masked and blocked for `type` and `set_value`; injected clipboard snapshot restored 11 formats (user's copied files preserved).

### Linux verification performed

- `test/linux_fixture/cua-fixture` was launched under a live Wayland/COSMIC session and its AT-SPI tree verified: application identity `cua-fixture`, frame `CUA Fixture App`, text `Name` (editable, focusable), `Enable feature` checkbox with a click/toggle action and `checked` state, list box `Items` with selectable list items `First item`/`Second item`/`Third item`, `Secret password` password text entry, `Apply`/`Open dialog`/`Reset` buttons, `Choice` combo box, credential/footer labels, progress bar, and clickable `Fixture OCR 8642` label; modal dialog `Fixture Dialog` exposes `Confirm fixture action?` and `Dialog OK`, and async Apply transitions `Applying...` → `Applied: <Name>` after 450ms.
- `scripts/build-helper-linux.sh` compiles `helper/linux/cua-wl/cua_wl.c` plus all generated `protocols/*-protocol.c` files with gcc and pkg-config `wayland-client` (`-lm`), and skips cleanly when those tools/headers are absent.
- `node test/installer.test.mjs` passes all installer unit tests, including `ensurePluginsEntry` JSONC-preserving edits and idempotency.
- `bash scripts/install.sh` was exercised against temporary OpenCode configs with both the Node/jsonc-parser path and the embedded Python JSONC fallback; comments are preserved and re-running is idempotent.
- The checked-in Linux helper (`helper/linux/desktop-helper` + `helper/linux/cua/`) implements the full RPC surface, AT-SPI tree/actions, X11 backend, `/dev/uinput` input with cursor-position verification, `cua-wl` toplevel/action/capture/cursor support, and Tesseract CLI OCR.
- Linux benchmark (`python3 test/benchmark.py`, live Wayland/COSMIC session): 30/30 no-change observations returned 0 false changes and 0 images (mean 50.4ms); 60/60 actions and 60/60 verification checks passed; coordinate clicks landed via uinput with p50 64.2ms; async waits all satisfied.
- Live OpenCode V2 integration verified through Code Mode `tools.desktop.*`: `control status`, `launch`, `observe` (annotated screenshot attachment with redacted password region), `windows`, and the reloaded `computer-use` skill. An X11/XWayland fixture instance was also observed, captured, toggled, value-set and coordinate-clicked successfully; dialog auto-follow (`Open dialog` → `Fixture Dialog` → `Dialog OK`), native Wayland `move`/`resize`/`set_bounds` (e.g. 820x727 → 700x560 leaving app-minimum height 639, then `set_bounds` to 760x600/639 at 1200,200), OCR via installed Tesseract 5.5.5 (`pol+eng`, 14 lines for the fixture, 518ms, `vision`/`ocr` modes), blocked passwords/secrets, HALT persistence across daemon restarts, `/stop` bypass, Origin/Host/token HTTP checks, CLI `call --image-out`/`--params-file`/`estop`/`resume`/`policy`, OCR TSV parsing, and a canvas-only GTK window (`Canvas Only Text 9876`, no accessible text) found and clicked through Tesseract OCR with `via="OCR-click"` (click landed at widget-local 273,108) were verified.
- `python3 test/linux_helper_test.py` — 14 unit tests for redaction/Luhn, policy normalization/evaluation/live reload, policy example parity, parameter alias parsing, image conversion/diff/annotation/JPEG payload, and pointer smoothing trajectory.

## Limitations and notes

### Linux

- **Wayland constraints.** Pointer/keyboard injection uses `/dev/uinput` (or XTest on native X11 when uinput is unavailable). Without writable `/dev/uinput` on Wayland only `wtype`/clipboard text fallbacks remain and pointer actions return `INPUT_FAILED`. Native Wayland windows support `focus`/`minimize`/`maximize`/`restore`/`close` through COSMIC's toplevel protocol, and `move`/`resize`/`set_bounds` are performed by pointer-driven titlebar/corner drags (uinput + compositor cursor feedback) — verified exact on GTK3 and GTK4 native windows (resize uses COSMIC's 2px outer border). Apps can clamp to their own minimum size, the target must be reachable on screen, and windows without a draggable decoration return `WINDOW_MOVE_FAILED`; X11/XWayland windows use direct X11 geometry calls. Other compositors may reject foreground activation or capture; verify with a fresh observation and prefer semantic AT-SPI actions.
- **Wayland window enumeration/capture.** The optional `cua-wl` sidecar relies on COSMIC/ext toplevel and image-copy-capture protocols (ext-foreign-toplevel-list-v1, cosmic-toplevel-info/management, ext-image-copy-capture + wl_shm). Other compositors may not expose these protocols, in which case window listing/actions/capture are limited to what the session provides. Build it with `libwayland-dev`, `gcc`, and `pkg-config`; without it the helper still works for X11/AT-SPI.
- **No Linux HUD, global hotkey, or physical-input hooks.** `desktop.control({action:"status"})` reports `overlay=false`, `overlayExcludedFromCapture=false`, `hooks=false`, and `hotkey="(not registered)"`; the takeover guard fails open. Use `desktop.control({action:"stop"})` or `helper/linux/desktop-helper estop` for emergency stop, and `desktop.control({action:"resume"})` / `helper/linux/desktop-helper resume` to re-arm. The halt persists across daemon restarts via the state-dir `HALT` file.
- **AT-SPI coverage varies by toolkit.** GTK apps usually expose rich trees/actions; Qt, Electron, Chromium, and Firefox may need accessibility bridges enabled or expose fewer controls. When AX is sparse, use screenshots, coordinates, `click_text`, and OCR if available.
- **OCR requires Tesseract.** OCR is implemented through the optional `tesseract` CLI with TSV word boxes; without `tesseract` installed, `vision`/`ocr` modes return no OCR text and `auto` uses the accessibility tree plus screenshot. Language is auto-selected from locale (`pol+eng` on a Polish system when both are installed, otherwise the first installed language/`eng`); set `OPENCODE_CUA_OCR_LANG` to override. OCR quality depends on installed language data.
- **Clipboard/text helpers.** Wayland clipboard paste uses `wl-clipboard` (`wl-copy`/`wl-paste`) when available and the clipboard contains text only (non-text formats such as images are never clobbered); otherwise the helper falls back to typing. `wtype` is an optional text fallback on Wayland when `/dev/uinput` is unavailable. Clipboard history/cloud sync outside the helper may still record pasted non-secret text; disable `useClipboardForLongText` if that matters.
- **Installation is source-checkout based for now.** The npm package is not published for Linux yet; use `bash scripts/install.sh` or manual local plugin registration. `node scripts/install.mjs`/`configure.mjs` need the repo's `jsonc-parser` dependency installed; `scripts/install.sh` falls back to an embedded Python JSONC editor without it.
- **Linux default policy app identities.** The helper's Linux defaults use Linux process/app identities (e.g. `firefox`, `cosmic-edit`, `cua-fixture`); review your `policy.json` and add the apps you use.

### Windows

- OCR uses the installed Windows recognizer (Polish `pl-PL` on the development machine, which handled English body text well at normal sizes: 30px canvas/OCR bitmap exact, but can misread tiny 9–12px chrome text or substitute diacritics). Prefer UIA; use `vision`/`both` for canvas, images, and OCR-only content.
- Screen capture of a foreground window includes whatever is visibly on top of it (e.g. a transient notification toast), because it is a real screen capture. UIA and crop heuristics ignore unrelated chrome; OCR may include visible overlays.
- UWP windows share `ApplicationFrameHost.exe`; the helper maps child `Windows.UI.Core.CoreWindow` processes to real app exes. Elevated/UAC windows cannot be controlled from a non-elevated helper (`SetForegroundWindow`/UIPI limits), and `consent.exe`/credential UI are policy-denied.
- Clipboard paste is skipped when a clipboard format cannot be snapshotted safely (GDI handle formats, >48MB, or busy clipboard); the helper then falls back to 20ms-per-character Unicode typing (reliable, slower). Clipboard history/cloud sync outside the helper may still record pasted non-secret text; disable `useClipboardForLongText` if that matters.
- Physical takeover can only be exercised with real human input; the hooks, injection filtering, and 650ms guard were verified installed/active and the guard correctly returned `USER_ACTIVE` when real input occurred during testing.
- A modal `InvokePattern` whose provider blocks is assumed dispatched after 800ms; verification observation confirms the result. A hostile/hung UIA provider costs up to the 5s traversal timeout once, then a replacement worker is used and OCR fallback can still return a screenshot.
- The Windows helper is published for Windows x64 and needs the .NET 8 Desktop Runtime. The npm package is framework-dependent (~26 MB unpacked, ~6.5 MB packed) rather than bundling the ~160 MB self-contained runtime.
- Plugin and configuration changes apply live, and `/reload` forces a full reload. A package plugin declared as `@latest` follows new releases automatically; exact versions stay pinned.

## Repository layout

```
package.json                 npm package metadata (@mikifrfr/opencode-computer-use-linux, os: linux), plugin export, installer bin, scripts
bun.lock                     Lockfile for the installer's single runtime dependency (jsonc-parser)
src/index.ts                 OpenCode server plugin: desktop.* tools, cross-platform helper RPC client, permission bridge, skill registration
helper/                      Windows C# .NET 8 helper (UIA, vision, OCR, input, overlay, policy, server); built to bin/ for packaging
helper/linux/desktop-helper  Linux Python launcher/daemon (tracked, executable); full HTTP JSON-RPC + CLI surface
helper/linux/cua/            Linux helper Python implementation (AT-SPI, X11, uinput/clipboard backends, policy, vision, OCR, server, CLI)
helper/linux/cua-wl/         Optional Wayland sidecar C source (cua_wl.c + generated protocols/*) and build output cua-wl
skill/SKILL.md               Agent playbook, registered by the plugin as the computer-use skill
scripts/install.mjs          Shared installer helpers (JSONC permission/plugins editing, version/helper checks, Windows & Linux flows)
scripts/install.sh           Linux source-checkout one-command installer (build, policy, plugins + permission rule, runtime check)
scripts/build-helper-linux.sh  Builds helper/linux/cua-wl/cua-wl (skips cleanly if wayland-client/gcc/pkg-config missing)
scripts/configure.mjs        Permission-rule helper used by the Windows source-checkout installer
scripts/install.ps1          Windows source-checkout installer: build helper, policy, plugin entrypoint, approval rule
plugin/computer-use.ts       Loader entrypoint template (~/.config/opencode/plugins/computer-use.ts)
test/CuaFixtureApp/          Deterministic WPF test fixture (Windows)
test/linux_fixture/          Deterministic GTK3 test fixture (Linux): cua_fixture.py + executable cua-fixture launcher
test/benchmark.py            Platform-aware latency / token-efficiency / reliability benchmark
test/cua_client.py           Direct helper RPC client for tests and rehearsals (XDG/LOCALAPPDATA-aware state dir)
test/web_fixture.html        Browser fixture (AX, canvas OCR, secret redaction, scroll)
test/benchmark_results.json  Linux benchmark results (live COSMIC/Wayland run); Windows reference table in README
test/installer.test.mjs      Installer unit tests
test/linux_helper_test.py    Unit tests for Linux helper redaction, policy, vision diff/render, OCR TSV parsing
examples/three-apps.js       Windows-only multi-app automation example (Notepad, Calculator, Paint)
examples/fixture-test.js     Cross-platform feature test against "CUA Fixture App"
examples/minesweeper.html    Accessible local Minesweeper page for UI automation testing
policy.example.json          Generated Linux default policy (matches the helper's built-in defaults)
.github/workflows/build.yml  CI: Windows helper+fixture+installer tests; Linux sidecar build, installer tests, py_compile, CLI smoke test
LICENSE                      Apache License 2.0
```

## Development

### Linux

```bash
# Install dependencies for installer tests and packaging (jsonc-parser)
npm install        # or: bun install

# Build the optional Wayland sidecar (skips cleanly if headers/tools are missing)
bash scripts/build-helper-linux.sh     # or: npm run build:helper:linux

# Compile-check Python test tooling/fixture and the Linux helper
python3 -m py_compile test/benchmark.py test/cua_client.py test/linux_fixture/cua_fixture.py
find helper/linux/cua -name '*.py' -exec python3 -m py_compile {} +

# Installer unit tests (needs node_modules/jsonc-parser)
node test/installer.test.mjs

# Benchmark (requires a desktop session/accessibility bus and the helper; the script ensures the helper)
python3 test/benchmark.py

# Helper CLI
helper/linux/desktop-helper version
helper/linux/desktop-helper ensure
helper/linux/desktop-helper status
helper/linux/desktop-helper estop
helper/linux/desktop-helper resume
helper/linux/desktop-helper policy
helper/linux/desktop-helper install-policy

# Launch the Linux GTK fixture for examples/fixture-test.js
./test/linux_fixture/cua-fixture
```

The Linux CI job (`.github/workflows/build.yml`) installs PyGObject/GTK/AT-SPI/Pango/Cairo packages, Xvfb, D-Bus/AT-SPI, gcc/pkg-config/libwayland-dev/wl-clipboard, builds `cua-wl`, installs npm dependencies, runs `node test/installer.test.mjs`, `py_compile`s the Python tests/fixture/helper, and smoke-tests `helper/linux/desktop-helper version/install-policy/ensure/status/estop/resume` under `xvfb-run` + `dbus-run-session`.

### Windows

```powershell
# Install dependencies for installer tests and packaging
bun install

# Rebuild and publish the native helper to bin\
powershell -File .\helper\build.ps1

# Rebuild the WPF fixture
dotnet build .\test\CuaFixtureApp\CuaFixtureApp.csproj -c Release

# Installer unit tests (also runs under Node: node test\installer.test.mjs)
bun test\installer.test.mjs

# Inspect the npm package contents (includes the built helper from bin\)
bun pm pack --dry-run

# Benchmark (requires the helper; the script ensures it)
python .\test\benchmark.py

# Helper CLI
.\bin\DesktopHelper.exe ensure
.\bin\DesktopHelper.exe status
.\bin\DesktopHelper.exe estop
.\bin\DesktopHelper.exe resume
.\bin\DesktopHelper.exe policy
```

`bin/` is gitignored and rebuilt before packing. The npm package's `files` whitelist packs `src/`, the built `bin/` helper, `helper/linux/`, `skill/`, `scripts/install.mjs`, `scripts/install.sh`, `scripts/build-helper-linux.sh`, `policy.example.json`, `README.md`, and `LICENSE`; helper, fixture, and example sources stay in the repository only.

To publish a release to npm (requires npm authentication, e.g. `bunx npm login` once; package metadata targets Linux):

```powershell
powershell -File .\helper\build.ps1
bun publish
```

`publishConfig.access` is set to `public` for the scoped package. Runtime state lives in `%LOCALAPPDATA%\opencode-computer-use\` on Windows and `${XDG_DATA_HOME:-~/.local/share}/opencode-computer-use/` on Linux (`token`, `audit.jsonl`, `helper.log`, and the `HALT` flag) and is never committed. Do not commit your local `policy.json`, OpenCode configuration, tokens, or runtime state.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
