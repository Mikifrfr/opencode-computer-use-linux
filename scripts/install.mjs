#!/usr/bin/env node
// One-command installer for the OpenCode Computer Use plugin.
//
//   Windows (upstream reference): npx @mikifrfr/opencode-computer-use
//   Linux:   bash scripts/install.sh   (from a source checkout; see README)
//
// On Windows this installs the plugin through `opencode plugin add` and checks
// the bundled .NET helper runtime. On Linux it registers the local source
// checkout in the global OpenCode config `plugins` array, builds the optional
// Wayland sidecar (best effort), installs the default policy, and verifies the
// Python helper. Both platforms add the `desktop_use` approval rule to the
// global OpenCode config.
import { spawnSync } from "node:child_process"
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { createInterface } from "node:readline/promises"
import { fileURLToPath } from "node:url"
import jsonc from "jsonc-parser"

const { applyEdits, modify, parse } = jsonc

export const PACKAGE_NAME = "@mikifrfr/opencode-computer-use-linux"
export const PLUGIN_SPEC = `${PACKAGE_NAME}@latest`
export const PERMISSION_RULE = Object.freeze({ action: "desktop_use", resource: "*", effect: "ask" })
export const DOTNET_RUNTIME_ID = "Microsoft.DotNet.DesktopRuntime.8"
const MIN_OPENCODE = [2, 5, 0]
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")

export function defaultHelperPath(platform = process.platform, root = ROOT) {
  if (platform === "win32") return path.join(root, "bin", "DesktopHelper.exe")
  const packaged = path.join(root, "bin", "DesktopHelper")
  if (existsSync(packaged)) return packaged
  return path.join(root, "helper", "linux", "desktop-helper")
}

const HELPER_EXE = defaultHelperPath()

const LINUX_DEPENDENCY_SUMMARY =
  "Linux deps (Debian/Ubuntu names): python3, python3-gi, gir1.2-atspi-2.0, gir1.2-gtk-3.0, gir1.2-gdkpixbuf-2.0, python3-cairo, gir1.2-pango-1.0 " +
  "(usually preinstalled on desktop systems). Optional: tesseract-ocr + tesseract for OCR, wl-clipboard + wtype for Wayland clipboard/text, " +
  "/dev/uinput write access for virtual keyboard/pointer input on Wayland/XWayland (usually granted by udev ACLs), libwayland-dev + gcc + pkg-config for the cua-wl sidecar. xdotool is not required."

const LINUX_APT_HINT =
  "sudo apt install python3-gi gir1.2-atspi-2.0 gir1.2-gtk-3.0 gir1.2-gdkpixbuf-2.0 python3-cairo gir1.2-pango-1.0 " +
  "(optional: tesseract-ocr wl-clipboard wtype libwayland-dev gcc pkg-config)"

function helpText(platform = process.platform) {
  if (platform === "win32") {
    return `OpenCode Computer Use installer

Usage
  npx @mikifrfr/opencode-computer-use-linux [options]

Options
  -n, --dry-run      Show what would happen without changing anything
  -y, --yes          Install the .NET 8 Desktop Runtime with winget if missing (no prompt)
      --no-runtime   Skip the DesktopHelper runtime check
  -h, --help         Show this help

What it does
  1. Runs: opencode plugin add ${PLUGIN_SPEC}
  2. Adds { "action": "desktop_use", "resource": "*", "effect": "ask" } to the
     global OpenCode permissions when no desktop_use rule is configured yet
  3. Checks that the bundled native helper can run (.NET 8 Desktop Runtime) and
     offers a winget install when it is missing

Manual install
  opencode plugin add ${PLUGIN_SPEC}
  then add the desktop_use permission rule from the README to your global
  opencode.json(c) and install the .NET 8 Desktop Runtime.`
  }
  return `OpenCode Computer Use installer (Linux)

Usage
  bash scripts/install.sh [options]     # from a source checkout (recommended)
  node scripts/install.mjs [options]

Options
  -n, --dry-run      Show what would happen without changing anything
  -y, --yes          Assume yes (accepted for parity with Windows; no prompts)
      --no-runtime   Skip the DesktopHelper runtime check
  -h, --help         Show this help

What it does on Linux
  1. Registers this source checkout (absolute path) in the global OpenCode
     config "plugins" array (JSONC comments/formatting preserved)
  2. Adds { "action": "desktop_use", "resource": "*", "effect": "ask" } to the
     global OpenCode permissions when no desktop_use rule is configured yet
  3. Builds the optional Wayland sidecar (best effort; skips cleanly when
     libwayland-dev/gcc/pkg-config are missing) and installs the default policy
  4. Verifies helper/linux/desktop-helper and prints dependency hints

Manual install
  Add the absolute path of this checkout to the "plugins" array in your global
  ~/.config/opencode/opencode.json(c), add the desktop_use permission rule from
  the README, install the default policy with:
    helper/linux/desktop-helper install-policy
  and verify with:
    helper/linux/desktop-helper version

Note: the npm package is not published for Linux; use this source checkout.
${LINUX_DEPENDENCY_SUMMARY}`
}

