---
name: computer-use
description: Operate Linux (AT-SPI, X11/XWayland, Wayland/COSMIC) and native Windows desktop applications and browser UI through the integrated desktop.* OpenCode tools (accessibility trees, annotated screenshots, optional Tesseract/Windows OCR, semantic actions, window management, wait/verification). Use when a task requires clicking, typing, reading, or verifying something in a real desktop app or browser window rather than files/shell alone.
---

# Computer Use (OpenCode desktop tools)

You have native desktop control through the `desktop` tool namespace. In Code Mode call `tools.desktop.windows`, `tools.desktop.launch`, `tools.desktop.observe`, `tools.desktop.act`, `tools.desktop.window`, `tools.desktop.wait`, and `tools.desktop.control`. Screenshots are returned as real image attachments next to the text result.

## Core loop

1. **Orient**: `desktop.windows()` to see running apps/monitors, or `desktop.launch({app})` to start one. Policy decides if an app is allowed, needs an OpenCode permission prompt (`ask`), or is blocked (`deny`). Linux `launch` accepts command names/aliases (`firefox`, `cosmic-edit`, ...) or absolute paths; Windows accepts aliases (notepad, paint, calculator, settings, firefox, edge, chrome, explorer) or executable names/absolute `.exe` paths.
2. **Observe**: `desktop.observe({target})` with an app identity/name (`"firefox"`, `"cosmic-edit"` on Linux; `"notepad.exe"`, `"firefox.exe"` on Windows), a window title substring, or `"active"`. You get compact semantic controls with stable `#N` IDs, values, states, rectangles, available actions/patterns, and an annotated screenshot whose labels match those IDs.
3. **Act semantically**: `desktop.act({action, element, ...})` using `#N`. Accessibility actions are tried first and real input is the fallback; `via` in the response reports what actually ran:
   - `set_value` (Windows ValuePattern / Linux AT-SPI EditableText, or keyboard fallback when unavailable)
   - `invoke` (InvokePattern on Windows; AT-SPI action on Linux; buttons, links)
   - `toggle` (TogglePattern; checkboxes/toggles)
   - `select` (SelectionItemPattern / AT-SPI Selection; list items, tabs, radios)
   - `expand` / `collapse` (ExpandCollapsePattern; combo boxes, tree nodes)
   - `focus`, `scroll`, `scroll_into_view`
   - `click` chooses invoke/toggle/select/expand-if-collapsed automatically when appropriate, otherwise real mouse input.
   Use `type` (with optional `element`, `clear:true`), `key` (`"ctrl+s"`, `"enter"`, `"tab tab enter"`), `drag`, `hover`, `scroll` (`direction`, `amount`), and `click_text` (`text`) for text controls, keyboard shortcuts, mouse-only UI, and OCR/canvas text.
4. **Read the automatic delta**: `act` already returns the updated semantic delta, OCR delta, and a cropped diff image when pixels changed. Do not call `observe` again unless you need a `full` tree, a different `mode`, a different target, or the action used `observe:false`.
5. **Wait for async work** instead of sleeping/polling: `desktop.wait({for:"text", target, text})`, `for:"window"`, `for:"focus"`, `for:"change"` (with optional `region`), or `for:"time"` (`timeoutMs`). A timeout returns `satisfied:false`; check the verification observation and adapt.
6. **Finish with visual/text verification** from the final delta or `observe`. Report what was actually verified.

## Choosing the perception mode

- Default **`auto`**: accessibility tree (UI Automation on Windows, AT-SPI on Linux) + annotated screenshot. If AX has fewer than 3 meaningful controls (canvas/web/custom UI) or errors, it automatically adds OCR text when OCR is available.
- **`ax`**: fastest; add `includeScreenshot:false` for pure structural checks. Use when you only need to inspect text/state after warm-up.
- **`vision`**: screenshot + OCR only, no AX. Use for games, canvas apps, PDFs, charts, or when AX lies; OCR lines include screen rectangles and language/timing. On Linux, OCR requires the optional `tesseract` CLI; when it is not installed, OCR modes return no OCR text — fall back to `auto`/`ax` + screenshots or click coordinates.
- **`both`**: AX + OCR + annotated screenshot when you need everything.
- **`ocr`**: OCR + screenshot, no AX.
- **`region: [x,y,w,h]`** (virtual-desktop pixels) restricts the semantic output and image to a small area — useful for one dialog/form and cheaper visually. Rectangle coordinates are absolute desktop coordinates, even when the image is scaled/cropped.
- **`full:true`** requests the complete element tree again. Normal observations are incremental: only added/changed/removed elements (`+`, `~`, `-`), focus changes, and OCR changes are shown; unchanged observations return a compact "no changes" line with no image.
- **Diff images** show the largest connected changed region plus a note like "showing largest of 3 changed regions"; the text delta still lists every semantic change. `changed X/Y cells (Z%)` tells you how much visually changed. Pass `forceFullImage:true` if you need the whole window.

