import { Plugin, Skill } from "@opencode/plugin"
import { spawnSync } from "node:child_process"
import { existsSync, readFileSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"

const PRODUCT = "opencode-computer-use"
const PLUGIN_DIR = join(import.meta.dir, "..")
const SKILL_ID = "computer-use"
const SKILL_FILE = join(PLUGIN_DIR, "skill", "SKILL.md")
const IS_WINDOWS = process.platform === "win32"
const INSTALL_HINT = IS_WINDOWS
  ? "Install the .NET 8 Desktop Runtime (`winget install Microsoft.DotNet.DesktopRuntime.8`), or re-run `npx @mikifrfr/opencode-computer-use-linux`."
  : "Install Python 3 with PyGObject / AT-SPI (`python3-gi`, `gir1.2-atspi-2.0`, `gir1.2-gtk-3.0`, `gir1.2-gdkpixbuf-2.0`, `python3-cairo`, `gir1.2-pango-1.0`) and re-run `bash scripts/install.sh` from the source checkout. Wayland window/capture support also needs `libwayland-dev`, `gcc`, and `pkg-config`."

type Json = Record<string, any>

function readSkill(file: string) {
  const raw = readFileSync(file, "utf8")
  const match = raw.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?/)
  const meta = match?.[1] ?? ""
  const content = (match ? raw.slice(match[0].length) : raw).trim()
  const field = (key: string) => meta.match(new RegExp(`^${key}:\\s*(.+)$`, "m"))?.[1]?.trim()
  return { name: field("name") ?? SKILL_ID, description: field("description"), content: content + "\n" }
}

interface HelperConfig {
  port: number
  stateDir: string
  policyPath: string
  helperExe: string
  env: Record<string, string | undefined>
}

function defaultStateDir(): string {
  const override = process.env.OPENCODE_CUA_STATE_DIR
  if (override) return override
  if (IS_WINDOWS) return join(process.env.LOCALAPPDATA ?? join(homedir(), "AppData", "Local"), "opencode-computer-use")
  return join(process.env.XDG_DATA_HOME || join(homedir(), ".local", "share"), "opencode-computer-use")
}

function defaultPolicyPath(): string {
  const override = process.env.OPENCODE_CUA_POLICY
  if (override) return override
  if (IS_WINDOWS) return join(homedir(), ".config", "opencode", "computer-use", "policy.json")
  return join(process.env.XDG_CONFIG_HOME || join(homedir(), ".config"), "opencode", "computer-use", "policy.json")
}

function defaultHelperExe(): string {
  if (IS_WINDOWS) {
    const bundled = join(PLUGIN_DIR, "bin", "DesktopHelper.exe")
    return existsSync(bundled) ? bundled : join(PLUGIN_DIR, "helper", "bin", "Release", "net8.0-windows10.0.19041.0", "DesktopHelper.exe")
  }
  const packaged = join(PLUGIN_DIR, "bin", "DesktopHelper")
  return existsSync(packaged) ? packaged : join(PLUGIN_DIR, "helper", "linux", "desktop-helper")
}

function resolveConfig(options: Json): HelperConfig {
  const port = Number(options.port ?? process.env.OPENCODE_CUA_PORT ?? 47839)
  const stateDir = String(options.stateDir ?? defaultStateDir())
  const policyPath = String(options.policyPath ?? defaultPolicyPath())
  const candidate = options.helperPath ?? process.env.OPENCODE_CUA_HELPER
  const helperExe = String(
    candidate ?? (IS_WINDOWS ? join(PLUGIN_DIR, "bin", "DesktopHelper.exe") : defaultHelperExe()),
  )
  // On Windows keep the historical fallback to a release build output if the
  // bundled/explicit candidate is missing; on Linux the explicit path is
  // honored as-is and the default prefers a packaged bin/DesktopHelper.
  const resolvedHelper =
    IS_WINDOWS && !existsSync(helperExe)
      ? join(PLUGIN_DIR, "helper", "bin", "Release", "net8.0-windows10.0.19041.0", "DesktopHelper.exe")
      : helperExe
  return {
    port,
    stateDir,
    policyPath,
    helperExe: resolvedHelper,
    env: { ...process.env, OPENCODE_CUA_PORT: String(port), OPENCODE_CUA_STATE_DIR: stateDir, OPENCODE_CUA_POLICY: policyPath },
  }
}