const HELP = helpText()

export function parseArgs(argv) {
  const opts = { dryRun: false, yes: false, noRuntime: false, help: false }
  for (const arg of argv) {
    if (arg === "-n" || arg === "--dry-run") opts.dryRun = true
    else if (arg === "-y" || arg === "--yes") opts.yes = true
    else if (arg === "--no-runtime") opts.noRuntime = true
    else if (arg === "-h" || arg === "--help") opts.help = true
    else throw new Error(`Unknown option: ${arg}. Run with --help for usage.`)
  }
  return opts
}

export function globalConfigDir(env = process.env, home = os.homedir()) {
  if (env.OPENCODE_CONFIG_DIR) return env.OPENCODE_CONFIG_DIR
  return path.join(env.XDG_CONFIG_HOME || path.join(home, ".config"), "opencode")
}

export function resolveConfigFile(directory) {
  const candidates = [
    path.join(directory, "opencode.json"),
    path.join(directory, "opencode.jsonc"),
    path.join(directory, ".opencode", "opencode.json"),
    path.join(directory, ".opencode", "opencode.jsonc"),
  ]
  for (const candidate of candidates) {
    try {
      if (statSync(candidate).isFile()) return candidate
    } catch {}
  }
  return candidates[0]
}

export function hasDesktopRule(config) {
  return (
    Array.isArray(config?.permissions) &&
    config.permissions.some((rule) => rule && typeof rule === "object" && rule.action === "desktop_use")
  )
}

export function hasPluginEntry(config, root = ROOT, configFile = null) {
  if (!Array.isArray(config?.plugins)) return false
  const baseDir = configFile ? path.dirname(configFile) : process.cwd()
  const target = path.resolve(root)
  return config.plugins.some((entry) => {
    const value = Array.isArray(entry) ? entry[0] : entry
    if (typeof value !== "string") return false
    try {
      const resolved = path.isAbsolute(value) ? path.resolve(value) : path.resolve(baseDir, value)
      return resolved === target
    } catch {
      return false
    }
  })
}

/**
 * Ensure the global OpenCode config registers this local checkout in the
 * `plugins` array. Existing entries, comments, and formatting are preserved.
 */
export function ensurePluginsEntry(file, root = ROOT) {
  const existed = existsSync(file)
  const original = existed ? readFileSync(file, "utf8") : ""
  const base = original.trim() ? original : "{}"

  const errors = []
  const config = parse(base, errors, { allowTrailingComma: true })
  if (errors.length || !config || typeof config !== "object" || Array.isArray(config)) {
    throw new Error(`Could not parse ${file} as JSON/JSONC. Fix the file and run the installer again.`)
  }
  if (config.plugins !== undefined && !Array.isArray(config.plugins)) {
    throw new Error(`"plugins" in ${file} must be an array.`)
  }
  const normalizedRoot = path.resolve(root)
  if (hasPluginEntry(config, normalizedRoot, file)) {
    return { path: file, changed: false, created: false, reason: "existing" }
  }

  const formattingOptions = { tabSize: 2, insertSpaces: true }
  const plugins = Array.isArray(config.plugins) ? config.plugins : []
  const edits =
    config.plugins === undefined
      ? modify(base, ["plugins"], [normalizedRoot], { formattingOptions })
      : modify(base, ["plugins", plugins.length], normalizedRoot, { formattingOptions })
  let updated = applyEdits(base, edits)
  if (!updated.endsWith("\n")) updated += "\n"

  const checkErrors = []
  const checked = parse(updated, checkErrors, { allowTrailingComma: true })
  if (checkErrors.length || !hasPluginEntry(checked, normalizedRoot, file)) {
    throw new Error(`Internal error: generated configuration for ${file} is invalid.`)
  }

  if (!existed) mkdirSync(path.dirname(file), { recursive: true })
  writeFileSync(file, updated, "utf8")
  return { path: file, changed: true, created: !existed, reason: "added" }
}