## What the output means

Example element lines:

```
#11 edit "Search query" value="firefox automation" @28,189 362x40 [invoke,set_value,scroll_into_view,focus,click] {focused}
#14 checkbox "Enable feature" @4188,388 594x15 [toggle,focus,click] {checked,focused}
#32 button "Open dialog" @4308,663 130x34 [invoke,focus,click]
#29 text "api_key= [REDACTED]" @4188,633 594x16 [click]
```

- `@x,y WxH` is in virtual-desktop pixels (multi-monitor; negative values possible). On Linux, X11/window-manager bounds are global desktop coordinates while AT-SPI window-relative extents are converted to global/helper coordinates for you; keep passing the rectangles the helper reports.
- `[actions]` are available capabilities. `{states}` include `focused`, `checked`/`unchecked`, `selected`, `expanded`/`collapsed`, `disabled`, `password`, `readonly`.
- `value="..."` is text content (redacted when sensitive); `click_text`/`invoke` names are the quoted name.
- `act:` response header reports `via` (e.g. Windows `ValuePattern`, `InvokePattern`, `SendInput:mouse`, `clipboard-paste`, `OCR-click`; Linux AT-SPI action/EditableText/Selection names, `SendInput:*`-labelled uinput/XTest mouse/keyboard fallbacks, `OCR-click`). Exact `via` matters: semantic actions are milliseconds; per-character typing or fallback clicks are much slower; clipboard paste (long text) takes longer and may be unavailable when the clipboard cannot be restored.

## Platform notes

### Linux (AT-SPI, X11/XWayland, Wayland/COSMIC)

- **Accessibility tree**: apps expose controls over AT-SPI with roles mapped to the same compact vocabulary (`edit`, `button`, `checkbox`, `listitem`, `dialog`, `window`, `combobox`, `menuitem`, `label`/`text`, `password`, ...). GTK apps usually have rich trees and actions; Qt/Electron/Chromium/Firefox may need their accessibility bridge enabled or expose sparser trees. Use `ax`/`auto`; for sparse trees use `vision`/`both` (with Tesseract installed) or screenshots and coordinates.
- **Targets**: pass a Linux app identity/process name (`firefox`, `cosmic-edit`, `cua-fixture`), a window title substring (e.g. `"CUA Fixture App"`), or `"active"`. Window IDs from `desktop.windows` are X11/Wayland/AT-SPI identifiers; element IDs remember their window.
- **X11/XWayland**: window enumeration, bounds, focus/activation, screenshots and real mouse/keyboard input work through the X11 backend. Prefer element IDs; coordinate clicks are validated against the target window and should stay inside its bounds.
- **Wayland (COSMIC)**: the optional `cua-wl` sidecar uses COSMIC toplevel protocols for window enumeration/actions, image-copy capture, and cursor-position tracking on supporting compositors. Input uses virtual keyboard/pointer devices created through `/dev/uinput` (usually writable via udev ACLs); pointer moves glide smoothly along an eased, slightly curved path (`pointerMoveMs` policy, default 200ms, `0` disables) and are verified against the compositor cursor position so clicks land accurately across monitors. If `/dev/uinput` is unavailable on Wayland, only AT-SPI semantic actions and `wtype`/clipboard text fallbacks work and pointer actions return `INPUT_FAILED`. Native Wayland `move`/`resize`/`set_bounds` work by pointer-driven titlebar/corner drags with cursor-verified geometry (apps may clamp to minimum size; windows without a draggable decoration or off-screen targets return `WINDOW_MOVE_FAILED`); X11/XWayland windows use direct geometry calls. Some compositors reject foreground/raise or lack the capture protocols — verify with a fresh observation and prefer semantic AT-SPI actions when they work.
- **OCR**: optional `tesseract` CLI with TSV word boxes (language auto-selected from locale, override with `OPENCODE_CUA_OCR_LANG`). If absent, `vision`/`ocr` and OCR fallback yield no OCR text; semantic AT-SPI text and screenshots still work. Don't rely on OCR for tiny chrome text; use a `region` or higher `maxWidth`.
- **Clipboard/text**: long-text paste on Wayland uses `wl-clipboard` (`wl-copy`/`wl-paste`) when available and the clipboard holds text only; otherwise the helper falls back to typing (slower). `wtype` is an optional Wayland text fallback when `/dev/uinput` is unavailable.
- **Emergency stop**: no guaranteed global hotkey on Wayland. Use `desktop.control({action:"stop"})` or run `helper/linux/desktop-helper estop` in a shell, then `desktop.control({action:"resume"})` (or `helper/linux/desktop-helper resume`) after resolving the cause. The halt persists across helper restarts via the state-dir `HALT` flag.
- **Policy app names**: the Linux helper's policy uses Linux process/app identities such as `firefox`, `cosmic-edit`, `cua-fixture` (local test fixture); terminals/shells, OpenCode itself, and password managers are denied. Never bypass a deny.

