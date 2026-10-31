// Keep the legacy CJS plugin API while using the maintained minimatch release.
import Module, { createRequire } from "node:module"
import { dirname, join } from "node:path"

const load = createRequire(import.meta.url)
const originalLoad = Module._load
Module._load = function (specifier, ...args) {
  const result = originalLoad.call(this, specifier, ...args)
  if (specifier === "minimatch" && typeof result.minimatch === "function") {
    // Old ESLint plugins call require("minimatch") directly; newer consumers
    // use named exports. The callable facade supports both without patching
    // installed packages or keeping the vulnerable legacy implementation.
    return Object.assign(result.minimatch, result)
  }
  return result
}

load(join(dirname(load.resolve("eslint/package.json")), "bin/eslint.js"))
