// Unit tests for the one-command installer helpers. Runs with `node` or `bun`.
import assert from "node:assert/strict"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"
import { parse as parseJsonc } from "jsonc-parser"
import {
  checkHelper,
  defaultHelperPath,
  ensurePermissionRule,
  ensurePluginsEntry,
  globalConfigDir,
  hasDesktopRule,
  hasPluginEntry,
  parseArgs,
  parseVersion,
  resolveConfigFile,
  versionAtLeast,
} from "../scripts/install.mjs"

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..")

const tests = []
const test = (name, fn) => tests.push([name, fn])

function tempDir() {
  return mkdtempSync(path.join(os.tmpdir(), "opencode-cua-test-"))
}

test("parseArgs accepts documented flags and rejects unknown ones", () => {
  assert.deepEqual(parseArgs(["--dry-run", "-y", "--no-runtime"]), {
    dryRun: true,
    yes: true,
    noRuntime: true,
    help: false,
  })
  assert.equal(parseArgs(["-h"]).help, true)
  assert.throws(() => parseArgs(["--bogus"]), /Unknown option/)
})

test("parseVersion and versionAtLeast compare semantic versions", () => {
  assert.deepEqual(parseVersion("\u001b[32mopencode v2.5.1\u001b[0m"), [2, 5, 1])
  assert.equal(parseVersion("no version here"), null)
  assert.equal(versionAtLeast([2, 5, 0], [2, 5, 0]), true)
  assert.equal(versionAtLeast([2, 5, 1], [2, 5, 0]), true)
  assert.equal(versionAtLeast([2, 4, 9], [2, 5, 0]), false)
  assert.equal(versionAtLeast([3, 0, 0], [2, 5, 0]), true)
})

test("globalConfigDir mirrors OpenCode config discovery", () => {
  assert.equal(globalConfigDir({ OPENCODE_CONFIG_DIR: "D:\\custom" }, "C:\\Users\\me"), "D:\\custom")
  assert.equal(
    globalConfigDir({ XDG_CONFIG_HOME: "D:\\xdg" }, "C:\\Users\\me"),
    path.join("D:\\xdg", "opencode"),
  )
  assert.equal(globalConfigDir({}, "C:\\Users\\me"), path.join("C:\\Users\\me", ".config", "opencode"))
})