### Windows (UI Automation)

- **Patterns**: UI Automation patterns (`InvokePattern`, `ValuePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ScrollPattern`) execute without stealing focus; real `SendInput` mouse/keyboard is the fallback.
- **Notepad**: the Windows 11 WinUI editor exposes `set_value` (ValuePattern) for instant text replacement; `type` also works. To test without touching existing files use `key:"ctrl+n"` to create a new tab, and close it with `ctrl+w` then `act click_text text:"Nie zapisuj"` (or the localized "Don't save" button) to discard.
- **Firefox/Chrome**: UIA exposes web content in Firefox here (buttons, edits, text values). Use `set_value` on search/edit fields, `invoke` on buttons, `scroll` with no element at window center to wheel-scroll the page, and `wait for:"text"` for DOM updates. A canvas-only label needs `mode:"vision"`/`ocr` or `click_text`. Launches ignore tiny transient splash windows; a new window's title may initially be generic while loading.
- **UWP apps** (Calculator, Settings, Paint packaged): windows are hosted by `ApplicationFrameHost.exe`; policy, approvals, and launch matching use the real app exe (`CalculatorApp.exe` etc.). UIA button names are localized (e.g. Polish "Siedem", "Równa się") — use `desktop.windows`/screenshots/OCR or known IDs rather than assuming English labels.
- **Windows OCR**: uses installed `Windows.Media.Ocr` language resources; no external tesseract needed.
- **HUD/overlay & takeover**: a click-through HUD/amber target border may appear and is excluded from captures; physical input within 650ms returns `USER_ACTIVE`. On Windows the global emergency hotkey is **Ctrl+Alt+Shift+F12** (works even during a hung call).

## Safety, permissions, sensitive data

- **App-scoped policy** lives at `${XDG_CONFIG_HOME:-~/.config}/opencode/computer-use/policy.json` (same `~/.config/...` path on Windows unless overridden by `OPENCODE_CUA_POLICY`), live-reloaded. `allow` apps work directly; `ask` apps trigger an OpenCode permission prompt (`desktop_use`); `deny` apps return `APP_DENIED` (never try to bypass a deny). Default ask applies to unknown apps. Terminals/shells, OpenCode itself, and password managers are denied.
- If `APPROVAL_REQUIRED` appears as a tool error, the plugin normally prompts automatically; the user's choice (once/always/reject) governs. Do not edit the policy file to bypass a denial without the user's explicit request.
- **Password fields are blocked** for typing/set-value (`PASSWORD_FIELD_BLOCKED`). Values are shown only as `••••••` and blacked out in screenshots.
- **Secret-looking text is blocked** (`SECRET_BLOCKED`) when typed: API keys (`sk-*`, `ghp_*`, `AKIA*`, etc.), JWTs, private keys, bearer tokens, credential assignments (`password=...`, `token=...`), and Luhn-valid card numbers. This is deliberate; ask the user to enter credentials themselves. Never ask the user to disable protections just to paste a secret into chat.
- **Secrets already on screen** are redacted in AX/OCR output (including OCR em-dash confusion `token—value`) and their bounding boxes are blacked out in returned images. OCR misreads can occasionally miss a pattern; still avoid inspecting credential stores or password managers (those apps are denied anyway).
- **Clipboard**: long text (>80 chars) uses clipboard paste only if the clipboard can be snapshotted and restored losslessly (on Windows HGLOBAL formats including copied files; on Linux/Wayland via `wl-clipboard` when available). If not restorable, it falls back to paced Unicode typing. The user's clipboard is preserved; sensitive values are blocked before reaching the clipboard. Disable with `protect.useClipboardForLongText=false` if clipboard history is a concern.
- **User is in control**: on Windows, input calls return `USER_ACTIVE` if physical mouse/keyboard activity occurred within 650ms; wait and retry, never try to bypass or rush the user. On any platform, if the user touches the machine, stop and let them work.
- **Emergency stop**: on Windows press **Ctrl+Alt+Shift+F12** at any time. On any platform call `desktop.control({action:"stop"})`; on Linux you can also run `helper/linux/desktop-helper estop`. All other tools then return `HALTED`, even across helper restarts. After resolving the cause, re-arm with `desktop.control({action:"resume"})` (Linux CLI: `helper/linux/desktop-helper resume`). `desktop.control({action:"release"})` hides the indicator without halting. `desktop.control({action:"status"})` shows armed/halted state, hotkey/indicator status, hooks, policy summary and latency metrics.
- **Visible indicator**: on Windows a click-through always-on-top HUD appears on the target monitor with the app/action and hotkey reminder, and an amber border highlights the target window during input; both linger ~1.8s and are excluded from screenshots. Linux has no HUD/overlay, global hotkey, or physical-input hooks (`control status` reports `overlay=false`, `hooks=false`, `hotkey="(not registered)"`; `release` is a no-op).

