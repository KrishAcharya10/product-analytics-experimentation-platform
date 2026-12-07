// Runs Python from backend/.venv if it exists (Windows or Unix layout), otherwise the system python.
// Usage: node scripts/py.mjs -m scripts.run_demo [args]   (cwd is set to backend/)
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const backend = join(dirname(fileURLToPath(import.meta.url)), "..", "backend");
const candidates = [join(backend, ".venv", "Scripts", "python.exe"), join(backend, ".venv", "bin", "python")];
const python = candidates.find(existsSync) ?? (process.platform === "win32" ? "python" : "python3");
const r = spawnSync(python, process.argv.slice(2), { cwd: backend, stdio: "inherit", env: { ...process.env, FORCE_COLOR: "1" } });
process.exit(r.status ?? 1);