/**
 * Ensure the global OpenCode config grants an approval prompt for `desktop_use`.
 * Existing desktop_use rules (allow, ask, or deny) are left untouched. JSONC
 * comments and formatting outside the edited array are preserved.
 */
export function ensurePermissionRule(file) {
  const existed = existsSync(file)
  const original = existed ? readFileSync(file, "utf8") : ""
  const base = original.trim() ? original : "{}"

  const errors = []
  const config = parse(base, errors, { allowTrailingComma: true })
  if (errors.length || !config || typeof config !== "object" || Array.isArray(config)) {
    throw new Error(`Could not parse ${file} as JSON/JSONC. Fix the file and run the installer again.`)
  }
  if (config.permissions !== undefined && !Array.isArray(config.permissions)) {
    throw new Error(`"permissions" in ${file} must be an array.`)
  }
  if (hasDesktopRule(config)) {
    return { path: file, changed: false, created: false, reason: "existing" }
  }

  const formattingOptions = { tabSize: 2, insertSpaces: true }
  const permissions = Array.isArray(config.permissions) ? config.permissions : []
  const edits =
    config.permissions === undefined
      ? modify(base, ["permissions"], [PERMISSION_RULE], { formattingOptions })
      : modify(base, ["permissions", permissions.length], PERMISSION_RULE, { formattingOptions })
  let updated = applyEdits(base, edits)
  if (!updated.endsWith("\n")) updated += "\n"

  const checkErrors = []
  const checked = parse(updated, checkErrors, { allowTrailingComma: true })
  if (checkErrors.length || !hasDesktopRule(checked)) {
    throw new Error(`Internal error: generated configuration for ${file} is invalid.`)
  }

  if (!existed) mkdirSync(path.dirname(file), { recursive: true })
  writeFileSync(file, updated, "utf8")
  return { path: file, changed: true, created: !existed, reason: "added" }
}