## Debugging playbook

| Error / symptom | What to do |
| --- | --- |
| `APP_DENIED` | App is policy-denied. Pick another app or ask the user to edit `policy.json`; never try to circumvent via terminals (also denied). |
| `APPROVAL_REQUIRED` repeated / user rejected | Approval was denied or timed out. Tell the user what app/action needs permission. |
| `HALTED` | Emergency stop is active (hotkey, tool stop, or persisted from before restart). Fix the cause, then `desktop.control({action:"resume"})`. |
| `USER_ACTIVE` | Physical input detected recently. Wait a moment, re-observe, retry. |
| `WINDOW_NOT_FOUND` / `NO_FOREGROUND_WINDOW` | `desktop.windows()`; launch the app or pass a clearer target/windowId. Denied/ask apps have hidden titles in the listing. |
| `ELEMENT_NOT_FOUND` | Page/window changed; call `observe` again and use fresh IDs. |
| `ELEMENT_OFFSCREEN` / `ELEMENT_GONE` | Re-observe; use `scroll_into_view`, `scroll`, or `wait` before acting. |
| `UIA_TIMEOUT` / `UIA_ERROR` or AX sparse | Retry observation; use `mode:"vision"` or `"both"` for canvas/custom UI; use `click_text` for OCR-only labels. On Linux check that AT-SPI is running and OCR (`tesseract`) is installed if using OCR modes. |
| `COORD_OUTSIDE_WINDOW` | Coordinates are virtual-desktop pixels and must lie inside the resolved window bounds. Re-observe or use an element ID. |
| `WINDOW_MINIMIZED` / no screenshot | `desktop.window({action:"restore"})` (or `focus`) then observe. Minimized UIA output is intentionally reduced. |
| Wayland input/window action has no effect or `INPUT_FAILED` | Check `/dev/uinput` is writable (virtual keyboard/pointer injection); if unavailable, use AT-SPI semantic actions, text via `wtype`/clipboard, or an XWayland window. For `WINDOW_MOVE_FAILED` on native Wayland geometry, ensure the window has a draggable titlebar/decoration and the target bounds are on-screen (apps may enforce minimum sizes); verify with a fresh observation or use an X11 window. |
| Action changed nothing | Check the delta/header (`elements unchanged`, `image unchanged`); maybe the UI is async (`wait`), the element needs `click` instead of `invoke`, or the app needs focus. Try `double_click`/`key` alternatives and verify. |
| OCR looks garbled | Tiny chrome text is unreliable; rely on AX values for structure. Increase `maxWidth`/use a `region` around large text, or use `vision` on a zoomed region. |

## Efficiency

- Reuse element IDs from the latest observation; avoid `full:true` and repeated `observe` calls after `act` unless needed.
- For a specific dialog/canvas region, pass `region` to cut image bytes and text size; keep default `maxWidth` 1280 (lower to ~800 for small forms) and `maxElements` near the controls you need.
- Prefer `set_value`, `invoke`, `toggle`, `select`, `expand` (accessibility pattern/action calls, milliseconds) over mouse clicks; prefer `click_text` over coordinate clicks. Use `includeScreenshot:false` in `observe` when only text/structure is needed.
- Do not poll in loops; use `desktop.wait` (`for:"text"|"window"|"change"|"focus"|"time"`) with a sensible `timeoutMs` and `pollMs` (~100ms). Let `act`'s automatic delta be your verification.
- Close test windows/dialogs you opened and discard unsaved test tabs when done, unless the user asked to keep them. Never close user documents or choose Save on their behalf; choose "Don't save" only for content you created during tests.
