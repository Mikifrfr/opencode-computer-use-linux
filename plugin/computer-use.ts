// OpenCode computer-use plugin entrypoint template.
// Copy this file to ~/.config/opencode/plugins/computer-use.ts when the repository
// is cloned to ~/.config/opencode/cua-plugin. On Linux, `bash scripts/install.sh`
// registers this checkout in the global OpenCode config `plugins` array instead
// (or you can copy this loader template and adjust the relative import path).
// On Windows, `scripts/install.ps1` generates a path-adjusted loader version
// automatically for other clone locations.
export { default } from "../cua-plugin/src/index.ts"
