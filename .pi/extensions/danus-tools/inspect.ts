/** Machine-readable role/tool probe; starts and always closes the real servers. */
import { DanusToolsBridge, resolveExecutionConfig, type DanusRole } from "./index.js";

const role = process.argv[2] as DanusRole | undefined;
const profiles: Record<DanusRole, string> = {
	worker: "worker_json",
	verifier: "verifier_text",
	main: "main_interactive",
};
if (!role || !profiles[role]) throw new Error("usage: npm run inspect -- worker|verifier|main [tool [json-args]]");

const source = {
	...process.env,
	DANUS_ROLE: role,
	DANUS_EXECUTION_PROFILE: profiles[role],
	DANUS_PROJECT_DIR: process.env.DANUS_PROJECT_DIR || `${process.env.DANUS_RUNTIME}/projects/pi-extension-probe`,
	DANUS_AUTHOR: process.env.DANUS_AUTHOR || "pi_extension_probe",
};
const bridge = new DanusToolsBridge(resolveExecutionConfig(source));
try {
	await bridge.start();
	const pids = bridge.childPids();
	const tool = process.argv[3];
	const result = tool
		? await bridge.callTool(tool, JSON.parse(process.argv[4] || "{}"))
		: undefined;
	console.log(JSON.stringify({ role, tools: bridge.toolNames(), pids, result }));
} finally {
	await bridge.close();
}