test("resolveConfigFile prefers existing opencode.json then opencode.jsonc", () => {
  const dir = tempDir()
  try {
    assert.equal(resolveConfigFile(dir), path.join(dir, "opencode.json"))
    writeFileSync(path.join(dir, "opencode.jsonc"), "{}\n")
    assert.equal(resolveConfigFile(dir), path.join(dir, "opencode.jsonc"))
    writeFileSync(path.join(dir, "opencode.json"), "{}\n")
    assert.equal(resolveConfigFile(dir), path.join(dir, "opencode.json"))
    rmSync(path.join(dir, "opencode.json"))
    rmSync(path.join(dir, "opencode.jsonc"))
    mkdirSync(path.join(dir, ".opencode"))
    writeFileSync(path.join(dir, ".opencode", "opencode.jsonc"), "{}\n")
    assert.equal(resolveConfigFile(dir), path.join(dir, ".opencode", "opencode.jsonc"))
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("ensurePermissionRule appends the ask rule and preserves comments", () => {
  const dir = tempDir()
  try {
    const file = path.join(dir, "opencode.jsonc")
    writeFileSync(
      file,
      '// top comment\n{\n  "$schema": "https://opencode.ai/config.json",\n  "permissions": [\n    // shell rule\n    { "action": "shell", "resource": "*", "effect": "ask" }\n  ]\n}\n',
    )
    const first = ensurePermissionRule(file)
    assert.equal(first.changed, true)
    assert.equal(first.reason, "added")
    const output = readFileSync(file, "utf8")
    assert.match(output, /\/\/ top comment/)
    assert.match(output, /\/\/ shell rule/)
    assert.match(output, /"action": "desktop_use"/)
    assert.match(output, /"effect": "ask"/)
    assert.equal(hasDesktopRule(JSON.parse("{}")), false)

    const second = ensurePermissionRule(file)
    assert.equal(second.changed, false)
    assert.equal(second.reason, "existing")
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("ensurePermissionRule creates a missing config with the ask rule", () => {
  const dir = tempDir()
  try {
    const file = path.join(dir, "nested", "opencode.jsonc")
    const result = ensurePermissionRule(file)
    assert.equal(result.changed, true)
    assert.equal(result.created, true)
    assert.equal(existsSync(file), true)
    const config = JSON.parse(readFileSync(file, "utf8"))
    assert.deepEqual(config.permissions, [{ action: "desktop_use", resource: "*", effect: "ask" }])
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("ensurePermissionRule respects an existing desktop_use rule", () => {
  const dir = tempDir()
  try {
    for (const effect of ["deny", "allow", "ask"]) {
      const file = path.join(dir, `${effect}.jsonc`)
      const original = `{"permissions":[{"action":"desktop_use","resource":"*","effect":"${effect}"}]}\n`
      writeFileSync(file, original)
      const result = ensurePermissionRule(file)
      assert.equal(result.changed, false)
      assert.equal(readFileSync(file, "utf8"), original)
    }
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("ensurePermissionRule rejects malformed or incompatible configs", () => {
  const dir = tempDir()
  try {
    const broken = path.join(dir, "broken.jsonc")
    writeFileSync(broken, "{ not json")
    assert.throws(() => ensurePermissionRule(broken), /Could not parse/)
    assert.equal(readFileSync(broken, "utf8"), "{ not json")

    const wrong = path.join(dir, "wrong.jsonc")
    writeFileSync(wrong, '{"permissions": {}}\n')
    assert.throws(() => ensurePermissionRule(wrong), /must be an array/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("ensurePluginsEntry registers the local checkout and preserves JSONC comments", () => {
  const dir = tempDir()
  try {
    const file = path.join(dir, "opencode.jsonc")
    writeFileSync(
      file,
      '// top comment\n{\n  "$schema": "https://opencode.ai/config.json",\n  "plugins": [\n    // existing plugin\n    "some-plugin"\n  ]\n}\n',
    )
    const root = path.join(dir, "my checkout")
    const first = ensurePluginsEntry(file, root)
    assert.equal(first.changed, true)
    assert.equal(first.reason, "added")
    const output = readFileSync(file, "utf8")
    assert.match(output, /\/\/ top comment/)
    assert.match(output, /\/\/ existing plugin/)
    assert.match(output, /"some-plugin"/)
    const parsed = parseJsonc(output, [], { allowTrailingComma: true })
    assert.deepEqual(parsed.plugins, ["some-plugin", path.resolve(root)])
    assert.equal(hasPluginEntry(parsed, root, file), true)

    const second = ensurePluginsEntry(file, root)
    assert.equal(second.changed, false)
    assert.equal(second.reason, "existing")
    assert.equal(readFileSync(file, "utf8"), output)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("ensurePluginsEntry creates a missing config and recognizes existing entries", () => {
  const dir = tempDir()
  try {
    const file = path.join(dir, "nested", "opencode.jsonc")
    const created = ensurePluginsEntry(file, REPO_ROOT)
    assert.equal(created.changed, true)
    assert.equal(created.created, true)
    assert.equal(existsSync(file), true)
    const config = JSON.parse(readFileSync(file, "utf8"))
    assert.deepEqual(config.plugins, [REPO_ROOT])

    // Existing tuple/relative entries are treated as already registered.
    const relativeFile = path.join(dir, "rel.jsonc")
    const targetDir = path.join(dir, "plugin-dir")
    writeFileSync(relativeFile, JSON.stringify({ plugins: [["./plugin-dir", { foo: true }]] }) + "\n")
    assert.equal(hasPluginEntry(JSON.parse(readFileSync(relativeFile, "utf8")), targetDir, relativeFile), true)
    const tupleResult = ensurePluginsEntry(relativeFile, targetDir)
    assert.equal(tupleResult.changed, false)

    assert.equal(hasPluginEntry({}, REPO_ROOT), false)
    assert.equal(hasPluginEntry({ plugins: [123, null, "other"] }, REPO_ROOT), false)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("ensurePluginsEntry rejects malformed or incompatible configs", () => {
  const dir = tempDir()
  try {
    const broken = path.join(dir, "broken.jsonc")
    writeFileSync(broken, "{ not json")
    assert.throws(() => ensurePluginsEntry(broken, REPO_ROOT), /Could not parse/)
    assert.equal(readFileSync(broken, "utf8"), "{ not json")

    const wrong = path.join(dir, "wrong.jsonc")
    writeFileSync(wrong, '{"plugins": {}}\n')
    assert.throws(() => ensurePluginsEntry(wrong, REPO_ROOT), /must be an array/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test("defaultHelperPath is platform-aware", () => {
  const win = defaultHelperPath("win32", "/repo")
  assert.equal(win, path.join("/repo", "bin", "DesktopHelper.exe"))
  const linux = defaultHelperPath("linux", "/repo")
  assert.equal(linux, path.join("/repo", "helper", "linux", "desktop-helper"))
})

test("checkHelper reports missing helpers and runtime failures", () => {
  const dir = tempDir()
  try {
    const missing = checkHelper(path.join(dir, "does-not-exist.exe"))
    assert.equal(missing.ok, false)
    assert.equal(missing.reason, "missing")

    const broken = checkHelper(process.execPath)
    assert.equal(broken.ok, false)
    assert.equal(broken.reason, "runtime")
    assert.equal(typeof broken.detail, "string")
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

let failed = 0
for (const [name, fn] of tests) {
  try {
    await fn()
    console.log(`ok - ${name}`)
  } catch (error) {
    failed++
    console.error(`not ok - ${name}`)
    console.error(error)
  }
}
console.log(`\n${tests.length - failed}/${tests.length} installer tests passed`)
if (failed) process.exitCode = 1