class HelperClient {
  private ensured = false
  private ensurePromise: Promise<void> | null = null
  constructor(private readonly cfg: HelperConfig) {}

  ensure(): Promise<void> {
    if (this.ensured) return Promise.resolve()
    if (this.ensurePromise) return this.ensurePromise
    this.ensurePromise = (async () => {
      if (!existsSync(this.cfg.helperExe)) {
        const hint = IS_WINDOWS
          ? "Reinstall the plugin with `npx @mikifrfr/opencode-computer-use-linux`, or build it from a source checkout with helper/build.ps1."
          : "From a source checkout run `bash scripts/install.sh` (or `bash scripts/build-helper-linux.sh`) and verify `helper/linux/desktop-helper` exists and is executable."
        throw new Error(`Desktop helper executable not found at ${this.cfg.helperExe}. ${hint}`)
      }
      const result = spawnSync(this.cfg.helperExe, ["ensure", "--port", String(this.cfg.port)], {
        env: this.cfg.env as NodeJS.ProcessEnv,
        encoding: "utf8",
        timeout: 15000,
        windowsHide: true,
      })
      if (result.status !== 0) {
        const detail = [result.stderr, result.stdout, result.error?.message].filter(Boolean).join(" ").trim().slice(0, 400) || "unknown error"
        const unsignedStatus = result.status === null ? null : result.status >>> 0
        const missingRuntime = IS_WINDOWS
          ? unsignedStatus === 0x80008096 || /(?:\.net|dotnet|windowsdesktop|desktop runtime|framework)/i.test(detail)
          : /(?:modulenotfounderror|no module named|importerror|cannot import|pygobject|atspi|gi\.repository|libwayland|error while loading shared libraries|cannot execute|permission denied)/i.test(detail)
        throw new Error(`Desktop helper failed to start (exit ${result.status}): ${detail}.${missingRuntime ? " " + INSTALL_HINT : ""}`)
      }
      this.ensured = true
    })().finally(() => { this.ensurePromise = null })
    return this.ensurePromise
  }

  private token(): string {
    return readFileSync(join(this.cfg.stateDir, "token"), "utf8").trim()
  }

  async rpc(method: string, params: Json, session: string, approvedApps: string[], signal?: AbortSignal): Promise<Json> {
    await this.ensure()
    const body: Json = { method, params: params ?? {}, session }
    if (approvedApps.length > 0) body.approvedApps = approvedApps
    let res: Response
    try {
      res = await fetch(`http://127.0.0.1:${this.cfg.port}/rpc`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CUA-Token": this.token() },
        body: JSON.stringify(body),
        signal,
      })
    } catch (error: any) {
      if (error?.name === "AbortError") throw error
      // A stale helper or a token rotation: try once to re-ensure and read a fresh token.
      this.ensured = false
      await this.ensure()
      res = await fetch(`http://127.0.0.1:${this.cfg.port}/rpc`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CUA-Token": this.token() },
        body: JSON.stringify(body),
        signal,
      })
    }
    const text = await res.text()
    let json: Json
    try { json = JSON.parse(text) } catch { throw new Error(`Desktop helper returned invalid JSON (HTTP ${res.status}): ${text.slice(0, 300)}`) }
    if (!json.ok && res.status !== 200) throw new Error(json?.error?.message ?? `Desktop helper HTTP ${res.status}`)
    return json
  }
}

function cleanParams(input: Json): Json {
  const out: Json = {}
  for (const [k, v] of Object.entries(input ?? {})) if (v !== undefined && v !== null) out[k] = v
  return out
}

function jsonSchema(properties: Json, required: string[] = []): any {
  return { type: "object", properties, required, additionalProperties: false }
}

