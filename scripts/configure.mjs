#!/usr/bin/env node
// Applies the desktop_use permission rule to the global OpenCode config.
// Used by scripts/install.ps1 for source-checkout installs.
import { ensurePermissionRule, globalConfigDir, resolveConfigFile } from "./install.mjs"

try {
  const result = ensurePermissionRule(resolveConfigFile(globalConfigDir()))
  console.log(
    result.changed
      ? `    Added desktop_use approval rule to ${result.path}`
      : `    desktop_use rules already configured in ${result.path}`,
  )
} catch (error) {
  console.error(`    ${error instanceof Error ? error.message : String(error)}`)
  process.exitCode = 1
}
