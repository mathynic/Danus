// One bounded search call. codex_cli explicitly invokes a model. No credentials are printed.
import { search } from "../.pi/extensions/web-search/index.ts";
const result = await search(process.argv[2] || "Attention Is All You Need arxiv", 10,
  undefined, { ...process.env, ...(process.argv[3] ? { DANUS_WEB_SEARCH_BACKEND: process.argv[3] } : {}),
    DANUS_ROLE: "verifier", DANUS_EXECUTION_PROFILE: "verifier_text" });
console.log(JSON.stringify(result, null, 2));
process.exitCode = result.status === "ok" ? 0 : 1;