export function parseVersion(text) {
  const clean = String(text ?? "").replace(/\x1b\[[0-9;]*m/g, "")
  const match = clean.match(/(\d+)\.(\d+)\.(\d+)/)
  return match ? match.slice(1, 4).map(Number) : null
}

export function versionAtLeast(version, minimum) {
  for (let i = 0; i < 3; i++) {
    const a = version[i] ?? 0
    const b = minimum[i] ?? 0
    if (a !== b) return a > b
  }
  return true
}

export function checkHelper(helper = defaultHelperPath()) {
  if (!existsSync(helper)) {
    const hint =
      process.platform === "win32"
        ? "From a source checkout, run: powershell -File helper/build.ps1"
        : "From a source checkout, run: bash scripts/install.sh (or bash scripts/build-helper-linux.sh)"
    return {
      ok: false,
      reason: "missing",
      detail: `Bundled helper not found at ${helper}. ${hint}`,
    }
  }
  const result = spawnSync(helper, ["version"], { encoding: "utf8", timeout: 15000, windowsHide: true })
  const version = String(result.stdout ?? "").trim()
  if (result.status === 0 && version) return { ok: true, version }
  const detail =
    [result.stderr, result.stdout, result.error?.message].filter(Boolean).join(" ").trim().slice(0, 300) ||
    `exit ${result.status}`
  return { ok: false, reason: "runtime", detail }
}

function runOpenCode(args, { stdio = ["ignore", "pipe", "pipe"], timeout = 15000 } = {}) {
  return spawnSync("opencode", args, {
    shell: process.platform === "win32",
    encoding: "utf8",
    timeout,
    stdio,
    windowsHide: true,
  })
}

function opencodeVersion() {
  const result = runOpenCode(["--version"])
  if (result.error || result.status !== 0) {
    throw new Error(
      "OpenCode was not found on PATH. Install OpenCode V2 first (https://opencode.ai/docs), then run this installer again.",
    )
  }
  const raw = String(result.stdout || result.stderr || "").trim()
  return { raw, parsed: parseVersion(raw) }
}

function hasWinget() {
  const result = spawnSync("winget", ["--version"], { shell: true, encoding: "utf8", timeout: 15000, windowsHide: true })
  return result.status === 0
}

function installRuntimeWithWinget() {
  console.log("-> Installing the .NET 8 Desktop Runtime with winget (accept the Windows prompt if shown)...")
  const result = spawnSync(
    "winget",
    [
      "install",
      "--id",
      DOTNET_RUNTIME_ID,
      "--exact",
      "--source",
      "winget",
      "--accept-package-agreements",
      "--accept-source-agreements",
    ],
    { stdio: "inherit", shell: true },
  )
  return result.status === 0
}

async function askYesNo(question) {
  const rl = createInterface({ input: process.stdin, output: process.stdout })
  try {
    const answer = (await rl.question(question)).trim().toLowerCase()
    return !(answer === "n" || answer === "no")
  } finally {
    rl.close()
  }
}

function buildLinuxSidecar({ dryRun = false } = {}) {
  const script = path.join(ROOT, "scripts", "build-helper-linux.sh")
  const display = path.relative(ROOT, script) || script
  if (dryRun) {
    console.log(`[dry-run] bash ${display}`)
    return
  }
  if (!existsSync(script)) {
    console.log(`[skip] ${display} not found`)
    return
  }
  console.log(`-> bash ${display}`)
  const result = spawnSync("bash", [script], { stdio: "inherit", timeout: 120000 })
  if (result.error || result.status !== 0) {
    console.log("[warn] Optional Wayland sidecar build did not complete; the helper still works for X11/AT-SPI without it.")
  }
}

function installLinuxPolicy({ dryRun = false } = {}) {
  const helper = defaultHelperPath("linux", ROOT)
  if (!existsSync(helper)) {
    console.log(`[skip] Linux helper launcher not found at ${helper}`)
    return
  }
  if (dryRun) {
    console.log(`[dry-run] ${path.relative(ROOT, helper) || helper} install-policy`)
    return
  }
  console.log("-> Installing default app-scoped policy (existing policy is kept)...")
  const result = spawnSync(helper, ["install-policy"], { encoding: "utf8", timeout: 30000, windowsHide: true })
  if (result.error || result.status !== 0) {
    const detail = [result.stderr, result.stdout, result.error?.message].filter(Boolean).join(" ").trim().slice(0, 300)
    console.log(`[warn] helper install-policy did not complete${detail ? `: ${detail}` : ""}`)
  } else {
    console.log("[ok] Default policy installed")
  }
}

export async function main(argv = process.argv.slice(2), env = process.env) {
  let opts
  try {
    opts = parseArgs(argv)
  } catch (error) {
    console.error(`[!] ${error.message}`)
    return 2
  }
  if (opts.help) {
    console.log(HELP)
    return 0
  }

  const platform = process.platform
  const isWindows = platform === "win32"

  console.log("OpenCode Computer Use installer\n")

  let current
  try {
    current = opencodeVersion()
  } catch (error) {
    console.error(`[!] ${error.message}`)
    return 1
  }
  if (!current.parsed || !versionAtLeast(current.parsed, MIN_OPENCODE)) {
    console.error(`[!] OpenCode 2.5.0 or newer is required (found "${current.raw || "unknown"}").`)
    return 1
  }
  console.log(`[ok] OpenCode ${current.parsed.join(".")}`)

  let configFile
  if (isWindows) {
    if (opts.dryRun) {
      console.log(`[dry-run] opencode plugin add ${PLUGIN_SPEC}`)
    } else {
      console.log(`-> opencode plugin add ${PLUGIN_SPEC}`)
      const added = runOpenCode(["plugin", "add", PLUGIN_SPEC], { stdio: "inherit", timeout: 180000 })
      if (added.error || added.status !== 0) {
        console.error("[!] opencode plugin add failed. Check your network connection and npm registry access, then try again.")
        return 1
      }
      console.log("[ok] Plugin installed and added to OpenCode")
    }
    configFile = resolveConfigFile(globalConfigDir(env))
  } else {
    configFile = resolveConfigFile(globalConfigDir(env))
    if (opts.dryRun) {
      console.log(`[dry-run] register ${ROOT} in the "plugins" array of ${configFile}`)
    } else {
      try {
        const result = ensurePluginsEntry(configFile, ROOT)
        if (result.changed) console.log(`[ok] Registered local plugin in ${result.path}`)
        else console.log(`[ok] Local plugin already registered in ${result.path}`)
      } catch (error) {
        console.error(`[!] ${error.message}`)
        return 1
      }
    }
  }

  if (opts.dryRun) {
    console.log(`[dry-run] ensure desktop_use permission rule in ${configFile}`)
  } else {
    try {
      const result = ensurePermissionRule(configFile)
      if (result.changed) console.log(`[ok] Added the desktop_use approval rule to ${result.path}`)
      else console.log(`[ok] desktop_use rules already configured in ${result.path}`)
    } catch (error) {
      console.error(`[!] ${error.message}`)
      return 1
    }
  }

  if (!isWindows) {
    buildLinuxSidecar({ dryRun: opts.dryRun })
    installLinuxPolicy({ dryRun: opts.dryRun })
  }

  if (opts.noRuntime) {
    console.log("[skip] Runtime check skipped (--no-runtime)")
  } else if (isWindows) {
    let helper = checkHelper()
    if (helper.ok) {
      console.log(`[ok] DesktopHelper ${helper.version} is ready`)
    } else if (helper.reason === "missing") {
      console.error(`[!] ${helper.detail}`)
      return 1
    } else {
      console.log("[!] The bundled DesktopHelper needs the .NET 8 Desktop Runtime, which is not available yet.")
      if (opts.dryRun) {
        console.log(`[dry-run] install ${DOTNET_RUNTIME_ID} with winget if needed`)
      } else {
        const interactive = Boolean(process.stdin.isTTY && process.stdout.isTTY)
        const shouldInstall = opts.yes || (interactive && (await askYesNo("Install the .NET 8 Desktop Runtime now with winget? [Y/n] ")))
        if (shouldInstall) {
          if (!hasWinget()) {
            console.log("[!] winget was not found on PATH.")
          } else {
            installRuntimeWithWinget()
            helper = checkHelper()
            if (helper.ok) console.log(`[ok] DesktopHelper ${helper.version} is ready`)
            else console.log("[!] The .NET 8 Desktop Runtime is still not available after winget finished.")
          }
        }
      }
      if (!helper.ok && !opts.dryRun) {
        console.error(
          "[!] Install the .NET 8 Desktop Runtime manually with `winget install --id Microsoft.DotNet.DesktopRuntime.8 -e` " +
            "(or from https://dotnet.microsoft.com/download/dotnet/8.0), then run this installer again to verify.",
        )
        console.error("    The plugin and permission rule are already configured.")
        return 1
      }
    }
  } else {
    console.log(`[info] ${LINUX_DEPENDENCY_SUMMARY}`)
    if (opts.dryRun) {
      console.log(`[dry-run] check ${defaultHelperPath("linux", ROOT)} version`)
    } else {
      const helper = checkHelper()
      if (helper.ok) {
        console.log(`[ok] DesktopHelper ${helper.version} is ready`)
      } else if (helper.reason === "missing") {
        console.error(`[!] ${helper.detail}`)
        console.error(`    ${LINUX_APT_HINT}`)
        return 1
      } else {
        console.log("[!] The Linux helper could not start yet (missing Python/PyGObject/AT-SPI or runtime dependencies are common).")
        console.log(`    Details: ${helper.detail}`)
        console.log(`    Install dependencies: ${LINUX_APT_HINT}`)
        console.log(`    Then verify: ${defaultHelperPath("linux", ROOT)} version`)
        return 1
      }
    }
  }

  console.log("\nDone. OpenCode applies plugin configuration live; use /reload if the desktop tools are not listed yet.")
  if (!opts.dryRun) console.log('Try asking: "Run desktop.windows() and tell me which apps are open."')
  return 0
}

const invoked = process.argv[1] ? path.resolve(process.argv[1]) : ""
if (invoked && invoked === path.resolve(fileURLToPath(import.meta.url))) {
  main()
    .then((code) => {
      process.exitCode = code
    })
    .catch((error) => {
      console.error(`[!] ${error instanceof Error ? error.message : String(error)}`)
      process.exitCode = 1
    })
}