const S = {
  str: (description: string) => ({ type: "string", description }),
  int: (description: string) => ({ type: "integer", description }),
  num: (description: string) => ({ type: "number", description }),
  bool: (description: string) => ({ type: "boolean", description }),
  enum: (values: string[], description: string) => ({ type: "string", enum: values, description }),
  arr4: (description: string) => ({ type: "array", items: { type: "integer" }, minItems: 4, maxItems: 4, description }),
}

const TARGET_DOC = "target is an application exe/name/identity (e.g. 'firefox', 'cosmic-edit' on Linux; 'notepad.exe', 'firefox.exe' on Windows), a window title substring, or 'active'. Omit it to use the foreground window. For an element action, target is optional because element IDs remember their window."

const NAMESPACE_DESCRIPTION = "Native desktop computer use on Linux (AT-SPI, X11/XWayland, Wayland/COSMIC) and Windows (UI Automation): observe applications through the accessibility tree + screenshots + optional OCR (Tesseract on Linux, Windows OCR on Windows), then act semantically (element IDs, patterns/actions, text) with automatic delta verification. Prefer observe -> act -> verify-delta. Coordinates are virtual-desktop pixels; screenshot labels (#id) match semantic element IDs. Emergency stop: Windows global hotkey Ctrl+Alt+Shift+F12, or desktop.control action='stop' on any platform (on Linux also the helper CLI `estop`); resume with action='resume'."

export default Plugin.define({
  id: "opencode-computer-use",
  async setup(ctx) {
    const cfg = resolveConfig(ctx.options ?? {})
    const client = new HelperClient(cfg)
    // Warm the helper in the background; failures surface on first tool use.
    void client.ensure().catch(() => {})

    // Publish the agent playbook from the package itself so npm installs need no file copying.
    if (existsSync(SKILL_FILE)) {
      try {
        const skill = readSkill(SKILL_FILE)
        await ctx.skill.transform((editor) => {
          editor.add({
            id: Skill.ID.make(SKILL_ID),
            name: Skill.Name.make(skill.name),
            ...(skill.description ? { description: skill.description } : {}),
            path: Skill.Info.fields.path.make(SKILL_FILE),
            content: skill.content,
          })
        })
      } catch (error) {
        console.error(`[${PRODUCT}] could not register skill ${SKILL_ID}: ${error instanceof Error ? error.message : String(error)}`)
      }
    }

    async function approve(error: Json, context: any): Promise<void> {
      const app = String(error?.app ?? "").trim()
      if (!app) return
      await ctx.permission.assert({
        sessionID: context.sessionID,
        agent: context.agent,
        action: "desktop_use",
        resources: [app],
        save: [app],
        source: { type: "tool", messageID: context.messageID, id: context.id },
        metadata: { app, capability: error.capability, reason: error.reason, origin: PRODUCT },
      } as any)
    }

    async function invoke(tool: string, params: Json, context: any, method: string = tool): Promise<any> {
      const approved: string[] = []
      for (let attempt = 0; attempt < 4; attempt++) {
        let out: Json
        try {
          const detail = params?.action ? `${tool}.${params.action}` : params?.for ? `${tool}.${params.for}` : tool
          await context.progress?.({ status: `desktop: ${detail}` })
        } catch {}
        try {
          out = await client.rpc(method, params, String(context.sessionID ?? "default"), approved, context.signal)
        } catch (error: any) {
          if (error?.name === "AbortError") throw error
          return {
            content: [{ type: "text", text: `Desktop tool error [TRANSPORT]: ${error?.message ?? String(error)}` }],
            metadata: { ok: false, error: "TRANSPORT" },
          }
        }
        if (out.ok) return toResult(out)
        const err = out.error ?? {}
        if (err.code === "APPROVAL_REQUIRED" && !approved.includes(String(err.app))) {
          // Let OpenCode prompt (or auto-allow via saved/global rules). A rejection propagates as Tool.Error.
          await approve(err, context)
          approved.push(String(err.app))
          continue
        }
        const extra = err.code === "HALTED" ? " An emergency stop is active; only 'resume' via desktop.control restores automation after the cause is resolved." : ""
        return {
          content: [{ type: "text", text: `Desktop tool error [${err.code ?? "ERROR"}]: ${err.message ?? JSON.stringify(err)}${extra}` }],
          metadata: { ok: false, error: err.code ?? "ERROR", app: err.app },
        }
      }
      return { content: [{ type: "text", text: "Desktop tool error [APPROVAL_LOOP]: application approval did not converge." }], metadata: { ok: false, error: "APPROVAL_LOOP" } }
    }

    function toResult(out: Json): any {
      const text = typeof out.text === "string" && out.text.length > 0 ? out.text : JSON.stringify({ action: out.action, ok: out.ok }, null, 2)
      const content: any[] = [{ type: "text", text }]
      const image = out.image
      if (image?.data && image?.mime) {
        content.push({ type: "file", uri: `data:${image.mime};base64,${image.data}`, mime: image.mime, name: "desktop-observation.jpg" })
      }
      const meta: Json = { ok: true, action: out.action }
      for (const key of ["app", "via", "state", "satisfied", "waitedMs", "halted", "armed", "hotkey", "overlay", "hooks"]) if (out[key] !== undefined) meta[key] = out[key]
      if (out.meta && typeof out.meta === "object") {
        for (const [k, v] of Object.entries(out.meta)) {
          if (v !== null && typeof v !== "object") meta[k] = v
        }
        if (out.meta.observation && typeof out.meta.observation === "object") {
          for (const [k, v] of Object.entries(out.meta.observation)) if (v !== null && typeof v !== "object") meta[k] = v
        }
      }
      return { content, metadata: meta }
    }

    await ctx.tool.transform((editor) => {
      editor.namespace({ name: "desktop", description: NAMESPACE_DESCRIPTION })

      editor.add({
        name: "windows",
        description: "List visible top-level application windows (windowId/handle, app identity/exe, title, pid, bounds, foreground, policy effect) and monitors. On Windows handles are HWNDs; on Linux they are X11/Wayland/AT-SPI window identifiers. Titles/bounds of ask/deny apps are hidden until approved. Call this first when you do not know which app/window to target.",
        input: jsonSchema({}) as any,
        options: { namespace: "desktop" },
        execute: async (_input, context) => invoke("windows", {}, context),
      })

      editor.add({
        name: "launch",
        description: "Launch an application through policy checks. Linux examples: firefox, cosmic-edit, gnome-text-editor, or a command name/absolute path. Windows examples: notepad, paint, calculator, settings, firefox, edge, chrome, explorer, or an executable name/absolute .exe path (e.g. {app:'notepad'} or {app:'C:\\\\Windows\\\\System32\\\\mspaint.exe'}). Unknown apps trigger an OpenCode permission prompt. Waits for the main window and returns its first observation/delta.",
        input: jsonSchema({
          app: S.str("Application alias, command/executable name, or absolute path"),
          args: S.str("Optional command-line arguments"),
          workingDirectory: S.str("Optional working directory"),
          waitMs: S.int("How long to wait for a window in ms (default 5000)"),
          observe: S.bool("Include first observation (default true)"),
          mode: S.enum(["auto", "ax", "vision", "both"], "Observation mode"),
          maxWidth: S.int("Max screenshot width in pixels"),
        }, ["app"]) as any,
        options: { namespace: "desktop" },
        execute: async (input, context) => invoke("launch", cleanParams(input as Json), context),
      })

      editor.add({
        name: "observe",
        description: [
          "Observe an application window with the accessibility tree (UI Automation on Windows, AT-SPI on Linux) and/or screenshot/OCR, returning compact element IDs (#N), state, and an annotated image.",
          "Incremental by default: repeat observations on the same window return only added/changed/removed elements, OCR changes, and a cropped diff image (or no image/compact 'no changes'), which saves tokens.",
          "modes: auto = AX/AT-SPI + screenshot (OCR auto-fallback for sparse AX like browsers/canvas when OCR is available); ax = AX/AT-SPI only (fast, no screenshot unless includeScreenshot=true); vision = screenshot + OCR, no AX; both = AX/AT-SPI + OCR + screenshot; ocr = OCR + screenshot, no AX. Linux OCR uses the optional tesseract CLI and is skipped when it is not installed.",
          "Use region=[x,y,w,h] (virtual desktop pixels, e.g. a dialog or form area) to restrict output and reduce image size. Use full=true to get the entire tree again. After an element action you usually do not need a separate observe: desktop.act already returns the delta.",
        ].join(" "),
        input: jsonSchema({
          target: S.str(TARGET_DOC),
          windowId: S.int("Exact window handle from desktop.windows"),
          mode: S.enum(["auto", "ax", "vision", "both", "ocr"], "Perception mode (default auto)"),
          full: S.bool("Return the full element tree instead of only changes"),
          includeScreenshot: S.bool("Include the screenshot (default true for auto/vision/both)"),
          annotate: S.bool("Draw #id boxes/labels on screenshots (default true)"),
          region: S.arr4("Optional [x,y,width,height] region in virtual-desktop pixels"),
          maxElements: S.int("Maximum semantic elements (default 160)"),
          maxWidth: S.int("Max output image width (default 1280)"),
          diff: S.bool("Return incremental diff image/text (default true)"),
          textLimit: S.int("Max characters of text/value captured per text control"),
          forceFullImage: S.bool("Force a full screenshot even if cached"),
        }) as any,
        options: { namespace: "desktop" },
        execute: async (input, context) => invoke("observe", cleanParams(input as Json), context),
      })

      editor.add({
        name: "act",
        description: [
          "Act on a semantic element (#id from the latest observation) or coordinates, then automatically return the observation delta/image to verify the result.",
          "Prefer element IDs over coordinates. Semantic actions try accessibility patterns/actions first (UI Automation patterns such as InvokePattern, ValuePattern, TogglePattern, SelectionItemPattern, ExpandCollapsePattern, ScrollPattern on Windows; AT-SPI actions, EditableText and Selection on Linux) and fall back to real mouse/keyboard input only when needed; the response reports via.",
          "Actions: click, double_click, right_click, middle_click, hover, drag (x,y -> toX,toY or element -> toX,toY), scroll (direction up/down/left/right, amount notches), type (text; set clear=true to select-all first; optional element focuses it), set_value (element, text; ValuePattern/AT-SPI EditableText or keyboard fallback), key (chord or sequence e.g. 'ctrl+s', 'enter', 'alt+f4', 'tab tab enter'), invoke, toggle, select, expand, collapse, focus, scroll_into_view, click_text (text: finds a visible control by name/value or OCR text and clicks it).",
          "Sensitive values are redacted; typing secrets/passwords is blocked by policy. Long text uses clipboard paste (usually >80 chars) with clipboard restoration when allowed by policy (clipboard tools such as wl-clipboard on Wayland may be needed; otherwise falls back to typing). For typing into a document editor, element=#document or no element works once the window is active.",
          "If the app is 'ask' in policy, OpenCode will prompt for permission before any input.",
        ].join(" "),
        input: jsonSchema({
          action: S.enum(["click", "double_click", "right_click", "middle_click", "hover", "drag", "scroll", "type", "set_value", "key", "invoke", "toggle", "select", "expand", "collapse", "focus", "scroll_into_view", "click_text"], "Action to perform"),
          target: S.str(TARGET_DOC),
          windowId: S.int("Exact window handle"),
          element: S.int("Semantic element #id from the latest observation"),
          text: S.str("Text for type/set_value/click_text"),
          key: S.str("Key chord/sequence for action='key'"),
          x: S.int("Virtual-desktop x coordinate"), y: S.int("Virtual-desktop y coordinate"),
          toX: S.int("Drag end x"), toY: S.int("Drag end y"),
          direction: S.enum(["up", "down", "left", "right"], "Scroll direction"),
          amount: S.int("Scroll notches (1-20, default 3)"),
          clear: S.bool("For type: select-all/clear before typing"),
          observe: S.bool("Return verification observation (default true)"),
          mode: S.enum(["auto", "ax", "vision", "both", "ocr"], "Verification observation mode"),
          full: S.bool("Force full verification tree"),
          maxElements: S.int("Max verification elements"), maxWidth: S.int("Max verification image width"),
          settleMs: S.int("Wait before verification observation (default 140)"),
          includeScreenshot: S.bool("Include verification screenshot"),
          region: S.arr4("Optional verification region"),
          textLimit: S.int("Max text captured per control"),
        }, ["action"]) as any,
        options: { namespace: "desktop" },
        execute: async (input, context) => invoke("act", cleanParams(input as Json), context),
      })

      editor.add({
        name: "window",
        description: "Manage a window: focus/activate, minimize, maximize, restore, move, resize, set_bounds, or close (WM_CLOSE on Windows; window-manager/compositor close on Linux, allowing save prompts). Returns the updated bounds and (by default) a verification observation. App policy applies; some window operations are restricted by Wayland compositors.",
        input: jsonSchema({
          action: S.enum(["focus", "minimize", "maximize", "restore", "move", "resize", "set_bounds", "close"], "Window operation"),
          target: S.str(TARGET_DOC), windowId: S.int("Exact window handle"),
          x: S.int("New x"), y: S.int("New y"), width: S.int("New width (>=80)"), height: S.int("New height (>=60)"),
          observe: S.bool("Verify with observation (default true)"),
          mode: S.enum(["auto", "ax", "vision", "both", "ocr"], "Observation mode"),
          maxElements: S.int("Max elements"), maxWidth: S.int("Max image width"), settleMs: S.int("Settle delay ms"),
        }, ["action"]) as any,
        options: { namespace: "desktop" },
        execute: async (input, context) => invoke("window", cleanParams(input as Json), context),
      })

      editor.add({
        name: "wait",
        description: "Wait for a condition with polling, then return a verification observation: for='text' (text appears in the accessibility tree: UI Automation on Windows or AT-SPI on Linux; set ocr=true to also search OCR text), for='window' (window/title appears; target and/or text/title match), for='focus' (target app becomes foreground), for='change' (pixels change from the current state/region), for='time' (fixed duration ms). Timeouts return satisfied=false rather than throwing; emergency stop interrupts waiting.",
        input: jsonSchema({
          for: S.enum(["text", "window", "change", "time", "focus"], "Condition to wait for"),
          target: S.str("Target for text/change/focus; for window waits this is an app/title match"),
          windowId: S.int("Exact window handle for text/change/focus"),
          text: S.str("Text to wait for (for='text'), or title substring (for='window')"),
          ocr: S.bool("For text waits: also search OCR text (slower, useful for browsers/canvas)"),
          timeoutMs: S.int("Timeout/duration in ms (default 5000, max 60000)"),
          pollMs: S.int("Poll interval ms (default 110)"),
          region: S.arr4("Region for change waits / observation"),
          observe: S.bool("Verify with observation (default true)"),
          full: S.bool("Force full verification tree"), mode: S.enum(["auto", "ax", "vision", "both", "ocr"], "Observation mode"),
          maxElements: S.int("Max elements"), maxWidth: S.int("Max image width"), includeScreenshot: S.bool("Include screenshot"),
        }, ["for"]) as any,
        options: { namespace: "desktop" },
        execute: async (input, context) => invoke("wait", cleanParams(input as Json), context),
      })

      editor.add({
        name: "control",
        description: "Safety/status control. action='status' returns armed/halted state, indicator/hotkey status, policy summary and latency metrics. action='stop' triggers an emergency stop immediately (releases held inputs, blocks all desktop tools until resumed; on Windows the global hotkey Ctrl+Alt+Shift+F12 does the same even while a call is hung, while on Linux especially Wayland there is no guaranteed global hotkey, so use desktop.control action='stop' or the helper CLI `estop`). action='resume' re-arms after resolving the cause. action='release' hides the indicator without halting. action='policy' lists app permissions and sensitive-data protections.",
        input: jsonSchema({ action: S.enum(["status", "stop", "resume", "release", "policy"], "Control action") }, ["action"]) as any,
        options: { namespace: "desktop" },
        execute: async (input, context) => invoke("control", cleanParams(input as Json), context, "control"),
      })
    })

    return () => {}
  },
})
